"""Smart built-in skills: calculator fast-path, pre-click element verification, and app aliases."""

from __future__ import annotations

import ast
import operator
import re
from typing import Any

# Common Windows app & Settings aliases
APP_ALIASES: dict[str, str] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "files": "explorer.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "terminal": "wt.exe",
    "powershell": "powershell.exe",
    "edge": "msedge.exe",
    "chrome": "chrome.exe",
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "night light": "ms-settings:nightlight",
    "display settings": "ms-settings:display",
    "sound settings": "ms-settings:sound",
    "bluetooth": "ms-settings:bluetooth",
    "wifi": "ms-settings:network-wifi",
    "wi-fi": "ms-settings:network-wifi",
    "network settings": "ms-settings:network",
    "dark mode": "ms-settings:personalization-colors",
    "task manager": "taskmgr.exe",
    "snipping tool": "snippingtool.exe",
    "clock": "ms-clock:",
}

_SAFE_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def resolve_app_target(name: str) -> str:
    n = name.strip()
    return APP_ALIASES.get(n.lower(), n)


def _eval_ast(node: ast.AST, depth: int = 0) -> float:
    if depth > 20:
        raise ValueError("Expression too deeply nested")
    if isinstance(node, ast.Expression):
        return _eval_ast(node.body, depth + 1)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_OPS:
        left = _eval_ast(node.left, depth + 1)
        right = _eval_ast(node.right, depth + 1)
        if isinstance(node.op, ast.Pow) and (abs(right) > 30 or abs(left) > 1e6):
            raise ValueError("Exponent too large")
        val = float(_SAFE_OPS[type(node.op)](left, right))
        if val != val or val in (float("inf"), float("-inf")):
            raise ValueError("Non-finite result")
        return val
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_OPS:
        return float(_SAFE_OPS[type(node.op)](_eval_ast(node.operand, depth + 1)))
    raise ValueError("Unsupported expression")


_DATE_OR_PHONE_RE = re.compile(
    r"^\d{4}-\d{1,2}-\d{1,2}$|^\d{1,2}-\d{1,2}-\d{2,4}$|^\d{3}-\d{3}-\d{4}$|^\d{3}-\d{4}$"
)


def try_parse_math(text: str) -> tuple[str, str] | None:
    """Detect natural-language arithmetic like '52 plus 96' or '12 percent of 250'.

    Returns (calculator_expression, formatted_result) or None.
    """
    t = text.strip().lower()
    if not t or len(t) > 120:
        return None
    t = re.sub(r"^(?:calculate|compute|what is|what's|solve|open calculator and (?:calculate|compute|find))\s+", "", t)
    t = t.rstrip("?.!").strip()

    # Reject dates (2026-12-21) and phone numbers (555-123-4567) so they never launch Calculator
    if _DATE_OR_PHONE_RE.match(t):
        return None

    # Handle "X percent of Y"
    pct = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*(?:%|percent)\s+of\s+(-?\d+(?:\.\d+)?)", t)
    if pct:
        a, b = float(pct.group(1)), float(pct.group(2))
        val = (a / 100.0) * b
        expr = f"{a:g}/100*{b:g}"
        return expr, f"{val:g}"

    # Convert spoken operators
    norm = t
    replacements = [
        (r"\bmultiplied by\b|\btimes\b|×", "*"),
        (r"\bdivided by\b|\bover\b|÷", "/"),
        (r"\bplus\b|\badded to\b", "+"),
        (r"\bminus\b|−", "-"),
        (r"\bto the power of\b|\^", "**"),
    ]
    for pat, rep in replacements:
        norm = re.sub(pat, f" {rep} ", norm)

    norm = norm.strip()
    if not re.fullmatch(r"[\d\.\s\+\-\*/\(\)]+", norm):
        return None
    if not any(op in norm for op in ["+", "-", "*", "/"]):
        return None
    try:
        tree = ast.parse(norm, mode="eval")
        val = _eval_ast(tree)
        calc_expr = re.sub(r"\s+", "", norm).replace("**", "^")
        return calc_expr, f"{val:.10g}"
    except Exception:
        return None


def verify_target_element(
    target_id: int | None,
    expected_name: str,
    fresh_elements: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Re-verify the target UI element before clicking so shifted windows don't misclick."""
    if not fresh_elements:
        return None
    expected_l = (expected_name or "").strip().lower()

    if target_id is not None:
        by_id = next((e for e in fresh_elements if e.get("id") == target_id), None)
        if by_id:
            name_l = str(by_id.get("name", "")).lower()
            if not expected_l or expected_l in name_l or name_l in expected_l:
                return by_id

    if expected_l:
        exact = next((e for e in fresh_elements if str(e.get("name", "")).lower() == expected_l), None)
        if exact:
            return exact
        partial = next((e for e in fresh_elements if expected_l in str(e.get("name", "")).lower()), None)
        if partial:
            return partial

    return None
