"""Merge two measurement reports, produce a verdict and suggestions."""
from __future__ import annotations

import statistics

LOSS_THRESHOLD = 5.0
MIN_STATS = 4
MIN_OVERLAP_MS = 5000
CONFIDENCE_LABELS = {
    "high": "高置信度",
    "medium_high": "中高置信度",
    "medium": "中置信度",
    "low": "低置信度",
}
CAUSE_LABELS = {
    "host_local": "主机本地网络",
    "friend_local": "朋友本地网络",
    "host_link": "主机 → 中转节点",
    "friend_link": "朋友 → 中转节点",
    "relay_node": "中转节点",
    "host_server": "主机服务端",
    "host_upload": "主机上传带宽",
    "both_local": "双方本地网络",
    "no_evidence": "未发现明显异常",
    "insufficient": "证据不足",
    "waiting": "等待对方报告",
}
TARGET_LABELS = {"gateway": "网关", "public": "公网参照", "relay": "中转节点"}


def _offset(report):
    try:
        return float(report.get("clock_offset_ms") or 0.0)
    except Exception:
        return 0.0


def _true(report, t):
    try:
        return float(t) + _offset(report)
    except Exception:
        return 0.0


def _true_samples(report, key):
    out = []
    for sample in (report.get("samples") or {}).get(key, []) or []:
        try:
            out.append((_true(report, sample.get("t", 0)), bool(sample.get("ok")), sample.get("rtt")))
        except Exception:
            continue
    out.sort(key=lambda item: item[0])
    return out


def _true_events(report):
    out = []
    for event in report.get("events") or []:
        item = dict(event)
        item["t"] = _true(report, event.get("t", 0))
        out.append(item)
    out.sort(key=lambda item: item["t"])
    return out


def _report_window(report):
    start = _true(report, report.get("started_at_ms", 0))
    end = _true(report, report.get("ended_at_ms", report.get("started_at_ms", 0)))
    if end < start:
        start, end = end, start
    return start, end


def _target_label(report, key):
    for target in report.get("targets") or []:
        if target.get("key") == key and target.get("label"):
            return str(target["label"])
    return TARGET_LABELS.get(key, key)


def _stats(report, key, start, end):
    if report is None:
        return None
    rows = [row for row in _true_samples(report, key) if start <= row[0] <= end]
    total = len(rows)
    if not total:
        return None
    lost = sum(1 for row in rows if not row[1])
    rtts = [row[2] for row in rows if row[1] and row[2] is not None]
    return {
        "total": total,
        "lost": lost,
        "loss_pct": (lost / total) * 100.0 if total else 0.0,
        "avg_rtt": round(statistics.fmean(rtts), 1) if rtts else None,
        "min_rtt": round(min(rtts), 1) if rtts else None,
        "max_rtt": round(max(rtts), 1) if rtts else None,
    }


def _overlap(host_report, friend_report):
    if not host_report or not friend_report:
        return None
    hs, he = _report_window(host_report)
    fs, fe = _report_window(friend_report)
    start, end = max(hs, fs), min(he, fe)
    if end <= start:
        return None
    return start, end


def _loss_clusters(report, start, end):
    clusters = []
    if not report:
        return clusters
    for key in ("gateway", "public", "relay"):
        rows = [row for row in _true_samples(report, key) if start <= row[0] <= end]
        current = []
        for t, ok, _rtt in rows:
            if not ok:
                if current and t - current[-1] > 3000:
                    clusters.extend(_close_cluster(key, current))
                    current = []
                current.append(t)
            else:
                clusters.extend(_close_cluster(key, current))
                current = []
        clusters.extend(_close_cluster(key, current))
    return clusters


def _close_cluster(key, times):
    if len(times) < 2:
        return []
    return [
        {
            "key": key,
            "start": times[0],
            "end": times[-1],
            "count": len(times),
            "duration": times[-1] - times[0],
        }
    ]


def _pad_window(start, end, lo, hi, min_len=10000.0, pad=1500.0):
    s = max(lo, start - pad)
    e = min(hi, end + pad)
    if e - s < min_len:
        need = min_len - (e - s)
        s2 = max(lo, s - need / 2.0)
        e2 = min(hi, e + need / 2.0)
        s, e = s2, e2
        if e - s < min_len:
            if s <= lo + 1:
                e = min(hi, s + min_len)
            elif e >= hi - 1:
                s = max(lo, e - min_len)
    if e <= s:
        return lo, hi
    return s, e


def _dropout_events(report):
    return [
        event
        for event in _true_events(report)
        if event.get("type") in ("manual_dropout", "log_dropout")
    ]


def _pick_focus(host_report, friend_report, overlap, only_report=None):
    if only_report is not None:
        start, end = _report_window(only_report)
        return start, end, "report"
    lo, hi = overlap
    clusters = _loss_clusters(host_report, lo, hi) + _loss_clusters(friend_report, lo, hi)
    if clusters:
        best = max(clusters, key=lambda item: (item["duration"], item["count"]))
        start, end = _pad_window(best["start"], best["end"], lo, hi)
        return start, end, "loss_cluster"

    events = _dropout_events(host_report) + _dropout_events(friend_report)
    events = [event for event in events if lo <= event["t"] <= hi]
    if events:
        event = min(events, key=lambda item: item["t"])
        if event.get("type") == "log_dropout":
            start, end = event["t"] - 35000.0, event["t"] + 5000.0
        else:
            start, end = event["t"] - 2000.0, event["t"] + 28000.0
        start, end = _pad_window(start, end, lo, hi, min_len=0.0, pad=0.0)
        return start, end, "event"

    return lo, hi, "overlap"


