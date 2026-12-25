'use strict';

const $ = (id) => document.getElementById(id);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
const COLORS = { gateway: '#2E8B57', public: '#5B8DBF', relay: '#C08A3E' };
const app = {
  data: null,
  screen: 'start',
  live: null,
  liveTimer: null,
  detectionTimer: null,
  detectionRequested: false,
  codeDraft: '',
};

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

function roleLabel(role) {
  return role === 'friend' ? '朋友' : '主机';
}

function fmtClock(ms) {
  ms = Math.max(0, Number(ms) || 0);
  const total = Math.floor(ms / 1000);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  if (hours) {
    return `${hours}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
  }
  return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
}

function fmtTime(ms) {
  if (!ms) return '—';
  const d = new Date(Number(ms));
  const p = (n) => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function fmtDateTime(ms) {
  if (!ms) return '—';
  const d = new Date(Number(ms));
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function fmtWindow(start, end) {
  if (!start || !end) return '—';
  return `${fmtTime(start)} – ${fmtTime(end)}`;
}

function fmtDurationLabel(seconds) {
  const n = Number(seconds) || 300;
  if (n % 60 === 0) return `${n / 60} 分钟`;
  return `${n} 秒`;
}

async function api(path, options = {}) {
  const opts = { ...options };
  if (opts.body && typeof opts.body !== 'string') {
    opts.body = JSON.stringify(opts.body);
    opts.headers = { ...(opts.headers || {}), 'Content-Type': 'application/json' };
  }
  const res = await fetch(path, opts);
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : {};
  } catch (err) {
    data = {};
  }
  if (!res.ok || (data && data.ok === false)) {
    throw new Error((data && data.error) || `请求失败 (${res.status})`);
  }
  return data;
}

function toast(message, kind = 'ok', timeout = 3400) {
  const wrap = $('toastWrap');
  if (!wrap) return;
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = message;
  wrap.appendChild(el);
  setTimeout(() => {
    el.style.opacity = '0';
    setTimeout(() => el.remove(), 260);
  }, timeout);
}

async function copyText(text, okMessage = '已复制') {
  const value = String(text || '');
  if (!value) {
    toast('没有可复制的内容', 'warn');
    return;
  }
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(value);
    } else {
      const ta = document.createElement('textarea');
      ta.value = value;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }
    toast(okMessage, 'ok');
  } catch (err) {
    toast(`复制失败：${err.message}`, 'err');
  }
}

/* --------------------------------------------------------------- state load */

async function loadState(options = {}) {
  try {
    app.data = await api('/api/state');
    if (app.data.session) {
      app.live = app.data.session;
    } else {
      app.live = null;
    }
    renderAll();
    scheduleDetectionPoll();
    maybeNotifyDetection();
  } catch (err) {
    if (!options.silent) toast(err.message, 'err', 5000);
    console.error(err);
  }
}

function maybeNotifyDetection() {
  if (!app.detectionRequested || !app.data) return;
  const det = app.data.detection || {};
  if (app.data.detecting || ['pending', 'detecting'].includes(det.status)) return;
  app.detectionRequested = false;
  const frpc = det.frpc;
  const cfg = app.data.config || {};
  if (frpc && frpc.node_host) {
    const provider = frpc.source === 'sakura-log' ? 'Sakura FRP 日志' : 'frpc 配置';
    const actual = frpc.source === 'sakura-log' && frpc.frpc_node_host
      ? `，实际节点 ${frpc.frpc_node_host}`
      : '';
    toast(`识别完成：已找到隧道 ${frpc.node_host}:${frpc.remote_port}（${provider}${actual}）`, 'ok', 7000);
  } else if (cfg.node_host) {
    toast(`识别完成：未找到穿透配置，继续使用 ${cfg.node_host}:${cfg.remote_port}（可手动修正）`, 'warn', 7000);
  } else {
    toast('识别完成：未找到穿透配置。请点“手动修正”填写节点地址和远程端口。', 'warn', 8000);
  }
}

function scheduleDetectionPoll() {
  clearTimeout(app.detectionTimer);
  const pending = app.data && (app.data.detecting || (app.data.detection && app.data.detection.status === 'pending'));
  if (pending) {
    app.detectionTimer = setTimeout(() => {
      loadState({ silent: true });
    }, 1200);
  }
}

/* ----------------------------------------------------------------- screens */

function showScreen(name) {
  if (!['start', 'live', 'report', 'advice', 'history'].includes(name)) name = 'start';
  app.screen = name;
  $$('.screen').forEach((el) => el.classList.toggle('active', el.id === `screen-${name}`));
  $$('.nav-item').forEach((el) => el.classList.toggle('active', el.dataset.screen === name));
  if (name !== 'live') stopLivePolling();
  if (name === 'live') {
    const session = (app.data && app.data.session) || app.live;
    if (session && ['running', 'stopping'].includes(session.status)) {
      app.live = session;
      startLivePolling();
    } else {
      app.live = session || null;
      renderLive(app.live);
    }
  }
  if (name === 'start') renderStart();
  if (name === 'report') renderReport();
  if (name === 'advice') renderAdvice();
  if (name === 'history') loadHistory();
}

function renderAll() {
  if (!app.data) return;
  renderSidebar();
  renderStart();
  renderReport();
  renderAdvice();
  if (app.screen === 'live') renderLive(app.live || app.data.session || null);
}

/* ----------------------------------------------------------------- sidebar */

function renderSidebar() {
  const data = app.data;
  if (!data) return;
  const session = data.session;
  const own = data.own_report;
  const title = $('sideSessionTitle');
  const sub = $('sideSessionSub');
  const bar = $('sideSessionBar');
  if (session) {
    const id = session.id || own?.session_id || '—';
    if (session.status === 'finished') {
      title.textContent = `${id} · 已完成`;
      sub.textContent = '报告已生成';
      bar.style.width = '100%';
    } else if (session.status === 'running' || session.status === 'stopping') {
      title.textContent = `${id} · ${roleLabel(session.role)}模式`;
      const elapsed = session.elapsed_ms || 0;
      const duration = (session.duration_sec || 300) * 1000;
      sub.textContent = session.status === 'stopping'
        ? '正在生成报告…'
        : `${fmtClock(elapsed)} / ${fmtClock(duration)}`;
      bar.style.width = `${Math.max(0, Math.min(100, elapsed / Math.max(1, duration) * 100))}%`;
    } else {
      title.textContent = `${id} · ${roleLabel(session.role)}模式`;
      sub.textContent = '等待开始测量';
      bar.style.width = '0%';
    }
  } else if (own) {
    title.textContent = `${own.session_id || '—'} · 已完成`;
    sub.textContent = '报告已生成';
    bar.style.width = '100%';
  } else {
    title.textContent = '尚未开始';
    sub.textContent = '等待创建测试码';
    bar.style.width = '0%';
  }
}

/* ------------------------------------------------------------- start screen */

function detectionReady() {
  return app.data && app.data.detection && app.data.detection.status === 'ready' && !app.data.detecting;
}

function renderStart() {
  const data = app.data;
  if (!data) return;
  const cfg = data.config || {};
  const det = data.detection || {};
  const net = det.network || {};
  const role = cfg.role || 'host';
  const session = data.session;
  const isHost = role === 'host';
  const detecting = !!(data.detecting || det.status === 'pending');

  $('roleHost').classList.toggle('active', isHost);
  $('roleFriend').classList.toggle('active', !isHost);

  const localIp = net.local_ip || '—';
  $('detLocalIp').textContent = localIp;
  $('detAdapter').textContent = net.adapter
    ? `${net.adapter} · 已连接`
    : (detecting ? '识别中…' : '未识别');
  $('detGateway').textContent = net.gateway || '—';
  $('detPublicIp').textContent = det.public_ip || '—';
  const dnsText = Array.isArray(net.dns) ? net.dns.filter(Boolean).join(', ') : '';
  $('detDns').textContent = dnsText || '—';

  $('detGamePortLabel').textContent = isHost ? '游戏端口' : '远端端口';
  const gamePort = isHost ? cfg.local_port : cfg.remote_port;
  $('detGamePort').textContent = gamePort || '—';
  if (isHost) {
    if (det.mc && det.mc.path) $('detGamePortSub').textContent = 'TCP · server.properties';
    else if (det.mc && det.mc.source === 'client-log') $('detGamePortSub').textContent = 'TCP · 局域网端口';
    else if (gamePort) $('detGamePortSub').textContent = 'TCP · 手动 / 默认';
    else $('detGamePortSub').textContent = 'TCP';
  } else {
    $('detGamePortSub').textContent = cfg.node_host ? 'TCP · 来自测试码 / 手动设置' : 'TCP · 等待测试码';
  }

  if (det.frpc) {
    if (det.frpc.source === 'sakura-log') {
      $('detFrpc').textContent = 'Sakura FRP';
      $('detFrpcSub').textContent = `${det.frpc.node_host}:${det.frpc.remote_port}`;
    } else {
      const fname = String(det.frpc.path || '').split(/[\\/]/).pop() || 'frpc';
      $('detFrpc').textContent = fname;
      $('detFrpcSub').textContent = `本地 ${det.frpc.local_port ?? '—'} · 远程 ${det.frpc.remote_port ?? '—'}`;
    }
  } else if (cfg.node_host) {
    $('detFrpc').textContent = '手动设置';
    $('detFrpcSub').textContent = '节点与端口来自手动配置';
  } else {
    $('detFrpc').textContent = '未检测';
    $('detFrpcSub').textContent = '未找到 frpc.toml，请手动填写节点';
  }

  const fields = [
    net.local_ip,
    net.gateway,
    det.public_ip,
    dnsText,
    isHost ? ((det.mc && det.mc.port) || cfg.local_port) : cfg.remote_port,
    det.frpc || cfg.node_host,
  ];
  const identified = fields.filter(Boolean).length;
  const detPill = $('detPill');
  if (detecting) {
    detPill.className = 'pill pill-amber';
    detPill.innerHTML = '<span class="status-dot amber"></span>识别中…';
  } else if (det.frpc) {
    detPill.className = 'pill pill-green';
    detPill.innerHTML = `<span class="status-dot"></span>${identified} / 6 · 隧道已找到`;
  } else if (cfg.node_host) {
    detPill.className = 'pill pill-amber';
    detPill.innerHTML = `<span class="status-dot amber"></span>${identified} / 6 · 使用手动节点`;
  } else {
    detPill.className = 'pill pill-amber';
    detPill.innerHTML = `<span class="status-dot amber"></span>${identified} / 6 · 未找到隧道`;
  }
  const btnRedetect = $('btnRedetect');
  if (btnRedetect) {
    btnRedetect.disabled = detecting;
    btnRedetect.textContent = detecting ? '识别中…' : '重新识别';
  }

  const nodeHost = cfg.node_host || '';
  const remotePort = cfg.remote_port || '—';
  const localPort = cfg.local_port || '—';
  $('flowSub').textContent = isHost ? '主机 → 中转节点 → 朋友' : '朋友 → 中转节点 → 主机';
  $('flowSelfDot').className = 'flow-dot on green';
  $('flowSelfPill').className = 'pill pill-green';
  $('flowSelfPill').textContent = '本机';
  if (isHost) {
    $('flowSelfName').textContent = '本机 Minecraft 服务端';
    $('flowSelfSub').textContent = `127.0.0.1:${localPort}`;
  } else {
    $('flowSelfName').textContent = '本机（朋友）';
    $('flowSelfSub').textContent = '通过穿透入口进服';
  }
  $('flowNodeName').textContent = '中转节点';
  $('flowNodeSub').textContent = nodeHost ? `${nodeHost}:${remotePort}` : '尚未配置';
  $('flowNodeDot').className = nodeHost ? 'flow-dot on' : 'flow-dot';
  $('flowNodePill').className = nodeHost ? 'pill pill-blue' : 'pill pill-gray';
  $('flowNodePill').textContent = nodeHost ? '已配置' : '待配置';
  $('flowPeerName').textContent = isHost ? '朋友的连接' : '主机服务端';
  $('flowPeerSub').textContent = isHost ? '等待加入 · 导入报告后对比' : '经中转节点转发';
  $('flowPeerDot').className = 'flow-dot';
  $('flowPeerPill').className = 'pill pill-gray';
  $('flowPeerPill').textContent = '待连接';

  const flowPill = $('flowPill');
  if (session && session.status === 'running') {
    flowPill.className = 'pill pill-green';
    flowPill.innerHTML = '<span class="status-dot pulse"></span>测量中';
  } else if (session && session.status === 'stopping') {
    flowPill.className = 'pill pill-amber';
    flowPill.innerHTML = '<span class="status-dot amber"></span>收尾中';
  } else if (session && session.status === 'finished') {
    flowPill.className = 'pill pill-green';
    flowPill.innerHTML = '<span class="status-dot"></span>已完成';
  } else if (detecting) {
    flowPill.className = 'pill pill-amber';
    flowPill.innerHTML = '<span class="status-dot amber"></span>识别中';
  } else if (nodeHost) {
    flowPill.className = 'pill pill-blue';
    flowPill.innerHTML = '<span class="status-dot blue"></span>已配置';
  } else {
    flowPill.className = 'pill pill-gray';
    flowPill.innerHTML = '<span class="status-dot gray"></span>待配置';
  }

  if (session && session.role === 'friend') {
    $('flowNote').textContent = '来源：测试码 · 协议 TCP';
  } else if (det.frpc && det.frpc.source === 'sakura-log' && nodeHost) {
    const actual = det.frpc.frpc_node_host || nodeHost;
    $('flowNote').textContent = `来源：Sakura FRP 日志 · 实节点 ${actual}`;
  } else if (det.frpc && nodeHost) {
    $('flowNote').textContent = '来源：frpc 配置自动读取 · 协议 TCP';
  } else if (nodeHost) {
    $('flowNote').textContent = '来源：手动设置 · 协议 TCP';
  } else {
    $('flowNote').textContent = '来源：等待配置 · 协议 TCP';
  }

  const targetCount = 1 + (net.gateway ? 1 : 0) + (nodeHost ? 1 : 0);
  const duration = cfg.duration_sec || 300;
  $('planMeta').textContent = `${fmtDurationLabel(duration)} · 每秒采样 · ${targetCount} 个 ping 目标 + 1 个 TCP 端口`;
  const chips = [
    `<span class="chip blue"><b>时长</b> ${esc(fmtDurationLabel(duration))}</span>`,
    '<span class="chip"><b>采样</b> 1 秒</span>',
  ];
  if (net.gateway) chips.push(`<span class="chip">网关 ${esc(net.gateway)}</span>`);
  if (cfg.public_ref) chips.push(`<span class="chip">公网参照 ${esc(cfg.public_ref)}</span>`);
  if (nodeHost) chips.push(`<span class="chip">中转节点 ${esc(nodeHost)}</span>`);
  chips.push(`<span class="chip">TCP ${esc(remotePort)}</span>`);
  $('planChips').innerHTML = chips.join('');

  renderCodeArea(role, session, cfg, data);

  const btnGenerate = $('btnGenerate');
  const btnStart = $('btnStart');
  const running = session && ['running', 'stopping'].includes(session.status);
  const configured = session && session.status === 'configured';
  const finished = session && session.status === 'finished';

  btnGenerate.classList.toggle('hidden', !isHost);
  btnGenerate.disabled = running || detecting || !nodeHost;
  let generateLabel = '生成测试码';
  if (configured) generateLabel = '查看测试码';
  else if (finished) generateLabel = '生成新测试码';
  btnGenerate.innerHTML = `<svg class="icon"><use href="#i-arrow"/></svg>${esc(generateLabel)}`;

  if (running) {
    btnStart.disabled = true;
    btnStart.textContent = session.status === 'stopping' ? '正在收尾…' : '测量中';
  } else if (!isHost) {
    btnStart.disabled = !configured;
    btnStart.textContent = configured ? '开始测量' : '等待测试码';
  } else if (finished) {
    btnStart.disabled = true;
    btnStart.textContent = '先生成新测试码';
  } else {
    btnStart.disabled = detecting || !nodeHost;
    btnStart.textContent = configured ? '开始测量' : '直接开始';
  }
}

function renderCodeArea(role, session, cfg, data) {
  const area = $('codeArea');
  if (!area) return;
  const active = document.activeElement && document.activeElement.id;
  if (role === 'friend' && active === 'codePaste') return;

  if (role === 'host') {
    if (session && session.status === 'configured' && data.test_code) {
      area.innerHTML = `<span class="code-label">测试码</span>
        <input class="input mono" id="codeText" readonly value="${esc(data.test_code)}">
        <button class="btn btn-soft" data-action="copyCode"><svg class="icon"><use href="#i-copy"/></svg>复制</button>`;
    } else if (session && session.status === 'finished') {
      area.innerHTML = '<span class="code-note">上一次测试已结束；点“生成新测试码”开始下一轮。</span>';
    } else if (session && ['running', 'stopping'].includes(session.status)) {
      area.innerHTML = '<span class="code-note">测量进行中；请在实时监测页操作。</span>';
    } else if (!cfg.node_host) {
      area.innerHTML = '<span class="code-note">尚未识别到节点；点“手动修正”填写中转节点地址。</span>';
    } else {
      area.innerHTML = '<span class="code-note">点击“生成测试码”后显示；发给朋友粘贴即可。</span>';
    }
    return;
  }

  const configured = session && session.status === 'configured' && session.role === 'friend';
  let value = '';
  if (configured && data.test_code) value = data.test_code;
  else value = app.codeDraft || '';
  const note = configured ? '<span class="code-note">已应用</span>' : '';
  area.innerHTML = `<span class="code-label">测试码</span>
    <input class="input mono" id="codePaste" placeholder="粘贴主机发来的 MCNET1- 测试码" value="${esc(value)}">
    <button class="btn btn-soft" data-action="applyCode"><svg class="icon"><use href="#i-arrow"/></svg>应用</button>
    ${note}`;
}

/* ------------------------------------------------------------- live screen */

function stopLivePolling() {
  clearTimeout(app.liveTimer);
  app.liveTimer = null;
}

function startLivePolling() {
  stopLivePolling();
  if (app.screen !== 'live') return;
  pollLive();
}

async function pollLive() {
  if (app.screen !== 'live') return;
  try {
    const res = await api('/api/live');
    app.live = res.session;
    renderLive(app.live);
    if (res.session.status === 'finished') {
      stopLivePolling();
      await loadState({ silent: true });
      if (app.screen === 'live') showScreen('report');
      return;
    }
  } catch (err) {
    stopLivePolling();
    if (!String(err.message).includes('还没有会话')) console.error(err);
    return;
  }
  if (app.screen === 'live' && app.live && ['running', 'stopping'].includes(app.live.status)) {
    app.liveTimer = setTimeout(pollLive, 1000);
  }
}

function statValueText(stat) {
  if (!stat || stat.latest_rtt === null || stat.latest_rtt === undefined) return '—';
  return `${Math.round(stat.latest_rtt * 10) / 10}<small>ms</small>`;
}

function renderLive(session) {
  const btnMark = $('btnMark');
  const btnStop = $('btnStop');
  if (!session) {
    $('liveSub').textContent = '等待开始测量';
    $('liveTimer').textContent = '00:00 / 05:00';
    $('liveStatusPill').className = 'pill pill-gray';
    $('liveStatusPill').innerHTML = '<span class="status-dot gray"></span>未开始';
    btnMark.disabled = true;
    btnStop.disabled = true;
    $('btnStop').innerHTML = '<svg class="icon"><use href="#i-report"/></svg>结束并生成报告';
    $('liveChart').innerHTML = '<div class="chart-empty">还没有测量数据</div>';
    $('liveEventList').innerHTML = '';
    $('liveEventCount').className = 'pill pill-gray';
    $('liveEventCount').textContent = '0 次';
    $('liveEventNote').textContent = '还没有事件；掉线时点上方按钮标记时刻。';
    $('liveLogView').innerHTML = '<div class="log-line">还没有服务端日志。</div>';
    $('liveLogPill').className = 'pill pill-gray';
    $('liveLogPill').textContent = '等待';
    $('liveLogFoot').textContent = '已监听关键字：Timed out / Can\'t keep up / Connection reset';
    return;
  }

  const running = session.status === 'running';
  const stopping = session.status === 'stopping';
  const role = session.role;
  $('liveSub').textContent = `会话 ${session.id} · ${roleLabel(role)} · 每 1 秒采样 · 掉线时点由你手动标记`;
  $('liveTimer').textContent = `${fmtClock(session.elapsed_ms || 0)} / ${fmtClock((session.duration_sec || 300) * 1000)}`;

  const pill = $('liveStatusPill');
  if (stopping) {
    pill.className = 'pill pill-amber';
    pill.innerHTML = '<span class="status-dot amber"></span>正在收尾';
  } else if (session.status === 'finished') {
    pill.className = 'pill pill-green';
    pill.innerHTML = '<span class="status-dot"></span>已完成';
  } else if (running) {
    pill.className = 'pill pill-green';
    pill.innerHTML = '<span class="status-dot pulse"></span>测量中';
  } else {
    pill.className = 'pill pill-gray';
    pill.innerHTML = '<span class="status-dot gray"></span>等待开始';
  }

  btnMark.disabled = !running;
  btnStop.disabled = !running && !stopping;
  btnStop.innerHTML = stopping
    ? '正在生成…'
    : '<svg class="icon"><use href="#i-report"/></svg>结束并生成报告';

  const stats = session.stats || {};
  $('liveGatewayLabel').textContent = '本机 → 网关';
  const gw = stats.gateway;
  if (gw && gw.total) {
    const bad = gw.loss_pct >= 5 || gw.latest_ok === false;
    $('liveGatewayValue').innerHTML = statValueText(gw);
    $('liveGatewayFoot').innerHTML = `<span class="status-dot ${bad ? 'red' : ''}"></span>丢包 ${gw.loss_pct}% · ${bad ? '本地网络异常' : '本地网络正常'}`;
  } else {
    $('liveGatewayValue').textContent = '—';
    $('liveGatewayFoot').textContent = '等待采集';
  }
  $('liveRelayLabel').textContent = '本机 → 中转节点';
  const relay = stats.relay;
  if (relay && relay.total) {
    const bad = relay.loss_pct >= 5 || relay.latest_ok === false;
    $('liveRelayValue').innerHTML = statValueText(relay);
    $('liveRelayFoot').innerHTML = `<span class="status-dot ${bad ? 'red' : ''}"></span>丢包 ${relay.loss_pct}% · ${bad ? '路径异常' : '路径正常'}`;
  } else {
    $('liveRelayValue').textContent = '—';
    $('liveRelayFoot').textContent = '等待采集';
  }

  $('liveUploadLabel').textContent = role === 'friend' ? '本机上传' : '主机上传';
  if (session.upload_current_mbps === null || session.upload_current_mbps === undefined) {
    $('liveUploadValue').textContent = '—';
    $('liveUploadBar').style.width = '0%';
    $('liveUploadFoot').textContent = '等待采集';
  } else {
    $('liveUploadValue').innerHTML = `${Number(session.upload_current_mbps).toFixed(1)}<small>Mbps</small>`;
    const pct = Number(session.upload_pct);
    $('liveUploadBar').style.width = `${Math.max(0, Math.min(100, pct || 0))}%`;
    $('liveUploadFoot').textContent = session.upload_limit_mbps
      ? `占用 ${pct ?? 0}% · 上行 ${session.upload_limit_mbps} Mbps`
      : '未设置上行上限';
  }

  $('liveServerLabel').textContent = role === 'friend' ? '主机服务端' : '服务端日志';
  const server = session.server || {};
  if (role === 'friend') {
    $('liveServerValue').textContent = '—';
    $('liveServerFoot').textContent = '仅主机侧可读取';
  } else if (!server.log_available) {
    $('liveServerValue').textContent = '未检测';
    $('liveServerFoot').textContent = '未找到服务端日志';
  } else if (server.lag_events > 0) {
    $('liveServerValue').textContent = '卡顿';
    $('liveServerValue').style.color = 'var(--red)';
    $('liveServerFoot').innerHTML = `<span class="status-dot red"></span>${server.lag_events} 次 Can't keep up`;
  } else {
    $('liveServerValue').textContent = '正常';
    $('liveServerFoot').innerHTML = '<span class="status-dot"></span>无 Can\'t keep up';
  }
  if (server.lag_events > 0 && role !== 'friend') $('liveServerValue').style.color = 'var(--red)';
  else $('liveServerValue').style.color = '';

  renderLiveChart(session);

  const events = [...(session.events || [])].sort((a, b) => b.t - a.t);
  const dropEvents = events.filter((e) => ['manual_dropout', 'log_dropout'].includes(e.type));
  const logDropEvents = events.filter((e) => e.type === 'log_dropout');
  const episodeTimes = dropEvents.map((event) => event.t).sort((a, b) => a - b);
  let dropEpisodes = 0;
  let lastEpisodeTime = null;
  episodeTimes.forEach((t) => {
    if (lastEpisodeTime === null || t - lastEpisodeTime > 2000) dropEpisodes += 1;
    lastEpisodeTime = t;
  });
  $('liveEventCount').className = `pill ${dropEpisodes ? 'pill-red' : 'pill-gray'}`;
  $('liveEventCount').textContent = `${dropEpisodes} 次`;
  if (!events.length) {
    $('liveEventList').innerHTML = '';
    $('liveEventNote').textContent = '还没有事件；掉线时点上方按钮标记时刻。';
  } else {
    const visible = events.slice(0, 8);
    $('liveEventList').innerHTML = visible.map((event) => {
      const cls = event.type === 'manual_dropout' ? 'manual' : (event.type === 'log_dropout' ? 'log' : 'lag');
      let sub = '';
      if (event.type === 'manual_dropout') sub = '手动标记 · 已写入报告';
      else if (event.type === 'log_dropout') sub = `自动关联 · 服务端日志${event.detail ? '：' + String(event.detail).slice(0, 80) : ''}`;
      else sub = `服务端日志${event.detail ? '：' + String(event.detail).slice(0, 80) : ''}`;
      return `<div class="event-item ${cls}">
        <span class="event-dot"></span>
        <div style="flex:1;min-width:0">
          <div class="event-title">${esc(fmtTime(event.t))} ${esc(event.label)}</div>
          <div class="event-sub">${esc(sub)}</div>
        </div>
      </div>`;
    }).join('');
    if (dropEvents.length > dropEpisodes) {
      $('liveEventNote').textContent = '同一时刻的手动标记与日志已合并计数，并写入报告。';
    } else {
      $('liveEventNote').textContent = dropEpisodes
        ? '事件已写入报告；判定时会围绕事件对齐时间窗。'
        : '检测到服务端卡顿日志，会写入报告。';
    }
  }

  const logPill = $('liveLogPill');
  if (role === 'friend') {
    logPill.className = 'pill pill-gray';
    logPill.textContent = '主机侧';
    $('liveLogView').innerHTML = '<div class="log-line">朋友端不读取服务端日志；导入主机报告后可看日志事件。</div>';
    $('liveLogFoot').textContent = '仅主机侧可以读取 latest.log';
  } else if (!server.log_available) {
    logPill.className = 'pill pill-gray';
    logPill.textContent = '未找到日志';
    $('liveLogView').innerHTML = '<div class="log-line">未找到服务端日志。可在“设置”里指定 latest.log 路径。</div>';
    $('liveLogFoot').textContent = '只做网络测量；可在设置里指定服务端日志路径';
  } else {
    const anomalyCount = (server.lag_events || 0) + logDropEvents.length;
    logPill.className = `pill ${anomalyCount > 0 ? 'pill-red' : 'pill-green'}`;
    logPill.textContent = anomalyCount > 0 ? `${anomalyCount} 条异常` : '实时读取';
    const lines = (session.log_lines || []).slice(-8);
    if (!lines.length) {
      $('liveLogView').innerHTML = '<div class="log-line">等待新日志…</div>';
    } else {
      $('liveLogView').innerHTML = lines.map((line) => {
        const lower = String(line).toLowerCase();
        const bad = lower.includes('timed out') || lower.includes("can't keep up") || lower.includes('connection reset') || lower.includes('lost connection');
        const good = lower.includes('保存完成');
        return `<div class="log-line ${bad ? 'err' : (good ? 'ok' : '')}">${esc(line)}</div>`;
      }).join('');
    }
    $('liveLogFoot').textContent = '已监听关键字：Timed out / Can\'t keep up / Connection reset';
  }
}

