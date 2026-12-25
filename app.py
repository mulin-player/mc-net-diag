"""Entry point: start the local service and open the browser."""
from __future__ import annotations

import argparse
import os
import sys
import threading
import webbrowser
from pathlib import Path

from netdiag.server import AppServer, Handler
from netdiag.state import AppState, VERSION


def default_data_dir():
    if not getattr(sys, "frozen", False):
        return Path(__file__).resolve().parent
    # Next to the exe makes the tool portable; fall back to the user's app data
    # when the exe is stored in a read-only location.
    candidate = Path(sys.executable).resolve().parent / "mc-net-diag-data"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        probe = candidate / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return candidate
    except Exception:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "mc-net-diag"


def main():
    parser = argparse.ArgumentParser(description="Minecraft 异地联机掉线诊断")
    parser.add_argument("--port", type=int, default=0, help="本地端口，0 表示自动选择")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认只监听本机")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--data-dir", default="", help="数据目录（默认使用程序所在目录）")
    args = parser.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if args.data_dir:
        base_dir = Path(args.data_dir).resolve()
    else:
        base_dir = default_data_dir()
    state = AppState(base_dir)
    server = AppServer((args.host, args.port), Handler)
    server.app_state = state
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    print(f"联机诊断 v{VERSION} 已启动：{url}")
    print("只监听本机。按 Ctrl+C 退出。")
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在退出…")
    finally:
        try:
            server.shutdown()
        except Exception:
            pass
        server.server_close()


if __name__ == "__main__":
    main()
