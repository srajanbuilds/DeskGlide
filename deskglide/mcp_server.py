"""Built-in MCP server (stdio & loopback HTTP with Bearer token + Origin rejection)."""

from __future__ import annotations

import hmac
import json
import sys
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from deskglide import __version__
from deskglide.config import Settings, load_settings
from deskglide.guard import evaluate_action
from deskglide.overlay import ScreenOverlay
from deskglide.screen import capture_screen, get_focused_element_info, read_ui_elements
from deskglide.skills import resolve_app_target
from deskglide.win32_core import (
    click_at,
    drag_between,
    enable_dpi_awareness,
    focus_window,
    get_foreground_window_info,
    get_window_info,
    list_visible_windows,
    open_target,
    press_hotkey,
    press_key,
    scroll_at,
    type_text,
)

MCP_PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "screenshot",
        "description": "Capture the Windows desktop as a base64 JPEG (respects privacy blocklist & single-app sharing).",
        "inputSchema": {"type": "object", "properties": {"max_width": {"type": "integer", "default": 1280}}},
    },
    {
        "name": "list_windows",
        "description": "List visible top-level Windows applications with titles, PIDs, rectangles, and elevation status.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "ui_elements",
        "description": "Read interactive UI Automation elements from the foreground window (or given hwnd).",
        "inputSchema": {"type": "object", "properties": {"hwnd": {"type": "integer"}}},
    },
    {
        "name": "focus_window",
        "description": "Bring a window to the front by title/process substring.",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "click",
        "description": "Click at screen pixel coordinates.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                "clicks": {"type": "integer", "default": 1},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "type_text",
        "description": "Type Unicode text into the focused control (never types card numbers or into password fields).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "replace": {"type": "boolean", "default": False},
                "press_enter": {"type": "boolean", "default": False},
            },
            "required": ["text"],
        },
    },
    {
        "name": "press_key",
        "description": "Press a single keyboard key (e.g. enter, tab, escape).",
        "inputSchema": {"type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"]},
    },
    {
        "name": "hotkey",
        "description": "Press a keyboard shortcut (e.g. ctrl+s, alt+tab).",
        "inputSchema": {"type": "object", "properties": {"keys": {"type": "string"}}, "required": ["keys"]},
    },
    {
        "name": "scroll",
        "description": "Scroll vertically/horizontally at screen coordinates.",
        "inputSchema": {
            "type": "object",
            "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}, "dy": {"type": "integer", "default": -4}, "dx": {"type": "integer", "default": 0}},
            "required": ["x", "y"],
        },
    },
    {
        "name": "drag",
        "description": "Drag the mouse from (x1, y1) to (x2, y2).",
        "inputSchema": {
            "type": "object",
            "properties": {"x1": {"type": "integer"}, "y1": {"type": "integer"}, "x2": {"type": "integer"}, "y2": {"type": "integer"}},
            "required": ["x1", "y1", "x2", "y2"],
        },
    },
    {
        "name": "open_app",
        "description": "Launch an app, URL, or ms-settings: URI.",
        "inputSchema": {"type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]},
    },
    {
        "name": "annotate",
        "description": "Draw a temporary highlight box with a label on screen.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "w": {"type": "integer", "default": 160},
                "h": {"type": "integer", "default": 48},
                "label": {"type": "string", "default": ""},
            },
            "required": ["x", "y"],
        },
    },
]