def _rolling_series(report, key, start, end, window_n=10):
    if not report:
        return []
    rows = _true_samples(report, key)
    history = []
    out = []
    for t, ok, rtt in rows:
        if t < start - 15000:
            continue
        if t > end:
            break
        history.append(ok)
        if len(history) > window_n:
            history.pop(0)
        if t >= start:
            loss = 100.0 * sum(1 for item in history if not item) / len(history)
            out.append(
                {
                    "t": round(t, 1),
                    "loss": round(loss, 1),
                    "ok": ok,
                    "rtt": rtt,
                }
            )
    return out


def _peak_upload(report, start, end):
    if not report:
        return None
    values = []
    for item in report.get("upload") or []:
        t = _true(report, item.get("t", 0))
        if start <= t <= end and item.get("mbps") is not None:
            values.append(float(item["mbps"]))
    return max(values) if values else None


def _count_lag(report, start, end):
    if not report:
        return 0
    return sum(
        1
        for event in _true_events(report)
        if event.get("type") == "server_lag" and start <= event["t"] <= end
    )


def _upload_card(report, start, end, waiting_friend=False):
    label = "本机上传" if waiting_friend else "主机上传"
    if not report:
        return {"label": label, "value": "—", "unit": "", "sub": "无数据", "tone": "gray"}
    peak = _peak_upload(report, start, end)
    limit = (report.get("config") or {}).get("upload_limit_mbps") or 0
    if peak is None:
        return {"label": label, "value": "—", "unit": "", "sub": "未采集到上传速率", "tone": "gray"}
    if limit:
        pct = peak / float(limit) * 100.0
        tone = "red" if pct >= 85 else "green"
        return {
            "label": label,
            "value": f"{pct:.0f}%",
            "unit": "占用",
            "sub": f"峰值 {peak:.1f} / {limit:.0f} Mbps",
            "tone": tone,
        }
    return {
        "label": label,
        "value": f"{peak:.1f}",
        "unit": "Mbps",
        "sub": "峰值 · 未设上行上限",
        "tone": "green",
    }


def _server_card(report, start, end, waiting_friend=False):
    label = "主机服务端"
    if not report:
        return {"label": label, "value": "—", "unit": "", "sub": "无数据", "tone": "gray"}
    if report.get("role") != "host":
        return {"label": label, "value": "—", "unit": "", "sub": "等待主机报告", "tone": "gray"}
    server = report.get("server") or {}
    if not server.get("log_available"):
        return {"label": label, "value": "未检测", "unit": "", "sub": "未找到服务端日志", "tone": "gray"}
    lag = _count_lag(report, start, end)
    if lag:
        return {
            "label": label,
            "value": "卡顿",
            "unit": "",
            "sub": f"{lag} 次 Can't keep up",
            "tone": "red",
        }
    return {
        "label": label,
        "value": "正常",
        "unit": "",
        "sub": "无 Can't keep up",
        "tone": "green",
    }


def _loss_card(label, stats):
    if not stats:
        return {"label": label, "value": "—", "unit": "", "sub": "无数据", "tone": "gray"}
    tone = "red" if stats["loss_pct"] >= LOSS_THRESHOLD else "green"
    loss_text = "0%" if stats["loss_pct"] < 0.5 else f"{stats['loss_pct']:.0f}%"
    return {
        "label": label,
        "value": loss_text,
        "unit": "丢包",
        "sub": f"{stats['lost']} 次超时 / {stats['total']} 样本",
        "tone": tone,
    }


def _median(values):
    values = [value for value in values if value is not None]
    return round(statistics.median(values), 1) if values else None


def _node_rtt(host_report, friend_report, start, end, focus_key="relay"):
    values = []
    for report in (host_report, friend_report):
        if not report:
            continue
        for t, ok, rtt in _true_samples(report, focus_key):
            if ok and rtt is not None and start <= t <= end:
                values.append(float(rtt))
    return _median(values)


def _loss_reason(label, stats):
    if not stats:
        return f"{label}：无数据"
    return f"{label}：{stats['loss_pct']:.0f}% 丢包（{stats['lost']} 次超时 / {stats['total']} 样本）"


def _evidence_for_cause(cause, host_report, friend_report, start, end):
    """Return the four headline evidence cards."""
    h_relay = _stats(host_report, "relay", start, end) if host_report else None
    f_relay = _stats(friend_report, "relay", start, end) if friend_report else None
    h_gw = _stats(host_report, "gateway", start, end) if host_report else None
    f_gw = _stats(friend_report, "gateway", start, end) if friend_report else None
    h_up = _upload_card(host_report, start, end)
    h_srv = _server_card(host_report, start, end)

    f_relay_card = _loss_card("朋友 → 中转节点", f_relay)
    h_relay_card = _loss_card("主机 → 中转节点", h_relay)
    f_gw_card = _loss_card("朋友 → 网关", f_gw)
    h_gw_card = _loss_card("主机 → 网关", h_gw)

    if cause == "friend_local":
        return [f_gw_card, f_relay_card, h_relay_card, h_srv]
    if cause == "host_local":
        return [h_gw_card, h_relay_card, f_relay_card, f_gw_card]
    if cause == "relay_node":
        return [h_relay_card, f_relay_card, h_gw_card, h_srv]
    if cause == "host_link":
        return [h_relay_card, h_gw_card, f_relay_card, h_srv]
    if cause == "host_server":
        return [h_srv, h_relay_card, f_relay_card, h_gw_card]
    if cause == "host_upload":
        return [h_up, h_relay_card, f_relay_card, h_gw_card]
    if cause == "no_evidence":
        return [h_relay_card, f_relay_card, h_gw_card, f_gw_card]
    if cause == "both_local":
        return [h_gw_card, f_gw_card, h_relay_card, f_relay_card]
    # friend_link and fallbacks
    return [f_relay_card, h_relay_card, h_gw_card, h_srv]