/* --------------------------------------------------------------- SVG charts */

function niceRttMax(value) {
  const options = [50, 100, 200, 500, 1000, 2000, 5000];
  for (const option of options) if (value <= option) return option;
  return Math.ceil(value / 1000) * 1000;
}

function niceLossMax(value) {
  if (value <= 25) return 25;
  if (value <= 50) return 50;
  if (value <= 75) return 75;
  return 100;
}

function chartPoints(series, start, end, left, right, bottom, top, yMax) {
  const width = right - left;
  const height = bottom - top;
  const segments = [];
  let current = [];
  for (const point of series) {
    if (point.ok && point.rtt !== null && point.rtt !== undefined && point.t >= start && point.t <= end) {
      const x = left + (point.t - start) / Math.max(1, end - start) * width;
      const y = bottom - (point.rtt / yMax) * height;
      current.push([x, y]);
    } else if (current.length) {
      segments.push(current);
      current = [];
    }
  }
  if (current.length) segments.push(current);
  return segments;
}

function renderLiveChart(session) {
  const wrap = $('liveChart');
  if (!session) {
    wrap.innerHTML = '<div class="chart-empty">还没有测量数据</div>';
    return;
  }
  const samples = session.samples || {};
  const targets = session.targets || [];
  const series = targets
    .map((target) => ({
      ...target,
      color: COLORS[target.key] || '#7D8A93',
      data: [...(samples[target.key] || [])].sort((a, b) => a.t - b.t),
    }))
    .filter((item) => item.data.length);
  if (!series.length) {
    wrap.innerHTML = '<div class="chart-empty">等待 ping 数据…</div>';
    return;
  }
  const started = session.started_at_ms || Date.now();
  const durationMs = Math.max(1000, (session.duration_sec || 300) * 1000);
  const end = started + durationMs;
  let maxRtt = 0;
  series.forEach((item) => item.data.forEach((point) => {
    if (point.ok && point.rtt !== null && point.rtt !== undefined) maxRtt = Math.max(maxRtt, point.rtt);
  }));
  const yMax = niceRttMax(maxRtt);
  const left = 56, right = 762, top = 30, bottom = 430;
  const width = right - left, height = bottom - top;
  const parts = [];
  parts.push('<svg viewBox="0 0 780 500" xmlns="http://www.w3.org/2000/svg">');
  parts.push('<rect x="56" y="30" width="706" height="400" fill="#FCFAF5"/>');
  parts.push('<g stroke="#EDE5D6" stroke-width="1">');
  for (let i = 0; i <= 5; i += 1) {
    const y = bottom - (height * i / 5);
    parts.push(`<line x1="${left}" y1="${y}" x2="${right}" y2="${y}"/>`);
  }
  for (let i = 0; i <= 4; i += 1) {
    const x = left + (width * i / 4);
    parts.push(`<line x1="${x}" y1="${top}" x2="${x}" y2="${bottom}"/>`);
  }
  parts.push('</g>');
  parts.push('<g font-family="Consolas, monospace" font-size="10" fill="#9B927F">');
  for (let i = 0; i <= 5; i += 1) {
    const value = yMax * i / 5;
    const y = bottom - (height * i / 5);
    parts.push(`<text x="46" y="${y + 4}" text-anchor="end">${Math.round(value)}</text>`);
  }
  for (let i = 0; i <= 4; i += 1) {
    const t = started + (durationMs * i / 4);
    const x = left + (width * i / 4);
    const anchor = i === 0 ? 'start' : (i === 4 ? 'end' : 'middle');
    parts.push(`<text x="${x}" y="458" text-anchor="${anchor}">${esc(fmtTime(t))}</text>`);
  }
  parts.push('<text x="56" y="17" font-family="Microsoft YaHei, sans-serif" fill="#8E8575">延迟 (ms)</text>');
  parts.push('</g>');

  const eventLines = (session.events || [])
    .filter((event) => ['manual_dropout', 'log_dropout'].includes(event.type) && event.t >= started && event.t <= end)
    .sort((a, b) => a.t - b.t);
  eventLines.forEach((event) => {
    const x = left + (event.t - started) / Math.max(1, end - started) * width;
    parts.push(`<line x1="${x}" y1="${top}" x2="${x}" y2="${bottom}" stroke="#C9463D" stroke-width="1.2" stroke-dasharray="5 5" opacity=".85"/>`);
    parts.push(`<circle cx="${x}" cy="${top}" r="3" fill="#C9463D"/>`);
  });

  series.forEach((item) => {
    const segments = chartPoints(item.data, started, end, left, right, bottom, top, yMax);
    segments.forEach((segment) => {
      if (segment.length === 1) {
        const [x, y] = segment[0];
        parts.push(`<circle cx="${x}" cy="${y}" r="2.2" fill="${item.color}"/>`);
      } else if (segment.length > 1) {
        const points = segment.map(([x, y]) => `${x},${y}`).join(' ');
        parts.push(`<polyline fill="none" stroke="${item.color}" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round" points="${points}"/>`);
      }
    });
  });
  parts.push('</svg>');
  wrap.innerHTML = parts.join('');
}

