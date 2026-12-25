"""ICMP ping and TCP probe helpers (standard library only)."""
from __future__ import annotations

import ctypes
import os
import re
import socket
import struct
import subprocess
import time

from .system_info import resolve_ipv4

IS_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0

if IS_WINDOWS:
    try:
        _iphlpapi = ctypes.WinDLL("iphlpapi")
        _iphlpapi.IcmpCreateFile.restype = ctypes.c_void_p
        _iphlpapi.IcmpCreateFile.argtypes = []
        _iphlpapi.IcmpSendEcho.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_char_p,
            ctypes.c_ushort,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
        ]
        _iphlpapi.IcmpSendEcho.restype = ctypes.c_ulong
        _iphlpapi.IcmpCloseHandle.argtypes = [ctypes.c_void_p]
        _iphlpapi.IcmpCloseHandle.restype = ctypes.c_long
        _IPHLPAPI_OK = True
    except Exception:
        _iphlpapi = None
        _IPHLPAPI_OK = False
else:
    _iphlpapi = None
    _IPHLPAPI_OK = False

_INVALID_HANDLE = ctypes.c_void_p(-1).value if IS_WINDOWS else None


class Pinger:
    """Synchronous ICMP echo.  One instance must be used by one thread only."""

    def __init__(self, host: str, timeout_ms: int = 1000):
        self.host = str(host).strip()
        self.timeout_ms = int(max(200, timeout_ms))
        self.ip = None
        self._handle = None
        self._buffer = None
        self._dest = None
        if not self.host:
            return
        if IS_WINDOWS and _IPHLPAPI_OK:
            ip = resolve_ipv4(self.host)
            if ip:
                handle = _iphlpapi.IcmpCreateFile()
                if handle and handle != _INVALID_HANDLE:
                    self._handle = handle
                    self._buffer = ctypes.create_string_buffer(2048)
                    self.ip = ip
                    self._dest = struct.unpack("<I", socket.inet_aton(ip))[0]
        else:
            self.ip = self.host

    @property
    def available(self):
        return bool(self.host) and (self._handle is not None or not IS_WINDOWS)

    def ping(self):
        """Return RTT in milliseconds, or None on timeout/error."""
        if not self.host:
            return None
        if self._handle is not None and self._buffer is not None and self._dest is not None:
            try:
                sent = _iphlpapi.IcmpSendEcho(
                    self._handle,
                    self._dest,
                    b"netdiag",
                    7,
                    None,
                    ctypes.byref(self._buffer),
                    len(self._buffer),
                    self.timeout_ms,
                )
                if not sent:
                    return None
                _addr, status, rtt = struct.unpack_from("<III", self._buffer.raw, 0)
                if status == 0:
                    return float(rtt)
                return None
            except Exception:
                return None
        return self._fallback_ping()

    def _fallback_ping(self):
        host = self.host
        if IS_WINDOWS:
            cmd = ["ping", "-n", "1", "-w", str(self.timeout_ms), host]
        else:
            cmd = ["ping", "-c", "1", "-W", "1", host]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.timeout_ms / 1000.0 + 2,
                encoding="utf-8",
                errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception:
            return None
        text = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if "timeout" in text.lower() or "timed out" in text.lower() or "请求超时" in text:
            return None
        match = re.search(r"(?:time|时间)\s*[=<]\s*(\d+)\s*ms", text, re.I)
        if match:
            return float(match.group(1))
        if re.search(r"(?:time|时间)\s*<\s*1\s*ms", text, re.I):
            return 0.5
        return None

    def close(self):
        if self._handle is not None and _iphlpapi is not None:
            try:
                _iphlpapi.IcmpCloseHandle(self._handle)
            except Exception:
                pass
        self._handle = None
        self._buffer = None


def tcp_probe(host: str, port: int, timeout: float = 2.0):
    """Return (ok, rtt_ms)."""
    if not host or not port:
        return False, None
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True, (time.perf_counter() - t0) * 1000.0
    except OSError:
        return False, None