def _reason_items(cause, host_report, friend_report, start, end, window_seconds):
    h_relay = _stats(host_report, "relay", start, end) if host_report else None
    f_relay = _stats(friend_report, "relay", start, end) if friend_report else None
    h_gw = _stats(host_report, "gateway", start, end) if host_report else None
    f_gw = _stats(friend_report, "gateway", start, end) if friend_report else None
    h_up = _upload_card(host_report, start, end)
    h_srv = _server_card(host_report, start, end)
    h_lag = _count_lag(host_report, start, end)
    node_rtt = _node_rtt(host_report, friend_report, start, end)
    reasons = []

    def add(text, tone):
        reasons.append({"tone": tone, "text": text})

    def loss_tone(stats):
        return "warn" if stats and stats["loss_pct"] >= LOSS_THRESHOLD else "ok"

    if cause in ("friend_local", "friend_link"):
        if friend_report:
            add(_loss_reason("朋友 → 节点", f_relay), loss_tone(f_relay))
        if host_report:
            add(_loss_reason("主机 → 节点", h_relay), loss_tone(h_relay))
            add(_loss_reason("主机 → 网关", h_gw), loss_tone(h_gw))
        if cause == "friend_local":
            add(_loss_reason("朋友 → 网关", f_gw), loss_tone(f_gw))
        else:
            add(f"主机上传：{h_up['value']} {h_up['unit']}（{h_up['sub']}）".replace("  ", " "), "warn" if h_up["tone"] == "red" else "ok")
        add(f"服务端：{h_srv['value']}（{h_srv['sub']}）", "warn" if h_srv["tone"] == "red" else "ok")
    elif cause in ("host_local", "host_link"):
        if host_report:
            add(_loss_reason("主机 → 网关", h_gw), loss_tone(h_gw))
            add(_loss_reason("主机 → 节点", h_relay), loss_tone(h_relay))
        if cause == "host_local":
            add(_loss_reason("朋友 → 网关", f_gw), loss_tone(f_gw))
            add(_loss_reason("朋友 → 节点", f_relay), loss_tone(f_relay))
        else:
            add(f"主机上传：{h_up['value']} {h_up['unit']}（{h_up['sub']}）".replace("  ", " "), "warn" if h_up["tone"] == "red" else "ok")
            add(f"朋友 → 节点：{f_relay['loss_pct']:.0f}% 丢包" if f_relay else "朋友 → 节点：无数据", "ok" if not f_relay or f_relay["loss_pct"] < LOSS_THRESHOLD else "warn")
        add(f"服务端：{h_srv['value']}（{h_srv['sub']}）", "warn" if h_srv["tone"] == "red" else "ok")
    elif cause == "relay_node":
        add(_loss_reason("主机 → 节点", h_relay), loss_tone(h_relay))
        add(_loss_reason("朋友 → 节点", f_relay), loss_tone(f_relay))
        add(_loss_reason("主机 → 网关", h_gw), loss_tone(h_gw))
        add(_loss_reason("朋友 → 网关", f_gw), loss_tone(f_gw))
        if node_rtt is not None:
            add(f"节点整体延迟中位数：{node_rtt:.0f} ms", "info")
    elif cause == "host_server":
        add(f"服务端：{h_srv['value']}（{h_srv['sub']}）", "warn" if h_lag else "ok")
        add(_loss_reason("主机 → 节点", h_relay), loss_tone(h_relay))
        add(_loss_reason("朋友 → 节点", f_relay), loss_tone(f_relay))
        add(_loss_reason("主机 → 网关", h_gw), loss_tone(h_gw))
        add(f"主机上传：{h_up['value']} {h_up['unit']}（{h_up['sub']}）".replace("  ", " "), "warn" if h_up["tone"] == "red" else "ok")
    elif cause == "host_upload":
        add(
            f"主机上传：{h_up['value']} {h_up['unit']}（{h_up['sub']}）".replace("  ", " "),
            "warn" if h_up["tone"] == "red" else "ok",
        )
        add(_loss_reason("主机 → 节点", h_relay), loss_tone(h_relay))
        add(_loss_reason("朋友 → 节点", f_relay), loss_tone(f_relay))
        add(_loss_reason("主机 → 网关", h_gw), loss_tone(h_gw))
        add(f"服务端：{h_srv['value']}（{h_srv['sub']}）", "warn" if h_srv["tone"] == "red" else "ok")
    elif cause == "both_local":
        add(_loss_reason("主机 → 网关", h_gw), loss_tone(h_gw))
        add(_loss_reason("朋友 → 网关", f_gw), loss_tone(f_gw))
        add(_loss_reason("主机 → 节点", h_relay), loss_tone(h_relay))
        add(_loss_reason("朋友 → 节点", f_relay), loss_tone(f_relay))
    elif cause == "no_evidence":
        add(_loss_reason("主机 → 节点", h_relay), loss_tone(h_relay))
        add(_loss_reason("朋友 → 节点", f_relay), loss_tone(f_relay))
        add(_loss_reason("主机 → 网关", h_gw), loss_tone(h_gw))
        add(_loss_reason("朋友 → 网关", f_gw), loss_tone(f_gw))
        add(f"服务端：{h_srv['value']}（{h_srv['sub']}）", "warn" if h_srv["tone"] == "red" else "ok")
    else:
        add("已收到双方报告", "info")
    return reasons[:6]