function renderReportChart(chart) {
  const wrap = $('reportChart');
  if (!chart) {
    wrap.innerHTML = '<div class="chart-empty">等待报告数据</div>';
    return;
  }
  const host = [...(chart.host || [])].sort((a, b) => a.t - b.t);
  const friend = [...(chart.friend || [])].sort((a, b) => a.t - b.t);
  if (!host.length && !friend.length) {
    wrap.innerHTML = '<div class="chart-empty">等待测量数据</div>';
    return;
  }
  let start = Number(chart.start_ms);
  let end = Number(chart.end_ms);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) {
    const times = host.concat(friend).map((point) => point.t).filter((t) => Number.isFinite(t));
    start = Math.min(...times);
    end = Math.max(...times);
    if (!Number.isFinite(start) || end <= start) end = start + 1000;
  }
  let maxLoss = 0;
  host.concat(friend).forEach((point) => { maxLoss = Math.max(maxLoss, Number(point.loss) || 0); });
  const yMax = niceLossMax(maxLoss);
  const left = 56, right = 762, top = 30, bottom = 360;
  const width = right - left, height = bottom - top;
  const parts = [];
  parts.push('<svg viewBox="0 0 780 430" xmlns="http://www.w3.org/2000/svg">');
  parts.push('<rect x="56" y="30" width="706" height="330" fill="#FCFAF5"/>');
  const focusStart = chart.focus_start_ms;
  const focusEnd = chart.focus_end_ms;
  const hasFocus = focusStart !== null && focusStart !== undefined && focusEnd !== null && focusEnd !== undefined && Number(focusEnd) > Number(focusStart);
  if (hasFocus) {
    const x1 = left + (Math.max(start, Number(focusStart)) - start) / (end - start) * width;
    const x2 = left + (Math.min(end, Number(focusEnd)) - start) / (end - start) * width;
    if (x2 > x1) parts.push(`<rect x="${x1}" y="${top}" width="${x2 - x1}" height="${height}" fill="#FBECEA" opacity=".85"/>`);
  }
  parts.push('<g stroke="#EDE5D6" stroke-width="1">');
  for (let i = 0; i <= 5; i += 1) {
    const y = bottom - (height * i / 5);
    parts.push(`<line x1="${left}" y1="${y}" x2="${right}" y2="${y}"/>`);
  }
  for (let i = 0; i <= 3; i += 1) {
    const x = left + (width * i / 3);
    parts.push(`<line x1="${x}" y1="${top}" x2="${x}" y2="${bottom}"/>`);
  }
  parts.push('</g>');
  parts.push('<g font-family="Consolas, monospace" font-size="10" fill="#9B927F">');
  for (let i = 0; i <= 5; i += 1) {
    const value = yMax * i / 5;
    const y = bottom - (height * i / 5);
    parts.push(`<text x="46" y="${y + 4}" text-anchor="end">${Math.round(value)}</text>`);
  }
  for (let i = 0; i <= 3; i += 1) {
    const t = start + (end - start) * i / 3;
    const x = left + (width * i / 3);
    const anchor = i === 0 ? 'start' : (i === 3 ? 'end' : 'middle');
    parts.push(`<text x="${x}" y="388" text-anchor="${anchor}">${esc(fmtTime(t))}</text>`);
  }
  parts.push('<text x="56" y="17" font-family="Microsoft YaHei, sans-serif" fill="#8E8575">丢包率 (%)</text>');
  parts.push('</g>');

  if (hasFocus) {
    const x1 = left + (Math.max(start, Number(focusStart)) - start) / (end - start) * width;
    if (x1 > left + 30) {
      parts.push(`<text x="${x1 + 6}" y="45" font-family="Microsoft YaHei, sans-serif" font-size="10" fill="#B04A41">判定窗口</text>`);
    }
  }

  if (friend.length) {
    const approxStep = (end - start) / Math.max(1, friend.length);
    const barWidth = Math.max(2, Math.min(8, approxStep / Math.max(1, end - start) * width * 0.65));
    friend.forEach((point) => {
      if (!(point.t >= start && point.t <= end)) return;
      const loss = Number(point.loss) || 0;
      if (loss <= 0) return;
      const x = left + (point.t - start) / (end - start) * width;
      const h = (Math.min(loss, yMax) / yMax) * height;
      parts.push(`<rect x="${x - barWidth / 2}" y="${bottom - h}" width="${barWidth}" height="${h}" rx="1" fill="#D96960"/>`);
    });
  }
  if (host.length) {
    const points = host
      .filter((point) => point.t >= start && point.t <= end)
      .map((point) => {
        const x = left + (point.t - start) / (end - start) * width;
        const y = bottom - (Math.min(Number(point.loss) || 0, yMax) / yMax) * height;
        return [x, y];
      });
    if (points.length > 1) {
      parts.push(`<polyline fill="none" stroke="#5B8DBF" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" points="${points.map(([x, y]) => `${x},${y}`).join(' ')}"/>`);
    }
  }
  parts.push('</svg>');
  wrap.innerHTML = parts.join('');
}

