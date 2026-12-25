"""HTTP server for the local web UI."""
from __future__ import annotations

import json
import mimetypes
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

if getattr(sys, "frozen", False):
    STATIC_DIR = Path(sys._MEIPASS) / "netdiag" / "static"
else:
    STATIC_DIR = Path(__file__).resolve().parent / "static"


class AppServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # ------------------------------------------------------------ responses
    def _send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, body, content_type, status=200, download_name=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if download_name:
            self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
        self.end_headers()
        self.wfile.write(body)

    def _error(self, message, status=400):
        self._send_json({"ok": False, "error": str(message)}, status=status)

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except Exception:
            length = 0
        if length > 20 * 1024 * 1024:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise ValueError("请求不是合法的 JSON") from exc

    def _state(self):
        return self.server.app_state

    # ------------------------------------------------------------------ GET
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/state":
                self._send_json(self._state().get_state())
                return
            if path == "/api/live":
                self._send_json(self._state().live())
                return
            if path == "/api/history":
                self._send_json({"items": self._state().history()})
                return
            if path == "/api/history/download":
                query = parse_qs(parsed.query)
                name = (query.get("name") or [""])[0]
                report_path = self._state().report_path(name)
                body = report_path.read_bytes()
                self._send_bytes(body, "application/json; charset=utf-8", download_name=name)
                return
            if path == "/api/report/export":
                report = self._state().export_report()
                filename = f"mc-netdiag-{report.get('session_id', 'session')}-{report.get('role', 'report')}.json"
                body = json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")
                self._send_bytes(body, "application/json; charset=utf-8", download_name=filename)
                return
            if path == "/api/health":
                self._send_json({"ok": True, "version": self._state().get_state().get("version")})
                return
            self._serve_static(path)
        except ValueError as exc:
            self._error(exc)
        except BrokenPipeError:
            pass
        except Exception as exc:
            self._error(f"服务器错误：{exc}", status=500)

    def _serve_static(self, path):
        if path in ("", "/"):
            rel = "index.html"
        else:
            rel = unquote(path).lstrip("/")
        static_root = STATIC_DIR.resolve()
        target = (static_root / rel).resolve()
        try:
            target.relative_to(static_root)
        except ValueError:
            self._error("not found", status=404)
            return
        if not target.is_file():
            self._error("not found", status=404)
            return
        mime, _ = mimetypes.guess_type(str(target))
        if target.suffix.lower() in (".html", ".css", ".js"):
            mime = {
                ".html": "text/html; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
            }[target.suffix.lower()]
        self._send_bytes(target.read_bytes(), mime or "application/octet-stream")

    # ----------------------------------------------------------------- POST
    def do_POST(self):
        path = urlparse(self.path).path
        try:
            body = self._read_json()
            state = self._state()
            if path == "/api/detect":
                state.detect(force=True)
            elif path == "/api/config":
                state.update_config(body)
            elif path == "/api/session/prepare":
                state.prepare()
            elif path == "/api/session/apply_code":
                state.apply_code(body.get("code"))
            elif path == "/api/session/start":
                state.start()
            elif path == "/api/session/stop":
                state.stop()
            elif path == "/api/session/mark":
                state.mark(body.get("label") or "朋友掉线")
            elif path == "/api/session/new":
                state.new_session()
            elif path == "/api/report/import":
                report = body.get("report") if isinstance(body, dict) and "report" in body else body
                state.import_report(report)
            elif path == "/api/exit":
                self._send_json({"ok": True})
                threading.Timer(0.4, self.server.shutdown).start()
                return
            else:
                self._error("not found", status=404)
                return
            self._send_json({"ok": True})
        except ValueError as exc:
            self._error(exc)
        except RuntimeError as exc:
            self._error(exc)
        except BrokenPipeError:
            pass
        except Exception as exc:
            self._error(f"服务器错误：{exc}", status=500)

    def log_message(self, fmt, *args):
        # Keep the console quiet; uncomment the next line when debugging.
        # super().log_message(fmt, *args)
        return