def dispatch_tool(
    name: str,
    args: dict[str, Any],
    settings: Settings,
    overlay: ScreenOverlay | None = None,
) -> dict[str, Any]:
    fg = get_foreground_window_info()
    fg_title = fg.title if fg else ""
    fg_elev = fg.elevated if fg else False

    if name == "screenshot":
        shot = capture_screen(
            blocked_apps=settings.blocked_apps,
            shared_app=settings.shared_app,
            max_width=int(args.get("max_width", settings.screenshot_max_width)),
            quality=settings.screenshot_quality,
        )
        return {
            "content": [
                {"type": "image", "data": shot["b64_jpeg"], "mimeType": "image/jpeg"},
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "width": shot["width"],
                            "height": shot["height"],
                            "screen_width": shot["screen_width"],
                            "screen_height": shot["screen_height"],
                            "scale": shot["scale"],
                            "redacted_windows": shot["redacted_windows"],
                        }
                    ),
                },
            ]
        }

    if name == "list_windows":
        return {"content": [{"type": "text", "text": json.dumps([w.to_dict() for w in list_visible_windows()])}]}

    if name == "ui_elements":
        req_hwnd = args.get("hwnd")
        win_info = get_window_info(int(req_hwnd)) if req_hwnd is not None else fg
        if win_info:
            hay = f"{win_info.title} {win_info.process_name}".lower()
            blocked_lower = [b.strip().lower() for b in (settings.blocked_apps or []) if b.strip()]
            if any(b in hay for b in blocked_lower):
                return {"isError": True, "content": [{"type": "text", "text": "Blocked: window is on the privacy blocklist."}]}
            shared_lower = (settings.shared_app or "").strip().lower()
            if shared_lower and shared_lower not in hay:
                return {"isError": True, "content": [{"type": "text", "text": f"Blocked: privacy mode is limited to '{settings.shared_app}'."}]}
        elems = read_ui_elements(int(req_hwnd) if req_hwnd is not None else None, max_elements=80)
        return {"content": [{"type": "text", "text": json.dumps(elems)}]}

    if name == "focus_window":
        query = str(args["query"]).strip()
        ql = query.lower()
        match = next(
            (w for w in list_visible_windows(include_minimized=True) if ql and (ql in w.title.lower() or ql in w.process_name.lower())),
            None,
        )
        if not match:
            return {"content": [{"type": "text", "text": "Window not found."}]}
        hay = f"{match.title} {match.process_name}".lower()
        blocked_lower = [b.strip().lower() for b in (settings.blocked_apps or []) if b.strip()]
        if any(b in hay for b in blocked_lower):
            return {"isError": True, "content": [{"type": "text", "text": "Blocked: window is on the privacy blocklist."}]}
        shared_lower = (settings.shared_app or "").strip().lower()
        if shared_lower and shared_lower not in hay:
            return {"isError": True, "content": [{"type": "text", "text": f"Blocked: privacy mode is limited to '{settings.shared_app}'."}]}
        win = focus_window(match.hwnd)
        return {"content": [{"type": "text", "text": f"Focused {win.title}" if win else "Window not found."}]}

    if name == "click":
        guard = evaluate_action({"action": "click"}, foreground_title=fg_title, foreground_elevated=fg_elev, confirm_risky=False)
        if not guard.allowed:
            return {"isError": True, "content": [{"type": "text", "text": guard.blocked_reason}]}
        x, y = int(args["x"]), int(args["y"])
        btn = str(args.get("button", "left")).lower()
        if btn not in {"left", "right", "middle"}:
            btn = "left"
        clicks = max(1, min(3, int(args.get("clicks", 1))))
        if overlay:
            overlay.show_pointer_pulse(x, y, "MCP click", duration=0.7)
        click_at(x, y, button=btn, clicks=clicks, glide=settings.glide_cursor)
        return {"content": [{"type": "text", "text": f"Clicked ({x}, {y}) [{btn} x{clicks}]"}]}

    if name == "type_text":
        text = str(args["text"])
        focused = get_focused_element_info()
        guard = evaluate_action(
            {"action": "type", "text": text},
            target_element=focused,
            foreground_title=fg_title,
            foreground_elevated=fg_elev,
            confirm_risky=False,
        )
        if not guard.allowed:
            return {"isError": True, "content": [{"type": "text", "text": guard.blocked_reason}]}
        type_text(text, replace=bool(args.get("replace", False)), press_enter=bool(args.get("press_enter", False)))
        return {"content": [{"type": "text", "text": f"Typed {len(text)} chars"}]}

    if name == "press_key":
        key = str(args["key"])
        guard = evaluate_action({"action": "press_key", "key": key}, foreground_title=fg_title, foreground_elevated=fg_elev, confirm_risky=False)
        if not guard.allowed:
            return {"isError": True, "content": [{"type": "text", "text": guard.blocked_reason}]}
        ok = press_key(key)
        return {"isError": not ok, "content": [{"type": "text", "text": f"Pressed {key}" if ok else f"Unknown key: {key}"}]}

    if name == "hotkey":
        keys = str(args["keys"])
        guard = evaluate_action({"action": "hotkey", "keys": keys}, foreground_title=fg_title, foreground_elevated=fg_elev, confirm_risky=False)
        if not guard.allowed:
            return {"isError": True, "content": [{"type": "text", "text": guard.blocked_reason}]}
        ok = press_hotkey(keys)
        return {"isError": not ok, "content": [{"type": "text", "text": f"Pressed {keys}" if ok else f"Unknown hotkey: {keys}"}]}

    if name == "scroll":
        guard = evaluate_action({"action": "scroll"}, foreground_title=fg_title, foreground_elevated=fg_elev, confirm_risky=False)
        if not guard.allowed:
            return {"isError": True, "content": [{"type": "text", "text": guard.blocked_reason}]}
        scroll_at(int(args["x"]), int(args["y"]), dy=int(args.get("dy", -4)), dx=int(args.get("dx", 0)))
        return {"content": [{"type": "text", "text": "Scrolled"}]}

    if name == "drag":
        guard = evaluate_action({"action": "drag"}, foreground_title=fg_title, foreground_elevated=fg_elev, confirm_risky=False)
        if not guard.allowed:
            return {"isError": True, "content": [{"type": "text", "text": guard.blocked_reason}]}
        drag_between(int(args["x1"]), int(args["y1"]), int(args["x2"]), int(args["y2"]), glide=settings.glide_cursor)
        return {"content": [{"type": "text", "text": "Dragged"}]}

    if name == "open_app":
        raw_target = str(args["target"])
        guard = evaluate_action({"action": "open_app", "target": raw_target}, foreground_title=fg_title, foreground_elevated=fg_elev, confirm_risky=False)
        if not guard.allowed or guard.requires_confirm:
            return {"isError": True, "content": [{"type": "text", "text": guard.blocked_reason or guard.risk_reason}]}
        msg = open_target(resolve_app_target(raw_target))
        return {"content": [{"type": "text", "text": msg}]}

    if name == "annotate":
        if overlay:
            overlay.show_box(int(args["x"]), int(args["y"]), int(args.get("w", 160)), int(args.get("h", 48)), str(args.get("label", "")), duration=3.0)
            return {"content": [{"type": "text", "text": "Annotation displayed."}]}
        return {"content": [{"type": "text", "text": "Overlay not active in headless stdio mode."}]}

    return {"isError": True, "content": [{"type": "text", "text": f"Unknown tool: {name}"}]}