/* ------------------------------------------------------------- report screen */

function renderReport() {
  const data = app.data;
  if (!data) return;
  const own = data.own_report;
  const imported = data.imported_report;
  const diag = data.diagnosis;
  const session = data.session;
  const empty = $('reportEmpty');
  const content = $('reportContent');
  const mergePill = $('reportMergePill');

  if (!own) {
    empty.classList.remove('hidden');
    content.classList.add('hidden');
    mergePill.className = 'pill pill-amber';
    mergePill.innerHTML = '<span class="status-dot amber"></span>等待本机报告';
    if (session && session.status === 'running') {
      $('reportSub').textContent = '测量进行中 · 结束后自动生成报告';
      $('reportEmptyText').textContent = '测量进行中。结束后这里会出现报告；你也可以在测量期间查看实时监测。';
    } else if (session && session.status === 'configured') {
      $('reportSub').textContent = '等待开始测量';
      $('reportEmptyText').textContent = '还没有开始测量。回到开始诊断页，生成测试码并开始。';
    } else {
      $('reportSub').textContent = '等待测量报告';
      $('reportEmptyText').textContent = '先把本机测量跑完，再导入对方的报告。双方使用同一个测试码，报告会自动叠加到同一条时间轴。';
    }
    return;
  }

  empty.classList.add('hidden');
  content.classList.remove('hidden');

  if (imported) {
    mergePill.className = 'pill pill-green';
    mergePill.innerHTML = '<span class="status-dot"></span>双端已合并';
    $('reportSub').textContent = `会话 ${own.session_id} · 主机报告 + 朋友报告已合并`;
  } else {
    mergePill.className = 'pill pill-amber';
    mergePill.innerHTML = '<span class="status-dot amber"></span>等待对方报告';
    $('reportSub').textContent = `会话 ${own.session_id} · ${roleLabel(own.role)}报告 · 等待对方报告`;
  }

  if (!diag) {
    $('reportKicker').textContent = '当前状态';
    $('reportVerdictTitle').textContent = '等待判定';
    $('reportConfidence').style.display = 'none';
    $('reportSummary').textContent = '报告已收到，但还没有足够数据生成判定。';
    $('reportWindow').textContent = '—';
    $('reportWindowSub').textContent = '—';
    $('reportEvidence').innerHTML = '';
    $('reportReasons').innerHTML = '';
    $('reportChart').innerHTML = '<div class="chart-empty">等待测量数据</div>';
    $('reportChartCaption').textContent = '';
    $('reportRuleNote').innerHTML = '';
    $('reportWhyNote').style.display = 'none';
    $('reportUnresolved').style.display = 'none';
    return;
  }

  const ok = diag.status === 'ok';
  $('reportKicker').textContent = ok ? '综合判定 · 规则 v0.1' : '当前状态';
  $('reportVerdictTitle').textContent = diag.verdict || '等待结果';
  if (diag.confidence_label) {
    $('reportConfidence').style.display = '';
    $('reportConfidence').textContent = diag.confidence_label;
  } else {
    $('reportConfidence').style.display = 'none';
  }
  $('reportSummary').textContent = diag.summary || '';
  const ws = diag.window && diag.window.start_ms;
  const we = diag.window && diag.window.end_ms;
  $('reportWindow').textContent = fmtWindow(ws, we);
  if (ok) {
    $('reportWindowSub').textContent = `掉线窗口 · ${Math.round((we - ws) / 1000)} 秒 · 双端同轴`;
  } else if (diag.status === 'waiting') {
    $('reportWindowSub').textContent = '本侧观测 · 等待对方报告';
  } else {
    $('reportWindowSub').textContent = '证据不足 · 等待更多数据';
  }

  $('reportEvidence').innerHTML = (diag.evidence || []).map((item) => {
    const toneClass = item.tone === 'red' ? 'red-text' : (item.tone === 'green' ? 'green-text' : '');
    const unit = item.unit ? `<small>${esc(item.unit)}</small>` : '';
    return `<div class="evidence-card">
      <div class="evidence-label">${esc(item.label)}</div>
      <div class="evidence-value ${toneClass}">${esc(item.value)}${unit}</div>
      <div class="evidence-foot">${esc(item.sub)}</div>
    </div>`;
  }).join('');

  $('reportReasons').innerHTML = (diag.reasons || []).map((reason) => {
    const cls = reason.tone === 'warn' ? 'bk warn' : (reason.tone === 'info' ? 'bk info' : 'bk');
    const icon = reason.tone === 'warn' ? 'i-alert' : (reason.tone === 'info' ? 'i-pulse' : 'i-check');
    return `<div class="basis-item"><span class="${cls}"><svg class="icon"><use href="#${icon}"/></svg></span><div>${esc(reason.text)}</div></div>`;
  }).join('');

  $('reportRuleNote').innerHTML = `<b>判定规则</b><br>${esc(diag.rule_note || '')}`;
  if (diag.why_not) {
    $('reportWhyNote').style.display = '';
    $('reportWhyNote').innerHTML = `<b>为什么这样判断</b><br>${esc(diag.why_not)}`;
  } else {
    $('reportWhyNote').style.display = 'none';
  }
  const unresolved = diag.unresolved || [];
  if (unresolved.length) {
    $('reportUnresolved').style.display = '';
    $('reportUnresolved').innerHTML = '<b>未排除</b>' + unresolved.map((text) => `<div class="rowline"><span class="status-dot amber" style="margin-top:5px"></span>${esc(text)}</div>`).join('');
  } else {
    $('reportUnresolved').style.display = 'none';
  }

  $('reportBasisTag').textContent = imported ? '双端' : '单侧';
  renderReportChart(diag.chart);
  if (ok) {
    $('reportChartCaption').innerHTML = `<span class="status-dot red"></span>判定窗口 ${Math.round((we - ws) / 1000)} 秒 · 曲线为近 10 个样本的滑动丢包率`;
  } else if (diag.status === 'waiting') {
    $('reportChartCaption').textContent = '等待对方报告后补齐双端曲线 · 单侧数据仅供自查';
  } else {
    $('reportChartCaption').textContent = '数据不足；请确认时间窗重叠并重新测量';
  }
}