def _unresolved_for(cause):
    return {
        "friend_link": [
            "朋友本地 Wi-Fi 抖动（中高）",
            "节点对朋友所在运营商的线路拥塞（中）",
            "朋友后台下载占用（中）",
        ],
        "friend_local": [
            "朋友本地路由器 / 宽带问题（中高）",
            "朋友 Wi-Fi 干扰或信号弱（中）",
        ],
        "host_link": [
            "主机到节点的路径拥塞（中高）",
            "节点对主机运营商的线路问题（中）",
        ],
        "host_local": [
            "主机本地路由器 / 宽带问题（中高）",
            "主机 Wi-Fi 干扰或信号弱（中）",
        ],
        "relay_node": [
            "免费 / 共享节点高峰拥塞（中高）",
            "节点到双方运营商的线路问题（中）",
        ],
        "host_server": [
            "服务端实体 / 区块过多（中高）",
            "主机磁盘或内存不足（中）",
        ],
        "host_upload": [
            "上行被其他程序占满（中高）",
            "路由器 QoS / 缓冲膨胀（中）",
        ],
        "no_evidence": [
            "掉线瞬间不在测试窗口内（中高）",
            "瞬时抖动未被 1 秒采样捕捉（中）",
        ],
        "both_local": [
            "双方本地网络同时异常（中）",
            "测试期间共同路径异常（低）",
        ],
    }.get(cause, [])


def _why_not(cause):
    return {
        "friend_link": "主机 → 节点与主机 → 网关同期均无明显丢包，节点侧未见整体拥塞；仍需换热点复测确认朋友本地链路。",
        "host_link": "朋友 → 节点与朋友 → 网关同期均无明显丢包，节点侧未见整体拥塞；仍需换热点复测确认主机本地链路。",
        "friend_local": "主机侧与中转节点同期无异常，异常同时出现在朋友网关与其到节点链路。",
        "host_local": "朋友侧与中转节点同期无异常，异常同时出现在主机网关与其到节点链路。",
        "relay_node": "双方本地网关同期无明显丢包，异常同时集中在双方到中转节点这一段。",
        "host_server": "双方到节点与本地网关均未见明显丢包，但主机日志出现卡顿关键字。",
        "host_upload": "网络丢包不明显，但主机上传接近设定上限。",
        "both_local": "双方网关同时出现丢包，优先分别检查本地网络。",
    }.get(cause, "")


def _summary(cause, waiting_role=None):
    if cause == "waiting":
        who = "主机" if waiting_role == "host" else "朋友"
        return f"已收到{who}报告，导入对方报告后才能合并判断；先列出本侧观测。"
    return {
        "friend_link": "证据指向朋友侧链路；主机本地网络、服务端与上行暂未见异常。",
        "friend_local": "证据指向朋友本地网络；主机侧与节点暂未见异常。",
        "host_link": "证据指向主机到中转节点这一段；朋友侧暂未见异常。",
        "host_local": "证据指向主机本地网络；朋友侧与节点暂未见异常。",
        "relay_node": "双方到中转节点同时异常，主机与朋友本地网络均未见明显丢包。",
        "host_server": "网络链路未见明显异常，但主机服务端出现卡顿日志。",
        "host_upload": "主机上传接近设定上限，网络丢包不明显。",
        "both_local": "双方本地网关均出现丢包，优先分别检查本地网络。",
        "no_evidence": "两端测量未发现明显丢包或卡顿；可能是瞬时故障或测试窗口未覆盖。",
        "insufficient": "现有数据不足以判断是哪一方。",
    }.get(cause, "")


def _confidence(cause, host_report, friend_report, start, end, lane_ok):
    if cause in ("waiting", "insufficient"):
        return None
    if cause in ("no_evidence",):
        return "low"
    if cause in ("host_server", "host_upload", "relay_node", "both_local"):
        base = "medium"
    else:
        base = "medium_high"
    # If either side's clock was not synchronised, be a little conservative.
    if host_report and friend_report:
        if not (host_report.get("clock_synced") and friend_report.get("clock_synced")):
            if base == "medium_high":
                base = "medium"
    if cause in ("host_local", "friend_local", "host_link", "friend_link"):
        if not lane_ok:
            base = "medium"
    return base


