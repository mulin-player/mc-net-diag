"""Local system / network discovery helpers (standard library only)."""
from __future__ import annotations

import configparser
import json
import os
import re
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

IS_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0
IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def _run(cmd, timeout=8, encoding="utf-8"):
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding=encoding,
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception:
        return None


def _powershell(script: str, timeout=8):
    if not IS_WINDOWS:
        return None
    wrapped = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        "$OutputEncoding=[System.Text.Encoding]::UTF8; " + script
    )
    proc = _run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", wrapped],
        timeout=timeout,
    )
    if not proc or proc.returncode != 0:
        return None
    return (proc.stdout or "").strip()


def local_ip_fallback():
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(1)
        sock.connect(("223.5.5.5", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return None if ip.startswith("127.") else ip
    except OSError:
        return None


def gateway_fallback():
    proc = _run(["route", "print", "-4"], timeout=6)
    if not proc:
        return None
    for line in (proc.stdout or "").splitlines():
        cols = line.split()
        if len(cols) >= 4 and cols[0] == "0.0.0.0" and cols[1] == "0.0.0.0":
            return cols[2]
    return None


def detect_network():
    """Return local IP, default gateway, DNS and adapter info."""
    result = {
        "local_ip": None,
        "gateway": None,
        "dns": [],
        "adapter": None,
        "adapter_desc": None,
    }
    script = r"""
$ErrorActionPreference = 'SilentlyContinue'
$r = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -AddressFamily IPv4 |
     Sort-Object RouteMetric, InterfaceMetric | Select-Object -First 1
if ($null -ne $r) {
  $ip = Get-NetIPAddress -InterfaceIndex $r.ifIndex -AddressFamily IPv4 |
        Where-Object { $_.IPAddress -notlike '169.254.*' } | Select-Object -First 1
  $dns = @(Get-DnsClientServerAddress -InterfaceIndex $r.ifIndex -AddressFamily IPv4 |
           Select-Object -ExpandProperty ServerAddresses)
  $ad = Get-NetAdapter -InterfaceIndex $r.ifIndex
  [pscustomobject]@{
    local_ip  = $ip.IPAddress
    gateway   = $r.NextHop
    dns       = $dns
    adapter   = $ad.Name
    adapter_desc = $ad.InterfaceDescription
  } | ConvertTo-Json -Compress -Depth 4
}
"""
    raw = _powershell(script, timeout=8)
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                for key in result:
                    value = data.get(key)
                    if value:
                        result[key] = value
        except Exception:
            pass
    if not result["local_ip"]:
        result["local_ip"] = local_ip_fallback()
    if not result["gateway"]:
        result["gateway"] = gateway_fallback()
    if not isinstance(result["dns"], list):
        result["dns"] = [result["dns"]] if result["dns"] else []
    return result


def get_public_ip(timeout=3.0):
    """Best-effort public IPv4 lookup. Never raises."""
    endpoints = [
        "https://api.ip.sb/ip",
        "https://ip.3322.net",
        "https://ifconfig.me/ip",
        "https://api.ipify.org",
        "http://members.3322.org/dyndns/getip",
    ]
    headers = {"User-Agent": "mc-net-diag/0.1"}
    for url in endpoints:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read(4096).decode("utf-8", errors="replace")
            match = IPV4_RE.search(text)
            if match:
                ip = match.group(0)
                parts = [int(p) for p in ip.split(".")]
                if all(0 <= p <= 255 for p in parts):
                    return ip
        except Exception:
            continue
    return None


def _read_ntp_packet(sock):
    data, _addr = sock.recvfrom(1024)
    if len(data) < 48:
        return None
    secs = int.from_bytes(data[40:44], "big") - 2208988800
    frac = int.from_bytes(data[44:48], "big") / (2**32)
    return secs + frac


def ntp_clock(timeout=1.2):
    """Estimate true_time - local_time in milliseconds via SNTP.

    Returns {offset_ms, synced, source}.  Falls back to local clock.
    """
    servers = ["ntp.aliyun.com", "ntp.tencent.com", "cn.pool.ntp.org", "time.windows.com"]
    for host in servers:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(timeout)
        try:
            sock.sendto(b"\x1b" + 47 * b"\x00", (host, 123))
            t0 = time.time()
            server_time = _read_ntp_packet(sock)
            t1 = time.time()
            if server_time:
                local_mid = (t0 + t1) / 2.0
                return {
                    "offset_ms": (server_time - local_mid) * 1000.0,
                    "synced": True,
                    "source": host,
                }
        except Exception:
            pass
        finally:
            sock.close()
    return {"offset_ms": 0.0, "synced": False, "source": None}


def resolve_ipv4(host):
    try:
        return socket.gethostbyname(str(host).strip())
    except Exception:
        return None


# ---------------------------------------------------------------- frpc config

def _base_dirs():
    home = Path.home()
    bases = [
        Path.cwd(),
        Path.cwd().parent,
        home,
        home / "Desktop",
        home / "Downloads",
        home / "Documents",
        home / "frp",
        Path("C:/frp"),
        Path("D:/frp"),
    ]
    out = []
    seen = set()
    for base in bases:
        try:
            key = str(base.resolve()).lower()
        except Exception:
            key = str(base).lower()
        if key not in seen and base.exists():
            seen.add(key)
            out.append(base)
    return out


def _iter_frpc_candidates():
    names = ("frpc.toml", "frpc.ini")
    seen = set()
    for base in _base_dirs():
        candidates = [base / name for name in names]
        try:
            for child in list(base.iterdir())[:80]:
                if child.is_dir():
                    candidates.extend(child / name for name in names)
        except Exception:
            pass
        for path in candidates:
            try:
                key = str(path.resolve()).lower()
            except Exception:
                key = str(path).lower()
            if key in seen:
                continue
            seen.add(key)
            if path.is_file():
                yield path


def parse_frpc_file(path: Path):
    """Extract node host and a likely Minecraft TCP proxy from frpc config."""
    host = None
    control_port = None
    proxies = []
    if path.suffix.lower() == ".toml":
        import tomllib

        data = tomllib.loads(path.read_text(encoding="utf-8", errors="replace"))
        host = data.get("serverAddr")
        control_port = data.get("serverPort")
        raw_proxies = data.get("proxies") or []
        if isinstance(raw_proxies, dict):
            raw_proxies = list(raw_proxies.values())
        for raw in raw_proxies:
            if not isinstance(raw, dict):
                continue
            if str(raw.get("type", "")).lower() != "tcp":
                continue
            proxies.append(
                {
                    "name": raw.get("name") or raw.get("proxyName") or "tcp",
                    "local_port": raw.get("localPort"),
                    "remote_port": raw.get("remotePort"),
                    "local_ip": raw.get("localIP") or "127.0.0.1",
                }
            )
    elif path.suffix.lower() == ".ini":
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(path, encoding="utf-8")
        common = parser["common"] if parser.has_section("common") else {}
        host = common.get("server_addr")
        control_port = common.get("server_port")
        for section in parser.sections():
            if section.lower() == "common":
                continue
            if parser.get(section, "type", fallback="tcp").lower() != "tcp":
                continue
            proxies.append(
                {
                    "name": section,
                    "local_port": parser.get(section, "local_port", fallback=None),
                    "remote_port": parser.get(section, "remote_port", fallback=None),
                    "local_ip": parser.get(section, "local_ip", fallback="127.0.0.1"),
                }
            )
    if not host or not proxies:
        return None

    def to_int(value):
        try:
            return int(value)
        except Exception:
            return None

    scored = []
    for proxy in proxies:
        local_port = to_int(proxy["local_port"])
        remote_port = to_int(proxy["remote_port"])
        if not remote_port:
            continue
        proxy["local_port"] = local_port
        proxy["remote_port"] = remote_port
        score = 0
        name = str(proxy["name"]).lower()
        if local_port == 25565:
            score += 100
        if "mc" in name or "minecraft" in name:
            score += 60
        if remote_port in (25565, 19132):
            score += 20
        if local_port:
            score += 5
        scored.append((score, proxy))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    best = scored[0][1]
    return {
        "path": str(path),
        "node_host": str(host),
        "control_port": to_int(control_port),
        "remote_port": best["remote_port"],
        "local_port": best["local_port"] or 25565,
        "proxy_name": best["name"],
        "protocol": "tcp",
        "source": "frpc",
    }


def find_frpc_config():
    best = None
    best_score = -1
    for path in _iter_frpc_candidates():
        try:
            parsed = parse_frpc_file(path)
        except Exception:
            parsed = None
        if not parsed:
            continue
        score = 0
        if parsed["local_port"] == 25565:
            score += 100
        if "mc" in str(parsed.get("proxy_name", "")).lower():
            score += 50
        # Prefer configs near the working directory.
        try:
            score += 10 if "整合包" in str(path) else 0
        except Exception:
            pass
        if score > best_score:
            best_score = score
            best = parsed
    return best


# ------------------------------------------------------- Sakura FRP launcher
# The Sakura launcher starts a bundled frpc with --stdin_config, so there is no
# frpc.toml to read.  Its service log is the useful source of truth.  Lines look
# like:
#   隧道本地端口为 25565
#   正在连接节点 [yd.frp-gap.com, tcp]
#   使用 >>frp-gap.com:18516<< 连接你的隧道
#   - 移动: yd.frp-gap.com:18516

def _sakura_log_candidates():
    program_data = Path(os.environ.get("ProgramData") or r"C:\ProgramData")
    directories = [
        program_data / "SakuraFrpService" / "Logs",
        program_data / "SakuraFrp" / "Logs",
        program_data / "SakuraFrpLauncher" / "Logs",
    ]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        directories.append(Path(local) / "SakuraLauncher" / "logs")
    seen = set()
    for directory in directories:
        try:
            if not directory.is_dir():
                continue
            files = sorted(directory.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
        except Exception:
            continue
        for path in files[:4]:
            try:
                key = str(path.resolve()).lower()
            except Exception:
                key = str(path).lower()
            if key in seen:
                continue
            seen.add(key)
            yield path


def parse_sakura_log(path: Path):
    try:
        with path.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 512 * 1024))
            text = fh.read().decode("utf-8", errors="replace")
    except Exception:
        return None

    entries = list(re.finditer(r"使用\s*>>\s*([^<>\s]+):(\d+)\s*<<", text))
    if not entries:
        return None
    entry = entries[-1]
    host = entry.group(1).strip()
    try:
        remote_port = int(entry.group(2))
    except Exception:
        return None
    if not host or not (1 <= remote_port <= 65535):
        return None

    before = text[: entry.start()]
    after = text[entry.end():]

    # If the tunnel was stopped after the last "use this address" line, do not
    # pretend it is running.  A later restart always writes a new address line.
    if re.search(r"frpc\s*已退出|隧道(?:已)?停止|隧道\s*已停止", after[:4096]):
        return None

    local_matches = list(re.finditer(r"隧道本地端口为\s*(\d+)", before))
    local_port = int(local_matches[-1].group(1)) if local_matches else 25565
    node_matches = list(re.finditer(r"正在连接节点\s*\[([^,\]]+),\s*tcp\]", before))
    frpc_node = node_matches[-1].group(1).strip() if node_matches else None
    tunnel_matches = list(re.finditer(r"Tunnel/([^\s]+)", before))
    proxy_name = tunnel_matches[-1].group(1).strip() if tunnel_matches else "sakura"

    specific = {}
    for match in re.finditer(r"-\s*(电信|移动|联通):\s*([^\s:]+):(\d+)", after[:4000]):
        specific[match.group(1)] = {"host": match.group(2), "port": int(match.group(3))}

    try:
        mtime = path.stat().st_mtime
    except Exception:
        mtime = 0.0
    return {
        "path": str(path),
        "node_host": host,
        "remote_port": remote_port,
        "local_port": local_port,
        "proxy_name": proxy_name,
        "protocol": "tcp",
        "source": "sakura-log",
        "provider": "Sakura FRP",
        "frpc_node_host": frpc_node,
        "entry_hosts": specific,
        "log_mtime": mtime,
    }


def find_sakura_tunnel():
    for path in _sakura_log_candidates():
        try:
            parsed = parse_sakura_log(path)
        except Exception:
            parsed = None
        if parsed:
            return parsed
    return None


# ------------------------------------------------------- Minecraft properties

def parse_server_properties(path: Path):
    values = {}
    try:
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    except Exception:
        return None

    def to_int(value, default):
        try:
            return int(value)
        except Exception:
            return default

    port = to_int(values.get("server-port"), 25565)
    return {
        "path": str(path),
        "port": port,
        "online_mode": values.get("online-mode", "true").lower() == "true",
        "white_list": values.get("white-list", "false").lower() == "true",
        "enable_rcon": values.get("enable-rcon", "false").lower() == "true",
        "rcon_port": to_int(values.get("rcon.port"), 25575),
        "log_path": str(path.parent / "logs" / "latest.log"),
        "source": "server.properties",
    }


def find_server_properties():
    candidates = []
    for base in _base_dirs():
        candidates.append(base / "server.properties")
        candidates.append(base / "server" / "server.properties")
        candidates.append(base / "mcserver" / "server.properties")
        try:
            for child in list(base.iterdir())[:60]:
                if child.is_dir():
                    candidates.append(child / "server.properties")
        except Exception:
            pass
    seen = set()
    found = []
    for path in candidates:
        try:
            key = str(path.resolve()).lower()
        except Exception:
            key = str(path).lower()
        if key in seen:
            continue
        seen.add(key)
        if path.is_file():
            parsed = parse_server_properties(path)
            if parsed:
                found.append(parsed)
    if found:
        # Prefer a 25565 server near the app, otherwise newest file.
        def score(item):
            p = Path(item["path"])
            s = 0
            if item["port"] == 25565:
                s += 5
            try:
                s += 10 if Path.cwd() in p.parents else 0
                s += 8 if Path.cwd().parent in p.parents else 0
            except Exception:
                pass
            return (s, p.stat().st_mtime if p.exists() else 0)

        found.sort(key=score, reverse=True)
        return found[0]
    return None


def client_latest_log():
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    path = Path(appdata) / ".minecraft" / "logs" / "latest.log"
    return path if path.is_file() else None


def detect_lan_port_from_log(path: Path):
    if not path or not path.is_file():
        return None
    patterns = [
        re.compile(r"Started serving on port (\d{2,5})", re.I),
        re.compile(r"Local game hosted on port (\d{2,5})", re.I),
        re.compile(r"本地游戏已在端口\s*(\d{2,5})\s*上开启"),
        re.compile(r"LAN world hosted on port (\d{2,5})", re.I),
    ]
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
    except Exception:
        return None
    for line in reversed(lines):
        for pattern in patterns:
            match = pattern.search(line)
            if match:
                return int(match.group(1))
    return None


def find_client_log():
    return client_latest_log()


def find_log_path(manual_path: str | None = None, mc_info=None):
    if manual_path and Path(manual_path).is_file():
        return str(Path(manual_path))
    if mc_info and mc_info.get("log_path") and Path(mc_info["log_path"]).is_file():
        return mc_info["log_path"]
    client_log = client_latest_log()
    if client_log:
        return str(client_log)
    return None


def detect_mc():
    """Return server properties info and a preferred log path."""
    mc = find_server_properties()
    if mc:
        return mc
    log_path = client_latest_log()
    lan_port = detect_lan_port_from_log(log_path) if log_path else None
    if log_path or lan_port:
        return {
            "path": None,
            "port": lan_port or 25565,
            "online_mode": None,
            "white_list": None,
            "enable_rcon": False,
            "rcon_port": 25575,
            "log_path": str(log_path) if log_path else None,
            "source": "client-log" if lan_port else "client-log-only",
        }
    return None


def netstat_sent_bytes():
    """Best-effort interface bytes-sent counter on Windows."""
    proc = _run(["netstat", "-e"], timeout=4)
    if not proc:
        return None
    lines = (proc.stdout or "").splitlines()
    for line in lines:
        match = re.match(r"^\s*(?:Bytes|字节)\s+(\d+)\s+(\d+)\s*$", line, re.I)
        if match:
            return int(match.group(2))
    # Locale fallback: the first line with exactly two large integers.
    for line in lines:
        match = re.match(r"^\s*\D+?\s+(\d+)\s+(\d+)\s*$", line)
        if match:
            return int(match.group(2))
    return None


def quick_network_summary():
    net = detect_network()
    return {
        "local_ip": net.get("local_ip"),
        "gateway": net.get("gateway"),
        "dns": net.get("dns") or [],
        "adapter": net.get("adapter"),
    }
