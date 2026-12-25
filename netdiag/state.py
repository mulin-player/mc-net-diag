"""Application state, session orchestration and report storage."""
from __future__ import annotations

import base64
import json
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import analysis, system_info
from .session import MeasurementSession

VERSION = "0.2.0"
DEFAULT_PUBLIC_REF = "223.5.5.5"


def now_ms():
    return int(time.time() * 1000)


def encode_code(sid, config):
    payload = {
        "v": 1,
        "s": str(sid),
        "h": str(config.get("node_host") or ""),
        "rp": int(config.get("remote_port") or 0),
        "lp": int(config.get("local_port") or 0),
        "pr": str(config.get("public_ref") or DEFAULT_PUBLIC_REF),
        "d": int(config.get("duration_sec") or 300),
        "i": int(config.get("sample_interval_ms") or 1000),
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return "MCNET1-" + encoded


def decode_code(code):
    text = str(code or "").strip()
    if not text:
        raise ValueError("测试码为空")
    if text.upper().startswith("MCNET1-"):
        text = text[7:]
    text = text.strip().replace("\n", "").replace("\r", "")
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError("测试码格式不正确") from exc
    if not isinstance(data, dict) or data.get("v") != 1:
        raise ValueError("测试码版本不支持")
    sid = str(data.get("s") or "").strip()
    host = str(data.get("h") or "").strip()
    if not sid:
        raise ValueError("测试码缺少会话 ID")
    if not host:
        raise ValueError("测试码缺少节点地址")
    for key, label in (("rp", "远程端口"), ("lp", "本地端口")):
        try:
            value = int(data.get(key))
        except Exception:
            raise ValueError(f"测试码里的{label}不正确")
        if not (1 <= value <= 65535):
            raise ValueError(f"测试码里的{label}超出范围")
    try:
        duration = int(data.get("d") or 300)
        interval = int(data.get("i") or 1000)
    except Exception:
        raise ValueError("测试码里的测量参数不正确")
    if not (5 <= duration <= 7200):
        raise ValueError("测试码里的测量时长超出范围")
    return {
        "sid": sid,
        "node_host": host,
        "remote_port": int(data["rp"]),
        "local_port": int(data["lp"]),
        "public_ref": str(data.get("pr") or DEFAULT_PUBLIC_REF),
        "duration_sec": duration,
        "sample_interval_ms": interval,
    }


def _new_sid():
    return secrets.token_hex(2).upper()


class AppState:
    def __init__(self, base_dir):
        self.base_dir = Path(base_dir)
        self.data_dir = self.base_dir / "data"
        self.reports_dir = self.data_dir / "reports"
        self.reports_dir.mkdir(parents=True, exist_ok=True)

        self.lock = threading.RLock()
        self.detection = {
            "status": "pending",
            "network": {},
            "public_ip": None,
            "frpc": None,
            "sakura": None,
            "mc": None,
            "clock": {"offset_ms": 0.0, "synced": False, "source": None},
            "updated_at_ms": None,
        }
        self.config = {
            "role": "host",
            "node_host": "",
            "remote_port": 25565,
            "local_port": 25565,
            "public_ref": DEFAULT_PUBLIC_REF,
            "duration_sec": 300,
            "sample_interval_ms": 1000,
            "upload_limit_mbps": 0,
            "server_log_path": "",
        }
        self.manual_fields = set()
        self.session = None
        self.code = None
        self.own_report = None
        self.imported = {}
        self.diagnosis = None
        self.suggestions = None
        self.last_error = None
        self._detecting = False
        self._detect_thread = None
        self._start_detection(force=False)

    # ------------------------------------------------------------- detection
    def _start_detection(self, force=False):
        with self.lock:
            if force and self.session and self.session.status in ("running", "stopping"):
                raise ValueError("测量进行中，不能重新识别")
            if self._detecting:
                return
            self._detecting = True
            self.detection["status"] = "detecting"
            self._detect_thread = threading.Thread(
                target=self._detect_worker, args=(force,), daemon=True, name="detect"
            )
            self._detect_thread.start()

    def detect(self, force=False):
        self._start_detection(force=force)
        return {"ok": True}

    def _detect_worker(self, force):
        results = {}
        try:
            with ThreadPoolExecutor(max_workers=6) as executor:
                futures = {
                    "network": executor.submit(system_info.detect_network),
                    "public_ip": executor.submit(system_info.get_public_ip),
                    "clock": executor.submit(system_info.ntp_clock),
                    "frpc": executor.submit(system_info.find_frpc_config),
                    "sakura": executor.submit(system_info.find_sakura_tunnel),
                    "mc": executor.submit(system_info.detect_mc),
                }
                for key, future in futures.items():
                    try:
                        results[key] = future.result(timeout=15)
                    except Exception:
                        results[key] = None
        except Exception:
            results = {}

        with self.lock:
            old = self.detection
            network = results.get("network") or old.get("network") or {}
            public_ip = results.get("public_ip") or old.get("public_ip")
            clock = results.get("clock") or old.get("clock") or {
                "offset_ms": 0.0,
                "synced": False,
                "source": None,
            }
            if old.get("clock", {}).get("synced") and not clock.get("synced"):
                clock = old.get("clock")
            frpc_config = results.get("frpc") or old.get("frpc")
            sakura = results.get("sakura") or old.get("sakura")
            frpc = frpc_config
            if sakura and not frpc_config:
                frpc = sakura
            elif sakura and frpc_config:
                prefer_sakura = frpc_config.get("source") == "sakura-log"
                if not prefer_sakura:
                    try:
                        age = time.time() - Path(sakura["path"]).stat().st_mtime
                        prefer_sakura = age < 900
                    except Exception:
                        prefer_sakura = False
                if prefer_sakura:
                    frpc = sakura
            mc = results.get("mc") or old.get("mc")
            new_detection = {
                "status": "ready",
                "network": network,
                "public_ip": public_ip,
                "frpc": frpc,
                "sakura": sakura,
                "mc": mc,
                "clock": clock,
                "updated_at_ms": now_ms(),
            }

            session_running = bool(self.session and self.session.status in ("running", "stopping"))
            if force and self.session and not session_running:
                self._clear_session_locked()
            if force and not session_running:
                self.manual_fields.clear()
            self.detection = new_detection

            if not session_running and (force or self.session is None):
                self._apply_detection_to_config_locked()
            self._detecting = False

    def _apply_detection_to_config_locked(self):
        det = self.detection
        frpc = det.get("frpc")
        mc = det.get("mc")
        manual = self.manual_fields
        if frpc and "node_host" not in manual:
            self.config["node_host"] = str(frpc.get("node_host") or "")
        if frpc and "remote_port" not in manual:
            try:
                self.config["remote_port"] = int(frpc.get("remote_port") or self.config["remote_port"])
            except Exception:
                pass
        if mc and mc.get("port") and "local_port" not in manual:
            try:
                self.config["local_port"] = int(mc["port"])
            except Exception:
                pass
        elif frpc and "local_port" not in manual:
            try:
                self.config["local_port"] = int(frpc.get("local_port") or self.config["local_port"])
            except Exception:
                pass
        if not self.config.get("public_ref"):
            self.config["public_ref"] = DEFAULT_PUBLIC_REF

    # ---------------------------------------------------------------- logging
    def _resolve_log_path_locked(self):
        manual = str(self.config.get("server_log_path") or "").strip()
        if manual:
            path = Path(manual)
            if path.is_file():
                return str(path), "manual"
        mc = (self.detection or {}).get("mc") or {}
        log_path = mc.get("log_path")
        if log_path and Path(log_path).is_file():
            source = "server" if mc.get("path") else "client"
            return str(log_path), source
        return None, None

    # --------------------------------------------------------------- session
    def _clear_session_locked(self):
        self.session = None
        self.code = None
        self.own_report = None
        self.imported = {}
        self.diagnosis = None
        self.suggestions = None

    def _targets_locked(self):
        network = (self.detection or {}).get("network") or {}
        gateway = network.get("gateway")
        if not gateway:
            try:
                gateway = system_info.detect_network().get("gateway")
            except Exception:
                gateway = None
        targets = []
        if gateway:
            targets.append({"key": "gateway", "label": "网关", "host": gateway})
        public_ref = str(self.config.get("public_ref") or DEFAULT_PUBLIC_REF)
        if public_ref:
            targets.append({"key": "public", "label": "公网参照", "host": public_ref})
        node_host = str(self.config.get("node_host") or "").strip()
        if node_host:
            targets.append({"key": "relay", "label": "中转节点", "host": node_host})
        return targets

    def _prepare_locked(self, sid=None):
        role = self.config.get("role") or "host"
        node_host = str(self.config.get("node_host") or "").strip()
        if not node_host:
            raise ValueError("请先填写中转节点地址（或让程序读取 frpc.toml）")
        try:
            remote_port = int(self.config.get("remote_port"))
            local_port = int(self.config.get("local_port"))
            duration = int(self.config.get("duration_sec") or 300)
            upload_limit = float(self.config.get("upload_limit_mbps") or 0)
        except Exception as exc:
            raise ValueError("端口 / 时长 / 上传上限格式不正确") from exc
        if not (1 <= remote_port <= 65535):
            raise ValueError("远程端口超出范围")
        if not (1 <= local_port <= 65535):
            raise ValueError("本地端口超出范围")
        if not (5 <= duration <= 7200):
            raise ValueError("测试时长需要在 5 秒到 2 小时之间")

        clock = (self.detection or {}).get("clock") or {}
        if not clock.get("synced"):
            clock = system_info.ntp_clock()

        target_list = self._targets_locked()
        if not any(target["key"] == "relay" for target in target_list):
            raise ValueError("没有可用的中转节点目标")

        log_path = None
        log_source = None
        if role == "host":
            log_path, log_source = self._resolve_log_path_locked()

        session_config = {
            "node_host": node_host,
            "remote_port": remote_port,
            "local_port": local_port,
            "public_ref": str(self.config.get("public_ref") or DEFAULT_PUBLIC_REF),
            "duration_sec": duration,
            "sample_interval_ms": 1000,
            "upload_limit_mbps": upload_limit,
        }
        sid = str(sid or _new_sid())
        session = MeasurementSession(
            sid=sid,
            role=role,
            config=session_config,
            targets=target_list,
            clock=clock,
            log_path=log_path,
            log_source=log_source,
            on_finish=self._on_session_finish,
        )
        self._clear_session_locked()
        self.session = session
        self.code = encode_code(sid, session_config)
        self.last_error = None
        return session

    def prepare(self):
        with self.lock:
            if self.session and self.session.status in ("running", "stopping"):
                raise ValueError("测量进行中")
            if self.session and self.session.status == "configured":
                return self.get_state_locked()
            self._prepare_locked()
            return self.get_state_locked()

    def apply_code(self, code):
        with self.lock:
            if self.session and self.session.status in ("running", "stopping"):
                raise ValueError("测量进行中")
            payload = decode_code(code)
            self.config["role"] = "friend"
            self.config["node_host"] = payload["node_host"]
            self.config["remote_port"] = payload["remote_port"]
            self.config["local_port"] = payload["local_port"]
            self.config["public_ref"] = payload["public_ref"]
            self.config["duration_sec"] = payload["duration_sec"]
            self.config["sample_interval_ms"] = payload["sample_interval_ms"]
            self.manual_fields.update(
                {"node_host", "remote_port", "local_port", "public_ref", "duration_sec"}
            )
            self._clear_session_locked()
            self._prepare_locked(sid=payload["sid"])
            self.code = str(code).strip()
            return self.get_state_locked()

    def start(self):
        with self.lock:
            if self.session and self.session.status in ("running", "stopping"):
                return self.get_state_locked()
            role = self.config.get("role") or "host"
            if role == "friend":
                if not self.session or self.session.status != "configured":
                    raise ValueError("朋友端需要先粘贴主机发来的测试码")
            else:
                if not self.session or self.session.status == "finished":
                    self._prepare_locked()
            session = self.session
            if session is None:
                raise ValueError("会话尚未准备好")
            session.start()
            return self.get_state_locked()

    def stop(self):
        with self.lock:
            session = self.session
            if session is None:
                raise ValueError("还没有会话")
            if session.status == "configured":
                raise ValueError("测量还没开始")
            if session.status == "finished":
                return self.get_state_locked()
        session.stop()
        with self.lock:
            return self.get_state_locked()

    def mark(self, label="朋友掉线"):
        with self.lock:
            session = self.session
            if session is None:
                raise ValueError("还没有会话")
            session.mark_event(label=label)
            return self.get_state_locked()

    def new_session(self):
        with self.lock:
            if self.session and self.session.status in ("running", "stopping"):
                raise ValueError("测量进行中")
            self._clear_session_locked()
            if self.config.get("role") == "host":
                self._prepare_locked()
            return self.get_state_locked()

    def _on_session_finish(self, report):
        try:
            self._save_report(report)
        except Exception:
            pass
        with self.lock:
            if self.session and self.session.sid == report.get("session_id"):
                self.own_report = report
                self._recompute_locked()
            self.last_error = None

    def _recompute_locked(self):
        sid = None
        if self.own_report:
            sid = self.own_report.get("session_id")
        elif self.session:
            sid = self.session.sid
        if not sid:
            self.diagnosis = None
            self.suggestions = None
            return
        reports = {}
        for role, report in self.imported.items():
            if isinstance(report, dict) and report.get("session_id") == sid:
                reports[role] = report
        if self.own_report:
            reports[self.own_report.get("role", "host")] = self.own_report
        host_report = reports.get("host")
        friend_report = reports.get("friend")
        if not host_report and not friend_report:
            self.diagnosis = None
            self.suggestions = None
            return
        self.diagnosis = analysis.diagnose(host_report, friend_report)
        self.suggestions = analysis.build_suggestions(self.diagnosis)

    # ---------------------------------------------------------------- reports
    def _save_report(self, report):
        sid = str(report.get("session_id") or "")
        role = str(report.get("role") or "")
        if not sid or role not in ("host", "friend"):
            return
        safe = "".join(ch for ch in sid if ch.isalnum())[:32] or "session"
        path = self.reports_dir / f"{safe}_{role}.json"
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    def _validate_report(self, report):
        if not isinstance(report, dict):
            raise ValueError("报告文件格式不正确")
        if report.get("version") != 1:
            raise ValueError("报告版本不支持")
        if not report.get("session_id"):
            raise ValueError("报告缺少会话 ID")
        if report.get("role") not in ("host", "friend"):
            raise ValueError("报告缺少角色")
        if not isinstance(report.get("samples"), dict):
            raise ValueError("报告缺少测量数据")
        if not report.get("started_at_ms") or not report.get("ended_at_ms"):
            raise ValueError("报告缺少时间信息")

    def import_report(self, report):
        self._validate_report(report)
        with self.lock:
            current_sid = None
            own_role = None
            if self.own_report:
                current_sid = self.own_report.get("session_id")
                own_role = self.own_report.get("role")
            elif self.session:
                current_sid = self.session.sid
                own_role = self.session.role
            if not current_sid:
                raise ValueError("还没有当前会话报告，无法合并")
            if report.get("session_id") != current_sid:
                raise ValueError("这份报告不属于当前会话")
            role = report.get("role")
            if own_role and role == own_role:
                raise ValueError("这是同角色报告，请导入对方的报告")
            self.imported[role] = report
            if self.own_report:
                self._recompute_locked()
            return self.get_state_locked()

    # ------------------------------------------------------------------ state
    def effective_log(self):
        with self.lock:
            return self._resolve_log_path_locked()

    def get_state_locked(self):
        session = self.session.live_snapshot() if self.session else None
        imported_report = None
        if self.own_report:
            other_role = "friend" if self.own_report.get("role") == "host" else "host"
            imported_report = self.imported.get(other_role)
        elif self.imported:
            imported_report = next(iter(self.imported.values()), None)
        log_path, log_source = self._resolve_log_path_locked()
        return {
            "app": "mc-net-diag",
            "version": VERSION,
            "detection": self.detection,
            "config": dict(self.config),
            "manual_fields": sorted(self.manual_fields),
            "session": session,
            "test_code": self.code,
            "own_report": self.own_report,
            "imported_report": imported_report,
            "diagnosis": self.diagnosis,
            "suggestions": self.suggestions,
            "effective_log": {"path": log_path, "source": log_source},
            "detecting": self._detecting,
            "last_error": self.last_error,
        }

    def get_state(self):
        with self.lock:
            return self.get_state_locked()

    def live(self):
        with self.lock:
            if not self.session:
                raise ValueError("还没有会话")
            return self.session.live_payload()

    # ---------------------------------------------------------------- history
    def history(self):
        items = []
        try:
            paths = sorted(self.reports_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        except Exception:
            paths = []
        for path in paths[:60]:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            items.append(
                {
                    "name": path.name,
                    "session_id": data.get("session_id"),
                    "role": data.get("role"),
                    "created_at_ms": data.get("created_at_ms"),
                    "started_at_ms": data.get("started_at_ms"),
                    "ended_at_ms": data.get("ended_at_ms"),
                    "duration_sec": (data.get("measurement") or {}).get("duration_sec"),
                    "size": path.stat().st_size,
                }
            )
        return items

    def report_path(self, name):
        name = str(name or "")
        if "/" in name or "\\" in name or not name.endswith(".json"):
            raise ValueError("文件名不正确")
        for item in self.history():
            if item["name"] == name:
                return self.reports_dir / name
        raise ValueError("找不到这份历史报告")

    def history_download(self, name):
        return self.report_path(name)

    def export_report(self):
        with self.lock:
            if not self.own_report:
                raise ValueError("当前还没有自己的报告")
            return self.own_report

    # -------------------------------------------------------------- config
    def update_config(self, data):
        if not isinstance(data, dict):
            raise ValueError("配置格式不正确")
        with self.lock:
            if self.session and self.session.status in ("running", "stopping"):
                raise ValueError("测量进行中，不能修改配置")
            changed = False
            role = data.get("role")
            if role is not None:
                if role not in ("host", "friend"):
                    raise ValueError("角色不正确")
                if role != self.config.get("role"):
                    self.config["role"] = role
                    changed = True
                    self._clear_session_locked()
            editable = {
                "node_host",
                "remote_port",
                "local_port",
                "public_ref",
                "duration_sec",
                "upload_limit_mbps",
                "server_log_path",
            }
            for key in editable:
                if key not in data:
                    continue
                value = data[key]
                old = self.config.get(key)
                if key in ("remote_port", "local_port"):
                    try:
                        value = int(value)
                    except Exception as exc:
                        raise ValueError("端口格式不正确") from exc
                    if not (1 <= value <= 65535):
                        raise ValueError("端口超出范围")
                elif key == "duration_sec":
                    try:
                        value = int(value)
                    except Exception as exc:
                        raise ValueError("时长格式不正确") from exc
                    if not (5 <= value <= 7200):
                        raise ValueError("测试时长需要在 5 秒到 2 小时之间")
                elif key == "upload_limit_mbps":
                    try:
                        value = float(value)
                    except Exception as exc:
                        raise ValueError("上行带宽格式不正确") from exc
                    if value < 0:
                        raise ValueError("上行带宽不能为负数")
                else:
                    value = str(value or "").strip()
                if old != value:
                    self.config[key] = value
                    changed = True
                if key == "server_log_path":
                    if value:
                        self.manual_fields.add(key)
                    else:
                        self.manual_fields.discard(key)
                elif key in editable:
                    self.manual_fields.add(key)
            if changed and self.session is not None:
                self._clear_session_locked()
            self.last_error = None
            return self.get_state_locked()