def _waiting_diagnosis(report):
    role = report.get("role")
    start, end = _report_window(report)
    evidence = []
    if role == "host":
        evidence = [
            _loss_card("主机 → 网关", _stats(report, "gateway", start, end)),
            _loss_card("主机 → 中转节点", _stats(report, "relay", start, end)),
            _upload_card(report, start, end),
            _server_card(report, start, end),
        ]
    else:
        evidence = [
            _loss_card("朋友 → 网关", _stats(report, "gateway", start, end)),
            _loss_card("朋友 → 中转节点", _stats(report, "relay", start, end)),
            _upload_card(report, start, end, waiting_friend=True),
            {"label": "主机服务端", "value": "—", "unit": "", "sub": "等待主机报告", "tone": "gray"},
        ]
    reasons = []
    if role == "host":
        reasons = [
            {"tone": "ok" if (_stats(report, "relay", start, end) or {}).get("loss_pct", 0) < LOSS_THRESHOLD else "warn", "text": _loss_reason("主机 → 节点", _stats(report, "relay", start, end))},
            {"tone": "ok" if (_stats(report, "gateway", start, end) or {}).get("loss_pct", 0) < LOSS_THRESHOLD else "warn", "text": _loss_reason("主机 → 网关", _stats(report, "gateway", start, end))},
            {"tone": "info", "text": "等待朋友启动同一测试码，导入朋友报告后合并判断。"},
        ]
    else:
        reasons = [
            {"tone": "ok" if (_stats(report, "relay", start, end) or {}).get("loss_pct", 0) < LOSS_THRESHOLD else "warn", "text": _loss_reason("朋友 → 节点", _stats(report, "relay", start, end))},
            {"tone": "ok" if (_stats(report, "gateway", start, end) or {}).get("loss_pct", 0) < LOSS_THRESHOLD else "warn", "text": _loss_reason("朋友 → 网关", _stats(report, "gateway", start, end))},
            {"tone": "info", "text": "等待主机启动同一测试码，导入主机报告后合并判断。"},
        ]
    series = None
    if role == "host":
        series = _rolling_series(report, "relay", start, end)
    else:
        series = _rolling_series(report, "relay", start, end)
    chart = {
        "start_ms": start,
        "end_ms": end,
        "focus_start_ms": None,
        "focus_end_ms": None,
        "host": series if role == "host" else [],
        "friend": series if role == "friend" else [],
    }
    return {
        "status": "waiting",
        "cause": "waiting",
        "label": CAUSE_LABELS["waiting"],
        "verdict": "等待对方报告",
        "confidence": None,
        "confidence_label": None,
        "summary": _summary("waiting", waiting_role=role),
        "window": {"start_ms": start, "end_ms": end, "source": "report"},
        "evidence": evidence,
        "reasons": reasons,
        "unresolved": [],
        "why_not": "",
        "rule_note": "同一时间窗口内，只有一端丢包、另一端正常 → 倾向该端链路；双方同时异常 → 节点或共同路径。",
        "chart": chart,
    }


def _insufficient_diagnosis(host_report, friend_report, message, chart_start=None, chart_end=None):
    start = chart_start
    end = chart_end
    if start is None or end is None:
        start, end = _overlap(host_report, friend_report) or (None, None)
    if start is None or end is None:
        start, end = _report_window(host_report or friend_report or {})
    evidence = []
    if host_report:
        evidence.append(_loss_card("主机 → 中转节点", _stats(host_report, "relay", start, end)))
    if friend_report:
        evidence.append(_loss_card("朋友 → 中转节点", _stats(friend_report, "relay", start, end)))
    if host_report and len(evidence) < 4:
        evidence.append(_loss_card("主机 → 网关", _stats(host_report, "gateway", start, end)))
    if friend_report and len(evidence) < 4:
        evidence.append(_loss_card("朋友 → 网关", _stats(friend_report, "gateway", start, end)))
    while len(evidence) < 4:
        evidence.append({"label": "—", "value": "—", "unit": "", "sub": "无数据", "tone": "gray"})
    reasons = [{"tone": "warn", "text": message}]
    return {
        "status": "insufficient",
        "cause": "insufficient",
        "label": CAUSE_LABELS["insufficient"],
        "verdict": "证据不足",
        "confidence": None,
        "confidence_label": None,
        "summary": message,
        "window": {"start_ms": start, "end_ms": end, "source": "overlap"},
        "evidence": evidence[:4],
        "reasons": reasons,
        "unresolved": ["两端测量窗口重叠不足", "两端时钟未同步"],
        "why_not": "",
        "rule_note": "同一时间窗口内，只有一端丢包、另一端正常 → 倾向该端链路；双方同时异常 → 节点或共同路径。",
        "chart": {
            "start_ms": start,
            "end_ms": end,
            "focus_start_ms": None,
            "focus_end_ms": None,
            "host": _rolling_series(host_report, "relay", start, end) if host_report else [],
            "friend": _rolling_series(friend_report, "relay", start, end) if friend_report else [],
        },
    }


