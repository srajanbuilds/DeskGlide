"""CLI & GUI entrypoint for DeskGlide."""

from __future__ import annotations

import argparse
import sys
import time

from deskglide import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="deskglide",
        description="DeskGlide — Free, open-source voice-controlled Windows desktop AI agent.",
    )
    parser.add_argument("--version", action="version", version=f"DeskGlide {__version__}")
    parser.add_argument("--mcp", action="store_true", help="Run as an MCP server over stdio.")
    parser.add_argument("--mcp-http", action="store_true", help="Run as a loopback HTTP MCP server (127.0.0.1).")
    parser.add_argument("--port", type=int, default=47821, help="Port for --mcp-http.")
    parser.add_argument("--run", type=str, default="", help="Run a single task headlessly from CLI.")
    parser.add_argument("--demo", action="store_true", help="Run the offline visual demo.")
    args = parser.parse_args(argv)

    if args.mcp:
        from deskglide.mcp_server import run_stdio_server

        run_stdio_server()
        return 0

    if args.mcp_http:
        from deskglide.config import load_settings
        from deskglide.mcp_server import McpHttpServer
        from deskglide.win32_core import enable_dpi_awareness

        enable_dpi_awareness()
        s = load_settings()
        srv = McpHttpServer(port=args.port, token=s.mcp_token, get_settings=lambda: s)
        srv.start()
        print(f"DeskGlide MCP HTTP listening on http://127.0.0.1:{args.port}/mcp")
        print(f"Authorization: Bearer {s.mcp_token}")
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            srv.stop()
        return 0

    if args.run or args.demo:
        from deskglide.agent import DesktopAgent
        from deskglide.config import load_settings
        from deskglide.win32_core import enable_dpi_awareness

        enable_dpi_awareness()
        s = load_settings()
        done_flag = []

        def _ev(ev: dict) -> None:
            t = ev.get("type")
            if t == "step":
                print(f"  -> {ev['step'].get('summary')}")
            elif t == "confirm":
                ans = input(f"[CONFIRM] {ev['reason']} (y/N): ").strip().lower()
                agent.respond_confirm(ans in {"y", "yes"})
            elif t in {"done", "error"}:
                print(f"[{t.upper()}] {ev.get('message')}")
                done_flag.append(True)
            elif t == "status":
                print(f"[{ev.get('status')}] {ev.get('message')}")

        agent = DesktopAgent(get_settings=lambda: s, on_event=_ev, overlay=None)
        goal = args.run or "Show how DeskGlide works"
        if not agent.start_task(goal, demo=args.demo and not args.run):
            print("[ERROR] Empty task goal.")
            return 1
        try:
            while not done_flag and agent.running:
                time.sleep(0.1)
        except KeyboardInterrupt:
            agent.stop("Interrupted")
            return 130
        return 0

    # Default: launch desktop GUI (WebView2 HUD + tray + overlay + global hooks)
    from deskglide.app import DeskGlideApp

    DeskGlideApp().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