/* ------------------------------------------------------------- advice screen */

function whatNextFor(cause) {
  if (cause === 'friend_link' || cause === 'friend_local') {
    return '丢包消失 → 朋友本地网络 / Wi-Fi；仍然丢包 → 节点或中间路径。';
  }
  if (cause === 'host_link' || cause === 'host_local') {
    return '主机到网关 / 到节点丢包消失 → 主机本地或路径；仍然丢包 → 节点或运营商。';
  }
  if (cause === 'relay_node') {
    return '换节点后双方到节点丢包消失 → 节点 / 线路；仍然丢包 → 检查本地网络。';
  }
  if (cause === 'host_server') {
    return '服务端日志不再出现 Can\'t keep up → 服务端卡顿；如果还掉线，再回到网络排查。';
  }
  if (cause === 'host_upload') {
    return '上传占用下降后掉线减少 → 上行带宽；否则继续看节点与本地网络。';
  }
  if (cause === 'waiting' || cause === 'insufficient') {
    return '双方用同一个测试码同时测，导入对方报告后重新计算。';
  }
  return '延长测试或换时段复测，抓到掉线窗口后再判断。';
}

function renderAdvice() {
  const data = app.data;
  if (!data) return;
  const sug = data.suggestions;
  const diag = data.diagnosis;
  const empty = $('adviceEmpty');
  const content = $('adviceContent');
  if (!sug || !diag) {
    empty.classList.remove('hidden');
    content.classList.add('hidden');
    $('adviceVerdictPill').className = 'pill pill-amber';
    $('adviceVerdictPill').innerHTML = '<span class="status-dot amber"></span>尚未判定';
    $('adviceSub').textContent = '判定后按成本从低到高给出可执行建议';
    return;
  }
  empty.classList.add('hidden');
  content.classList.remove('hidden');
  $('adviceSub').textContent = `根据「${diag.label || '当前状态'}」生成 · 按成本从低到高排序 · 每条都附带验证方式`;
  $('adviceVerdictPill').className = `pill ${diag.status === 'ok' ? 'pill-amber' : 'pill-gray'}`;
  $('adviceVerdictPill').innerHTML = `<span class="status-dot ${diag.status === 'ok' ? 'amber' : 'gray'}"></span>${esc(diag.label || '尚未判定')}`;

  let index = 0;
  let html = '';
  (sug.sections || []).forEach((section, sectionIndex) => {
    const margin = sectionIndex ? ' style="margin-top:16px"' : '';
    html += `<div class="section-label"${margin}>${esc(section.title)}</div>`;
    html += '<div class="advice-list">';
    (section.items || []).forEach((item) => {
      index += 1;
      html += `<div class="advice-item">
        <div class="advice-index">${String(index).padStart(2, '0')}</div>
        <div class="advice-body">
          <div class="advice-top"><div class="advice-title">${esc(item.title)}</div><span class="pill pill-gray advice-tag">${esc(item.tag || '')}</span></div>
          <div class="advice-text">${esc(item.text)}</div>
          <div class="advice-verify"><svg class="icon"><use href="#i-check"/></svg>${esc(item.verify)}</div>
        </div>
      </div>`;
    });
    html += '</div>';
  });
  if (sug.do_not && sug.do_not.length) {
    html += '<div class="section-label" style="margin-top:16px">本次不用做</div>';
    html += `<div class="nodocard">${sug.do_not.map((text) => `<span class="nodo">${esc(text)}</span>`).join('')}<span class="nodo-note">${esc(sug.do_not_note || '')}</span></div>`;
  }
  $('adviceSections').innerHTML = html;

  $('shareText').textContent = sug.share_text || '';
  const basis = (sug.basis || []).filter(Boolean);
  if (basis.length) {
    $('adviceBasis').style.display = '';
    $('adviceBasis').innerHTML = '<b>为什么这样建议</b><br>' + basis.map((text) => esc(text)).join('<br>');
  } else {
    $('adviceBasis').style.display = 'none';
  }
  $('adviceWhatNext').innerHTML = '<b>复测后会看到什么</b><br>' + esc(whatNextFor(diag.cause));
  const first = (diag.evidence || [])[0];
  if (first) {
    const tone = first.tone === 'red' ? 'color:#C9463D' : (first.tone === 'green' ? 'color:#1F7A45' : 'color:#A19887');
    $('adviceChange').style.display = '';
    $('adviceChange').innerHTML = `<b>改前 / 改后</b>
      <div style="display:flex;justify-content:space-between;margin-top:4px"><span>改前 · ${esc(first.label)}</span><b style="${tone}">${esc(first.value)}${first.unit ? ' ' + esc(first.unit) : ''}</b></div>
      <div style="display:flex;justify-content:space-between;margin-top:3px"><span>改后 · 待复测</span><span style="color:#A19887">—</span></div>`;
  } else {
    $('adviceChange').style.display = 'none';
  }
  $('btnNewSession').innerHTML = data.config.role === 'host'
    ? '<svg class="icon"><use href="#i-refresh"/></svg>生成新测试码'
    : '<svg class="icon"><use href="#i-refresh"/></svg>重新测试';
}