def diagnose(host_report, friend_report):
    """Build a diagnosis from one or two reports.

    host_report / friend_report are the report dicts for those roles; either
    may be None while waiting for the other side.
    """
    if host_report and friend_report:
        pass
    elif host_report:
        return _waiting_diagnosis(host_report)
    elif friend_report:
        return _waiting_diagnosis(friend_report)
    else:
        return _insufficient_diagnosis(None, None, "还没有任何测量报告。")

    overlap = _overlap(host_report, friend_report)
    if overlap is None:
        hs, he = _report_window(host_report)
        fs, fe = _report_window(friend_report)
        return _insufficient_diagnosis(
            host_report, friend_report, "两份报告的时间窗口没有重叠，无法对齐。", None, None
        ) | {"window": {"start_ms": min(hs, fs), "end_ms": max(he, fe), "source": "none"}}

    lo, hi = overlap
    if hi - lo < MIN_OVERLAP_MS:
        return _insufficient_diagnosis(
            host_report, friend_report, "两份报告的时间窗口重叠太短，无法判断。", lo, hi
        )

    focus_start, focus_end, focus_source = _pick_focus(host_report, friend_report, overlap)
    window_s = max(1.0, (focus_end - focus_start) / 1000.0)

    h_relay = _stats(host_report, "relay", focus_start, focus_end)
    f_relay = _stats(friend_report, "relay", focus_start, focus_end)
    h_gw = _stats(host_report, "gateway", focus_start, focus_end)
    f_gw = _stats(friend_report, "gateway", focus_start, focus_end)

    if not h_relay or not f_relay:
        return _insufficient_diagnosis(
            host_report, friend_report, "至少一端没有到中转节点的 ping 数据，无法比较。", focus_start, focus_end
        )
    if h_relay["total"] < MIN_STATS or f_relay["total"] < MIN_STATS:
        return _insufficient_diagnosis(
            host_report, friend_report, "掉线窗口内的样本太少，无法可靠判断。", focus_start, focus_end
        )

    hg = h_gw["loss_pct"] if h_gw and h_gw["total"] >= MIN_STATS else None
    fg = f_gw["loss_pct"] if f_gw and f_gw["total"] >= MIN_STATS else None
    hr = h_relay["loss_pct"]
    fr = f_relay["loss_pct"]
    lag_count = _count_lag(host_report, focus_start, focus_end)
    upload_peak = _peak_upload(host_report, focus_start, focus_end)
    upload_limit = (host_report.get("config") or {}).get("upload_limit_mbps") or 0
    upload_pct = (upload_peak / float(upload_limit) * 100.0) if (upload_peak is not None and upload_limit) else None

    cause = "no_evidence"
    if hg is not None and hg >= LOSS_THRESHOLD and fg is not None and fg >= LOSS_THRESHOLD:
        cause = "both_local"
    elif hg is not None and hg >= LOSS_THRESHOLD:
        cause = "host_local"
    elif fg is not None and fg >= LOSS_THRESHOLD:
        cause = "friend_local"
    elif hr >= LOSS_THRESHOLD and fr >= LOSS_THRESHOLD:
        cause = "relay_node"
    elif hr >= LOSS_THRESHOLD and fr < LOSS_THRESHOLD:
        cause = "host_link"
    elif fr >= LOSS_THRESHOLD and hr < LOSS_THRESHOLD:
        cause = "friend_link"
    elif lag_count > 0:
        cause = "host_server"
    elif upload_pct is not None and upload_pct >= 85.0:
        cause = "host_upload"
    else:
        cause = "no_evidence"

    confidence = _confidence(
        cause,
        host_report,
        friend_report,
        focus_start,
        focus_end,
        lane_ok=bool(h_gw and h_gw["loss_pct"] < LOSS_THRESHOLD),
    )
    # A focus window that is mostly caused by one short cluster is less certain.
    if cause in ("host_link", "friend_link", "host_local", "friend_local") and focus_source == "event":
        confidence = "medium" if confidence == "medium_high" else confidence

    evidence = _evidence_for_cause(cause, host_report, friend_report, focus_start, focus_end)
    reasons = _reason_items(cause, host_report, friend_report, focus_start, focus_end, window_s)
    chart_start = max(lo, focus_start - 10000.0)
    chart_end = min(hi, focus_end + 10000.0)
    chart = {
        "start_ms": chart_start,
        "end_ms": chart_end,
        "focus_start_ms": focus_start,
        "focus_end_ms": focus_end,
        "host": _rolling_series(host_report, "relay", chart_start, chart_end),
        "friend": _rolling_series(friend_report, "relay", chart_start, chart_end),
    }

    label = CAUSE_LABELS.get(cause, cause)
    verdict = f"倾向：{label}"
    return {
        "status": "ok",
        "cause": cause,
        "label": label,
        "verdict": verdict,
        "confidence": confidence,
        "confidence_label": CONFIDENCE_LABELS.get(confidence),
        "summary": _summary(cause),
        "window": {"start_ms": focus_start, "end_ms": focus_end, "source": focus_source},
        "evidence": evidence,
        "reasons": reasons,
        "unresolved": _unresolved_for(cause),
        "why_not": _why_not(cause),
        "rule_note": "同一时间窗口内，只有一端丢包、另一端正常 → 倾向该端链路；双方同时异常 → 节点或共同路径。",
        "chart": chart,
    }


# --------------------------------------------------------------- suggestions

def _item(title, tag, text, verify):
    return {"title": title, "tag": tag, "text": text, "verify": verify}


