"""One measurement session: ping threads, TCP probes, upload + log monitoring."""
from __future__ import annotations

import threading
import time
from collections import deque

from .logwatch import LogWatcher
from .measure import Pinger, tcp_probe
from .system_info import netstat_sent_bytes

SAMPLE_INTERVAL_MS = 1000
TCP_INTERVAL_SEC = 2.0
UPLOAD_INTERVAL_SEC = 2.0


def now_ms():
    return int(time.time() * 1000)


class MeasurementSession:
    def __init__(self, sid, role, config, targets, clock, log_path=None, log_source=None, on_finish=None):
        self.sid = str(sid)
        self.role = role
        self.config = dict(config)
        self.targets = [dict(target) for target in targets]
        self.clock = dict(clock or {})
        self.log_path = log_path
        self.log_source = log_source
        self.log_available = bool(log_path)
        self.on_finish = on_finish

        self.created_at_ms = now_ms()
        self.started_at_ms = None
        self.ended_at_ms = None
        self.status = "configured"

        self.samples = {target["key"]: [] for target in self.targets}
        self.tcp = {"local": [], "public": []}
        self.upload = []
        self.events = []
        self.log_lines = deque(maxlen=120)

        self.stop_event = threading.Event()
        self.lock = threading.RLock()
        self._stop_lock = threading.Lock()
        self._finalized = False
        self._timer = None
        self.threads = []
        self.report = None

        self._watcher = None
        self._tcp_targets = []
        if self.role == "host" and self.config.get("local_port"):
            self._tcp_targets.append(
                {
                    "key": "local",
                    "label": "本机端口",
                    "host": "127.0.0.1",
                    "port": int(self.config["local_port"]),
                }
            )
        if self.config.get("node_host") and self.config.get("remote_port"):
            self._tcp_targets.append(
                {
                    "key": "public",
                    "label": "穿透入口",
                    "host": str(self.config["node_host"]),
                    "port": int(self.config["remote_port"]),
                }
            )

    # ------------------------------------------------------------------ start
    def start(self):
        with self.lock:
            if self.status != "configured":
                raise RuntimeError("会话已经启动")
            if not self.targets:
                raise RuntimeError("没有可测量的目标")
            self.started_at_ms = now_ms()
            self.status = "running"
            self.stop_event.clear()

            if self.log_path:
                self._watcher = LogWatcher(self.log_path)
                self.log_available = bool(self._watcher.path and self._watcher.path.is_file())
                if self._watcher.initial_lines:
                    self.log_lines.extend(self._watcher.initial_lines)

            for target in self.targets:
                thread = threading.Thread(
                    target=self._ping_loop,
                    args=(target,),
                    daemon=True,
                    name=f"ping-{target['key']}",
                )
                self.threads.append(thread)
            if self._tcp_targets:
                self.threads.append(
                    threading.Thread(target=self._tcp_loop, daemon=True, name="tcp-probe")
                )
            self.threads.append(
                threading.Thread(target=self._monitor_loop, daemon=True, name="monitor")
            )
            for thread in self.threads:
                thread.start()

            duration = float(self.config.get("duration_sec") or 300)
            self._timer = threading.Timer(duration, self.stop)
            self._timer.daemon = True
            self._timer.start()

    # ------------------------------------------------------------- ping loop
    def _ping_loop(self, target):
        pinger = Pinger(target.get("host", ""), timeout_ms=900)
        try:
            while not self.stop_event.is_set():
                sent_at = now_ms()
                rtt = pinger.ping()
                with self.lock:
                    self.samples.setdefault(target["key"], []).append(
                        {
                            "t": sent_at,
                            "ok": rtt is not None,
                            "rtt": round(rtt, 1) if rtt is not None else None,
                        }
                    )
                next_at = sent_at + SAMPLE_INTERVAL_MS
                remaining = (next_at - now_ms()) / 1000.0
                if remaining > 0:
                    self.stop_event.wait(min(remaining, 1.0))
        finally:
            try:
                pinger.close()
            except Exception:
                pass

    # --------------------------------------------------------------- tcp loop
    def _tcp_loop(self):
        while not self.stop_event.is_set():
            started = now_ms()
            for target in self._tcp_targets:
                ok, rtt = tcp_probe(target["host"], target["port"], timeout=2.0)
                with self.lock:
                    self.tcp.setdefault(target["key"], []).append(
                        {
                            "t": started,
                            "ok": bool(ok),
                            "rtt": round(rtt, 1) if rtt is not None else None,
                        }
                    )
            self.stop_event.wait(TCP_INTERVAL_SEC)

    # ----------------------------------------------------------- monitor loop
    def _monitor_loop(self):
        last_sent = netstat_sent_bytes()
        last_time = time.time()
        next_upload = last_time
        while not self.stop_event.is_set():
            now_wall = time.time()
            if self._watcher is not None:
                try:
                    new_lines = self._watcher.poll()
                except Exception:
                    new_lines = []
                if self._watcher.path and self._watcher.path.is_file():
                    self.log_available = True
                for line in new_lines:
                    self._handle_log_line(line)
            if now_wall >= next_upload:
                sent = netstat_sent_bytes()
                if sent is not None and last_sent is not None and now_wall > last_time:
                    mbps = max(0.0, (sent - last_sent) * 8.0 / (now_wall - last_time) / 1_000_000.0)
                    with self.lock:
                        self.upload.append(
                            {"t": now_ms(), "mbps": round(mbps, 2)}
                        )
                    last_sent = sent
                    last_time = now_wall
                elif sent is not None:
                    last_sent = sent
                    last_time = now_wall
                next_upload = now_wall + UPLOAD_INTERVAL_SEC
            self.stop_event.wait(0.4)

    def _handle_log_line(self, line):
        line = str(line)
        with self.lock:
            self.log_lines.append(line)
        lower = line.lower()
        now = now_ms()
        if "can't keep up" in lower or "cant keep up" in lower:
            with self.lock:
                self.events.append(
                    {
                        "t": now,
                        "type": "server_lag",
                        "label": "服务端卡顿",
                        "detail": line[:240],
                    }
                )
        elif "timed out" in lower or "lost connection" in lower or "connection reset" in lower:
            label = "服务端日志：Timed out"
            if "connection reset" in lower:
                label = "服务端日志：Connection reset"
            elif "lost connection" in lower:
                label = "服务端日志：lost connection"
            with self.lock:
                self.events.append(
                    {
                        "t": now,
                        "type": "log_dropout",
                        "label": label,
                        "detail": line[:240],
                    }
                )

    # --------------------------------------------------------------- events
    def mark_event(self, label="朋友掉线"):
        if self.status not in ("running", "stopping"):
            raise RuntimeError("当前没有正在进行的测量")
        with self.lock:
            self.events.append(
                {
                    "t": now_ms(),
                    "type": "manual_dropout",
                    "label": str(label or "朋友掉线"),
                    "detail": "手动标记",
                }
            )
        return True

    # ------------------------------------------------------------------ stop
    def stop(self):
        with self._stop_lock:
            if self._finalized:
                return self.report
            self._finalized = True
            if self._timer is not None:
                try:
                    self._timer.cancel()
                except Exception:
                    pass
            self.stop_event.set()
            if self.started_at_ms and not self.ended_at_ms:
                self.ended_at_ms = now_ms()
            if self.status == "running":
                self.status = "stopping"
            current = threading.current_thread()
            for thread in list(self.threads):
                if thread is current:
                    continue
                try:
                    thread.join(timeout=2.5)
                except Exception:
                    pass
            with self.lock:
                report = self._build_report_locked()
            self.report = report
            with self.lock:
                self.status = "finished"
            if self.on_finish:
                try:
                    self.on_finish(report)
                except Exception:
                    pass
            return report

    # --------------------------------------------------------------- snapshot
    def elapsed_ms(self):
        if not self.started_at_ms:
            return 0
        end = self.ended_at_ms or now_ms()
        return max(0, end - self.started_at_ms)

    def public_config(self):
        keys = (
            "node_host",
            "remote_port",
            "local_port",
            "public_ref",
            "duration_sec",
            "upload_limit_mbps",
            "sample_interval_ms",
        )
        return {key: self.config.get(key) for key in keys if key in self.config}

    def live_snapshot(self):
        with self.lock:
            stats = {}
            for target in self.targets:
                key = target["key"]
                rows = self.samples.get(key, [])
                total = len(rows)
                lost = sum(1 for row in rows if not row.get("ok"))
                rtts = [row["rtt"] for row in rows if row.get("ok") and row.get("rtt") is not None]
                stats[key] = {
                    "total": total,
                    "lost": lost,
                    "loss_pct": round(lost / total * 100.0, 1) if total else 0.0,
                    "latest_rtt": rows[-1].get("rtt") if rows else None,
                    "latest_ok": rows[-1].get("ok") if rows else None,
                    "avg_rtt": round(sum(rtts) / len(rtts), 1) if rtts else None,
                    "max_rtt": max(rtts) if rtts else None,
                }
            upload = list(self.upload)
            current_upload = upload[-1]["mbps"] if upload else None
            peak_upload = max((item["mbps"] for item in upload), default=None)
            limit = self.config.get("upload_limit_mbps") or 0
            upload_pct = (
                current_upload / float(limit) * 100.0
                if current_upload is not None and limit
                else None
            )
            lag_count = sum(1 for event in self.events if event.get("type") == "server_lag")
            return {
                "id": self.sid,
                "role": self.role,
                "status": self.status,
                "started_at_ms": self.started_at_ms,
                "ended_at_ms": self.ended_at_ms,
                "elapsed_ms": self.elapsed_ms(),
                "duration_sec": self.config.get("duration_sec") or 300,
                "samples": {key: list(value) for key, value in self.samples.items()},
                "stats": stats,
                "tcp": {key: list(value) for key, value in self.tcp.items()},
                "upload": upload,
                "upload_current_mbps": current_upload,
                "upload_peak_mbps": peak_upload,
                "upload_limit_mbps": limit,
                "upload_pct": round(upload_pct, 1) if upload_pct is not None else None,
                "events": list(self.events),
                "log_lines": list(self.log_lines),
                "server": {
                    "log_available": self.log_available,
                    "log_source": self.log_source,
                    "lag_events": lag_count,
                },
                "targets": [dict(target) for target in self.targets],
                "config": self.public_config(),
                "report_ready": self.status == "finished",
                "clock_synced": bool(self.clock.get("synced")),
            }

    def live_payload(self):
        return {"session": self.live_snapshot()}

    # ---------------------------------------------------------------- report
    def _build_report_locked(self):
        started = self.started_at_ms or now_ms()
        ended = self.ended_at_ms or now_ms()
        lag_count = sum(1 for event in self.events if event.get("type") == "server_lag")
        return {
            "version": 1,
            "session_id": self.sid,
            "role": self.role,
            "created_at_ms": now_ms(),
            "started_at_ms": started,
            "ended_at_ms": ended,
            "clock_offset_ms": round(float(self.clock.get("offset_ms") or 0.0), 3),
            "clock_synced": bool(self.clock.get("synced")),
            "time_source": self.clock.get("source"),
            "targets": [dict(target) for target in self.targets],
            "config": self.public_config(),
            "samples": {key: list(value) for key, value in self.samples.items()},
            "tcp": {key: list(value) for key, value in self.tcp.items()},
            "upload": list(self.upload),
            "events": list(self.events),
            "server": {
                "log_available": self.log_available,
                "log_source": self.log_source,
                "lag_events": lag_count,
            },
            "measurement": {
                "duration_sec": round((ended - started) / 1000.0, 1),
                "planned_duration_sec": self.config.get("duration_sec") or 300,
                "sample_interval_ms": SAMPLE_INTERVAL_MS,
                "tcp_interval_sec": TCP_INTERVAL_SEC,
                "upload_interval_sec": UPLOAD_INTERVAL_SEC,
            },
        }