/* ------------------------------------------------------------- history screen */

async function loadHistory() {
  try {
    const res = await api('/api/history');
    renderHistory(res.items || []);
  } catch (err) {
    toast(err.message, 'err');
  }
}

function renderHistory(items) {
  const wrap = $('historyList');
  if (!items.length) {
    wrap.innerHTML = `<div class="empty-card">
      <svg class="icon"><use href="#i-history"/></svg>
      <div class="empty-title">还没有历史报告</div>
      <div class="empty-text">每次结束测量后，报告会自动保存在本机的 data/reports 目录。</div>
    </div>`;
    return;
  }
  wrap.innerHTML = items.map((item) => {
    const role = item.role === 'friend' ? '朋友' : '主机';
    const duration = item.duration_sec ? `${Math.round(item.duration_sec)} 秒` : '—';
    const size = item.size ? `${Math.ceil(item.size / 1024)} KB` : '';
    return `<div class="history-item">
      <div class="history-main">
        <div class="history-title">会话 ${esc(item.session_id || '—')} · ${role}报告</div>
        <div class="history-sub">${esc(fmtDateTime(item.created_at_ms))} · ${duration} · ${size}</div>
      </div>
      <a class="btn btn-ghost btn-sm" href="/api/history/download?name=${encodeURIComponent(item.name)}">下载</a>
    </div>`;
  }).join('');
}