def build_suggestions(diagnosis):
    """Return the suggestion card model for the current diagnosis."""
    cause = diagnosis.get("cause", "insufficient")
    if cause == "friend_link" or cause == "friend_local":
        items1 = [
            _item(
                "换手机热点，重测 5 分钟",
                "5 分钟",
                "让朋友切到手机热点，用同一测试码再测一次，其他条件保持不变。这是区分「本地宽带 / Wi-Fi」与「到节点的路径」最快的办法。",
                "验证：丢包消失 → 朋友本地网络；仍然丢 → 节点或中间路径。",
            ),
            _item(
                "关掉后台下载，改用网线",
                "零成本",
                "网盘、直播、系统更新会占满上行 / 下行；能插网线就把朋友的 Wi-Fi 换掉。",
                "验证：朋友 → 节点丢包率下降，或延迟抖动变小。",
            ),
        ]
        items2 = [
            _item(
                "换一个双方都近的节点",
                "需对方配合",
                "不要只选主机延迟最低的节点。生成新测试码后，两边各自 ping 一遍再决定；优先同运营商、同地域。",
                "验证：双端到节点延迟都下降，丢包窗口不再出现。",
            ),
            _item(
                "仍然不行 → 改用虚拟组网或换平台",
                "备选",
                "例如 ZeroTier / Radmin VPN / Tailscale 直接组网；打洞失败仍会走中继，但可以作为对照。",
                "验证：换方案后如果不再掉线，说明问题在穿透链路 / 节点。",
            ),
        ]
        do_not = ["修改 server.properties", "关闭防火墙", "重装 Java", "升级宽带"]
        share_text = (
            "麻烦按这两步复测一下：\n"
            "1. 切手机热点，用同一个测试码再测 5 分钟；\n"
            "2. 关掉后台下载，能插网线就换成网线。\n"
            "测完把报告发我就行。我这边到节点是正常的，主要想确认这段线路，不用重装任何东西。"
        )
    elif cause in ("host_local", "host_link"):
        items1 = [
            _item(
                "主机换有线，关掉后台占用",
                "零成本",
                "把主机的 Wi-Fi 换成网线，关掉网盘、直播和系统更新；让路由器少背一点。",
                "验证：重测后主机 → 网关丢包消失。",
            ),
            _item(
                "重启光猫 / 路由器",
                "零成本",
                "断电重启光猫和路由器，等指示灯稳定后再测；确认没有别的设备在大量下载。",
                "验证：主机 → 网关和主机 → 节点同时恢复正常。",
            ),
        ]
        items2 = [
            _item(
                "换一个主机距离近的节点",
                "需对方配合",
                "节点不只看延迟，还要看丢包。换完节点后双方各测 5 分钟再对比。",
                "验证：主机 → 节点丢包下降，游戏内不再掉线。",
            ),
            _item(
                "仍然不行 → 换平台 / 虚拟组网 / 联系宽带",
                "备选",
                "如果本地网关和节点同时持续丢包，可能是宽带本身或中间路径，考虑换网络或换方案。",
                "验证：换网络或换方案后恢复。",
            ),
        ]
        do_not = ["修改 server.properties", "关闭防火墙", "重装 Java"]
        share_text = (
            "这次测到主要丢包在我这边到节点（或本地网关），我先排查自己的网络和节点；"
            "你那边先照常测就行，等我换节点 / 插网线后再一起复测。"
        )
    elif cause == "relay_node":
        items1 = [
            _item(
                "换一个双方都近的节点",
                "零成本",
                "免费 / 共享节点容易在晚高峰拥塞。换节点后双方各测 5 分钟再对比。",
                "验证：双方到节点延迟、丢包同时下降。",
            ),
            _item(
                "避开晚高峰，错峰复测",
                "零成本",
                "先在现在这个时段测一次，再换一个时段测一次，确认是不是节点拥塞。",
                "验证：不同时段结果差异明显 → 节点拥塞。",
            ),
        ]
        items2 = [
            _item(
                "付费节点 / 自建 frp",
                "需要成本",
                "自建 VPS 选在双方都近、三网都通的位置；或升级付费节点的带宽。",
                "验证：换线路后双方到节点丢包消失。",
            ),
            _item(
                "换平台或虚拟组网",
                "备选",
                "如果节点持续拥塞，换一个穿透平台或改用 ZeroTier / Radmin 等直连方案。",
                "验证：不再出现双方同时丢包。",
            ),
        ]
        do_not = ["修改 server.properties", "关闭防火墙", "重装 Java"]
        share_text = (
            "这次测到我们两边到节点同时丢包，看起来是节点或线路拥塞；"
            "我们换一个节点再测一轮，数据我留好了。"
        )
    elif cause == "host_server":
        items1 = [
            _item(
                "降低视距和模拟距离",
                "零成本",
                "在 server.properties 里把 view-distance / simulation-distance 调低，先排除世界跑图压力。",
                "验证：服务端日志不再出现 Can't keep up。",
            ),
            _item(
                "用专用服务端，不要客户端同时跑世界",
                "配置",
                "把服务端单独启动，给服务端留出内存和 CPU；检查是否同时开了直播、录屏或浏览器。",
                "验证：TPS 恢复、朋友不再 Timed out。",
            ),
        ]
        items2 = [
            _item(
                "减少模组，预生成地图",
                "需要配置",
                "先只用必要模组；跑图生成区块时最容易卡，可以提前用工具生成。",
                "验证：跑图时掉落 / 掉线减少。",
            ),
            _item(
                "检查内存 / 磁盘 / CPU",
                "需要配置",
                "给 Java 服务端分配足够内存但不要过大；确保硬盘和 CPU 没有被占满。",
                "验证：服务端日志无卡顿，进程占用平稳。",
            ),
        ]
        do_not = ["换节点", "关闭防火墙", "重装 Java", "升级宽带"]
        share_text = (
            "这次网络测下来没发现明显丢包，更像我这边的服务端卡顿。"
            "我先降低视距 / 调一下服务端，再一起测。"
        )
    elif cause == "host_upload":
        items1 = [
            _item(
                "关掉下载 / 直播 / 网盘 / 系统更新",
                "零成本",
                "主机上行被占满时，所有客人都会一起掉。先关掉这些再看上传速率。",
                "验证：任务管理器上传不再顶到宽带上限。",
            ),
            _item(
                "路由器 QoS / 降低视距",
                "配置",
                "给主机留出上行余量；降低视距、减少同时在线人数。",
                "验证：上传占用下降，延迟稳定。",
            ),
        ]
        items2 = [
            _item(
                "升级上传带宽",
                "需要成本",
                "如果上行确实不够，可以考虑升级宽带或换有线宽带。",
                "验证：多人同时在线时不再丢包。",
            ),
            _item(
                "换时段 / 减少人数",
                "零成本",
                "先避开家里高峰用网时段，或减少同时联机人数。",
                "验证：错峰后现象消失。",
            ),
        ]
        do_not = ["修改 server.properties", "关闭防火墙", "重装 Java", "换节点"]
        share_text = "这次更像我这边的上传带宽被占满；我先关掉后台占用再测一轮。"
    elif cause == "both_local":
        items1 = [
            _item(
                "双方各自换热点 / 网线复测",
                "零成本",
                "两边都先排除本地 Wi-Fi 和后台下载，再同时测一次。",
                "验证：各自网关丢包消失。",
            ),
            _item(
                "双方重启光猫 / 路由器",
                "零成本",
                "两边各自重启一次，排除家庭网络问题。",
                "验证：双端网关稳定。",
            ),
        ]
        items2 = [
            _item(
                "分别检查各自宽带",
                "需要成本",
                "如果两边网关都持续丢包，分别联系宽带或换网络。",
                "验证：只有各自本地丢包消失后才继续测节点。",
            ),
            _item(
                "再换时段复测",
                "零成本",
                "排除高峰拥塞和临时波动。",
                "验证：错峰后丢包减少。",
            ),
        ]
        do_not = ["修改 server.properties", "关闭防火墙", "重装 Java"]
        share_text = "这次测到我们两边本地网关都丢包，先各自换热点 / 重启路由再测一轮。"
    elif cause == "no_evidence":
        items1 = [
            _item(
                "延长测试，双方同时测",
                "零成本",
                "掉线可能是瞬时的；把测试时长拉长，并确保两边同时开始。",
                "验证：抓到与掉线同一时刻的丢包。",
            ),
            _item(
                "掉线时立刻点标记",
                "零成本",
                "下次掉线时马上点「标记掉线时刻」，这样能围绕事件对齐时间窗。",
                "验证：标注时间落在丢包簇内。",
            ),
        ]
        items2 = [
            _item(
                "换时段复测",
                "零成本",
                "网络抖动有时段性；换一个时段再测。",
                "验证：不同时段结果差异明显。",
            ),
            _item(
                "只有游戏掉线时检查服务端",
                "配置",
                "如果 ping 一直正常，检查服务端日志、版本 / 模组一致性和白名单。",
                "验证：服务端日志出现或不再出现 Timed out / 卡顿。",
            ),
        ]
        do_not = ["修改 server.properties", "关闭防火墙", "重装 Java", "换节点"]
        share_text = "这次测量没抓到明显丢包，我们再同时测一轮；掉线时点一下「标记掉线时刻」。"
    elif cause == "waiting":
        items1 = [
            _item(
                "先导入对方报告",
                "零成本",
                "没有对方的数据，只能看到你这一侧，无法判断是哪一段。",
                "验证：两份报告时间轴合并后出现判定。",
            ),
            _item(
                "确认两边用同一个测试码",
                "零成本",
                "测试码里包含节点地址、端口、时长和会话 ID，必须完全一致。",
                "验证：两份报告的会话 ID 相同。",
            ),
        ]
        items2 = [
            _item(
                "两边同时开始测量",
                "零成本",
                "同一时间开始，才能对齐掉线窗口。",
                "验证：测量窗口有重叠。",
            ),
            _item(
                "仍然没有数据 → 重新生成测试码",
                "零成本",
                "用新测试码再测一轮，避免旧报告混用。",
                "验证：新报告能成功合并。",
            ),
        ]
        do_not = ["修改 server.properties", "关闭防火墙", "重装 Java"]
        share_text = "我这边报告已生成，麻烦把报告发我，或者我们用同一个测试码再测一轮。"
    else:  # insufficient
        items1 = [
            _item(
                "导入对方的报告",
                "零成本",
                "当前只有一侧数据，无法判断是哪一方的网络。",
                "验证：两份报告合并后能生成判定。",
            ),
            _item(
                "确认两边时间重叠、同时开始",
                "零成本",
                "测试窗口没有重叠时，无法做同轴比较。",
                "验证：重叠窗口大于 10 秒。",
            ),
        ]
        items2 = [
            _item(
                "重新生成测试码再测一轮",
                "零成本",
                "旧报告可能来自不同会话或目标不一致；用新码重测。",
                "验证：会话 ID、目标一致。",
            ),
            _item(
                "延长测量时间",
                "零成本",
                "掉线窗口太短会导致样本不足。",
                "验证：掉线时窗口内有足够样本。",
            ),
        ]
        do_not = ["修改 server.properties", "关闭防火墙", "重装 Java"]
        share_text = "数据还不够，我们把测试码重新发一下、同时开始再测一轮。"

    return {
        "cause": cause,
        "label": CAUSE_LABELS.get(cause, cause),
        "sections": [
            {"title": "先做 · 零成本", "items": items1},
            {"title": "再做 · 需要配置 / 成本", "items": items2},
        ],
        "do_not": do_not,
        "do_not_note": "这些与本次判定无关；优先按上面的低成本步骤复测。",
        "share_text": share_text,
        "basis": [reason["text"] for reason in diagnosis.get("reasons", [])][:3],
    }