def handle_jsonrpc(
    req: dict[str, Any],
    settings: Settings,
    overlay: ScreenOverlay | None = None,
) -> dict[str, Any] | None:
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "deskglide", "version": __version__},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        if not isinstance(params, dict):
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params"}}
        tname = str(params.get("name", ""))
        targs = params.get("arguments")
        if targs is None:
            targs = {}
        if not isinstance(targs, dict):
            return {"jsonrpc": "2.0", "id": req_id, "result": {"isError": True, "content": [{"type": "text", "text": "Tool arguments must be an object."}]}}
        try:
            res = dispatch_tool(tname, targs, settings, overlay=overlay)
            return {"jsonrpc": "2.0", "id": req_id, "result": res}
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": req_id, "result": {"isError": True, "content": [{"type": "text", "text": str(exc)}]}}
    if req_id is None:
        return None
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def run_stdio_server() -> None:
    enable_dpi_awareness()
    settings = load_settings()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        resp = handle_jsonrpc(req, settings, overlay=None)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


class McpHttpServer:
    """Loopback-only HTTP MCP server requiring Bearer token and rejecting browser Origins."""

    def __init__(
        self,
        *,
        port: int,
        token: str,
        get_settings: Callable[[], Settings],
        overlay: ScreenOverlay | None = None,
    ) -> None:
        self.port = int(port)
        self.token = token
        self.get_settings = get_settings
        self.overlay = overlay
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        owner = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: Any) -> None:
                return

            def _send_json(self, code: int, obj: dict[str, Any]) -> None:
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                if self.path not in ("/mcp", "/"):
                    self._send_json(404, {"error": "Not found"})
                    return
                # Refuse cross-origin browser requests
                if self.headers.get("Origin"):
                    self._send_json(403, {"error": "Browser origins are rejected."})
                    return
                auth = self.headers.get("Authorization", "")
                expected = f"Bearer {owner.token}"
                if not hmac.compare_digest(auth, expected):
                    self._send_json(401, {"error": "Unauthorized"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0") or 0)
                except ValueError:
                    self._send_json(400, {"error": "Invalid Content-Length"})
                    return
                if length <= 0 or length > 2_000_000:
                    self._send_json(400, {"error": "Invalid body length"})
                    return
                try:
                    req = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    self._send_json(400, {"error": "Invalid JSON"})
                    return
                if not isinstance(req, dict):
                    self._send_json(400, {"error": "JSON-RPC payload must be an object"})
                    return
                resp = handle_jsonrpc(req, owner.get_settings(), overlay=owner.overlay)
                if resp is None:
                    self.send_response(204)
                    self.end_headers()
                    return
                self._send_json(200, resp)

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), _Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, name="DeskGlideMCP", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._server:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