/* ----------------------------------------------------------------- actions */

async function openManual() {
  if (!app.data) return;
  const cfg = app.data.config || {};
  const log = app.data.effective_log || {};
  $('mfNodeHost').value = cfg.node_host || '';
  $('mfRemotePort').value = cfg.remote_port || '';
  $('mfLocalPort').value = cfg.local_port || '';
  $('mfPublicRef').value = cfg.public_ref || '';
  $('mfDuration').value = cfg.duration_sec || 300;
  $('mfUploadLimit').value = cfg.upload_limit_mbps || '';
  $('mfLogPath').value = cfg.server_log_path || '';
  $('mfLogPath').placeholder = log.path ? `自动识别：${log.path}` : '例如 D:\\mc-server\\logs\\latest.log';
  $('modalManual').classList.add('open');
}

function closeModals() {
  $$('.modal-backdrop').forEach((el) => el.classList.remove('open'));
}

async function saveManual() {
  const payload = {
    node_host: $('mfNodeHost').value.trim(),
    remote_port: Number($('mfRemotePort').value),
    local_port: Number($('mfLocalPort').value),
    public_ref: $('mfPublicRef').value.trim(),
    duration_sec: Number($('mfDuration').value),
    upload_limit_mbps: Number($('mfUploadLimit').value || 0),
    server_log_path: $('mfLogPath').value.trim(),
  };
  if (!payload.node_host) {
    toast('请填写中转节点地址', 'warn');
    return;
  }
  if (!payload.remote_port || !payload.local_port) {
    toast('端口不能为空', 'warn');
    return;
  }
  try {
    await api('/api/config', { method: 'POST', body: payload });
    closeModals();
    await loadState();
    toast('设置已保存；需要重新生成测试码', 'ok');
    showScreen('start');
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function changeRole(role) {
  if (!app.data) return;
  if (app.data.config.role === role) {
    showScreen('start');
    return;
  }
  const session = app.data.session;
  if (session && ['running', 'stopping'].includes(session.status)) {
    toast('测量进行中，不能切换角色', 'warn');
    return;
  }
  if ((session || app.data.own_report) && !confirm('切换角色会清空当前会话和报告（旧报告仍保存在历史记录里），确定继续？')) {
    return;
  }
  try {
    await api('/api/config', { method: 'POST', body: { role } });
    app.codeDraft = '';
    await loadState();
    toast(`已切换为${roleLabel(role)}`, 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function redetect() {
  if (!app.data) return;
  const session = app.data.session;
  if (session && ['running', 'stopping'].includes(session.status)) {
    toast('测量进行中，不能重新识别', 'warn');
    return;
  }
  if ((session || app.data.own_report || (app.data.manual_fields || []).length) &&
      !confirm('重新识别会清空手动设置和当前会话（旧报告仍保存在历史记录里），确定继续？')) {
    return;
  }
  app.detectionRequested = true;
  toast('正在重新识别本机网络与穿透配置…', 'ok');
  try {
    await api('/api/detect', { method: 'POST' });
    await loadState();
    showScreen('start');
  } catch (err) {
    app.detectionRequested = false;
    toast(err.message, 'err');
  }
}

async function generateCode() {
  if (!app.data) return;
  if (app.data.own_report && !confirm('生成新的测试码会开始新会话（旧报告仍保存在历史记录里），确定继续？')) {
    return;
  }
  try {
    await api('/api/session/prepare', { method: 'POST' });
    await loadState();
    toast('测试码已生成', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function startSession() {
  if (!app.data) return;
  try {
    await api('/api/session/start', { method: 'POST' });
    await loadState({ silent: true });
    showScreen('live');
    if (app.data.session && app.data.session.status === 'running') startLivePolling();
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function applyCode() {
  const input = $('codePaste');
  const code = String((input && input.value) || app.codeDraft || '').trim();
  if (!code) {
    toast('请先粘贴测试码', 'warn');
    return;
  }
  try {
    await api('/api/session/apply_code', { method: 'POST', body: { code } });
    app.codeDraft = '';
    await loadState();
    toast('测试码已应用', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function markEvent() {
  if (!app.data) return;
  try {
    const role = app.data.config.role;
    await api('/api/session/mark', { method: 'POST', body: { label: role === 'host' ? '朋友掉线' : '掉线时刻' } });
    const res = await api('/api/live');
    app.live = res.session;
    renderLive(app.live);
    toast('已标记掉线时刻', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function stopSession() {
  if (!app.data) return;
  const btn = $('btnStop');
  btn.disabled = true;
  btn.textContent = '正在生成…';
  try {
    await api('/api/session/stop', { method: 'POST' });
    await loadState({ silent: true });
    stopLivePolling();
    showScreen('report');
    toast('报告已生成', 'ok');
  } catch (err) {
    toast(err.message, 'err');
    await loadState({ silent: true });
    renderLive(app.live);
  }
}

async function newSession(confirmFirst) {
  if (!app.data) return;
  const session = app.data.session;
  if (session && ['running', 'stopping'].includes(session.status)) {
    toast('测量进行中', 'warn');
    return;
  }
  if (confirmFirst && !confirm('开始新一轮测量？旧报告仍保存在历史记录里。')) return;
  try {
    await api('/api/session/new', { method: 'POST' });
    app.live = null;
    await loadState();
    showScreen('start');
    if (app.data.config.role === 'host' && app.data.test_code) toast('新的测试码已生成', 'ok');
    else toast('当前会话已清空，等待主机发来新的测试码', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function exportReport() {
  if (!app.data || !app.data.own_report) {
    toast('当前还没有自己的报告', 'warn');
    return;
  }
  try {
    const res = await fetch('/api/report/export');
    if (!res.ok) {
      let message = '导出失败';
      try { message = (await res.json()).error || message; } catch (err) { /* ignore */ }
      toast(message, 'err');
      return;
    }
    const blob = await res.blob();
    const own = app.data.own_report;
    const filename = `mc-netdiag-${own.session_id || 'session'}-${own.role || 'report'}.json`;
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 3000);
    toast('报告已导出', 'ok');
  } catch (err) {
    toast(`导出失败：${err.message}`, 'err');
  }
}

async function copyVerdict() {
  const diag = app.data && app.data.diagnosis;
  if (!diag) {
    toast('还没有判定结果', 'warn');
    return;
  }
  const lines = [diag.verdict || '', diag.summary || ''];
  if (diag.confidence_label) lines.push(`置信度：${diag.confidence_label}`);
  if (diag.window && diag.window.start_ms && diag.window.end_ms) {
    lines.push(`窗口：${fmtWindow(diag.window.start_ms, diag.window.end_ms)}`);
  }
  (diag.evidence || []).forEach((item) => {
    lines.push(`${item.label}：${item.value}${item.unit ? ' ' + item.unit : ''}（${item.sub}）`);
  });
  lines.push('');
  lines.push('这是自动诊断工具给出的参考结论，建议按建议清单复测确认。');
  copyText(lines.join('\n'), '结论已复制');
}

/* -------------------------------------------------------------------- init */

function bindEvents() {
  document.addEventListener('click', (event) => {
    const nav = event.target.closest('.nav-item[data-screen]');
    if (nav) {
      showScreen(nav.dataset.screen);
      return;
    }
    const role = event.target.closest('.role-card[data-role]');
    if (role) {
      changeRole(role.dataset.role);
      return;
    }
    const action = event.target.closest('[data-action]');
    if (action) {
      const name = action.dataset.action;
      switch (name) {
        case 'import': $('importFile').click(); break;
        case 'export': exportReport(); break;
        case 'settings': openManual(); break;
        case 'help': $('modalHelp').classList.add('open'); break;
        case 'closeModal': closeModals(); break;
        case 'saveManual': saveManual(); break;
        case 'redetect': redetect(); break;
        case 'generate': generateCode(); break;
        case 'start': startSession(); break;
        case 'mark': markEvent(); break;
        case 'stop': stopSession(); break;
        case 'applyCode': applyCode(); break;
        case 'copyCode': copyText($('codeText')?.value || app.data?.test_code || '', '测试码已复制'); break;
        case 'copyVerdict': copyVerdict(); break;
        case 'retest': newSession(true); break;
        case 'goAdvice': showScreen('advice'); break;
        case 'goReport': showScreen('report'); break;
        case 'copyShare': copyText(app.data?.suggestions?.share_text || '', '清单已复制'); break;
        case 'newSession': newSession(false); break;
        case 'refreshHistory': loadHistory(); break;
        case 'exit':
          if (confirm('退出本地服务？浏览器页面会断开，需要重新启动程序才能再次使用。')) {
            api('/api/exit', { method: 'POST', body: {} }).then(() => {
              toast('本地服务已退出，可以关闭这个页面。', 'ok', 5000);
            }).catch((err) => toast(err.message, 'err'));
          }
          break;
        default: break;
      }
      return;
    }
    const backdrop = event.target.closest('.modal-backdrop');
    if (backdrop && event.target === backdrop) closeModals();
  });

  $('importFile').addEventListener('change', async (event) => {
    const file = event.target.files && event.target.files[0];
    if (!file) return;
    try {
      const text = await file.text();
      let report;
      try {
        report = JSON.parse(text);
      } catch (err) {
        throw new Error('文件不是合法的 JSON');
      }
      await api('/api/report/import', { method: 'POST', body: { report } });
      await loadState();
      showScreen('report');
      toast('已合并对方报告', 'ok');
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      event.target.value = '';
    }
  });

  document.addEventListener('input', (event) => {
    if (event.target && event.target.id === 'codePaste') {
      app.codeDraft = event.target.value;
    }
  });

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') closeModals();
  });
}

async function init() {
  bindEvents();
  await loadState();
  if (!app.data) return;
  const requested = new URLSearchParams(window.location.search).get('screen');
  const session = app.data.session;
  if (requested && ['start', 'live', 'report', 'advice', 'history'].includes(requested)) {
    showScreen(requested);
  } else if (session && ['running', 'stopping'].includes(session.status)) {
    showScreen('live');
  } else if (app.data.own_report) {
    showScreen('report');
  } else {
    showScreen('start');
  }
  renderAll();
}

document.addEventListener('DOMContentLoaded', init);
