"""Safety guardrails: password/card protection, risky-action detection, and UAC/CAPTCHA checks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# Zero-width / invisible formatting chars and ASCII control chars that can evade naive regex checks
_INVISIBLE_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060\ufeff]")

# Words indicating potentially irreversible or sensitive actions
RISKY_PATTERNS = re.compile(
    r"\b("
    r"send|submit|post|publish|tweet|reply all|"
    r"delete|remove|trash|erase|wipe|format|uninstall|clear all|empty recycle|"
    r"pay|purchase|buy|checkout|place order|transfer|wire|confirm payment|"
    r"shut\s?down|restart|reboot|sign out|log out|factory reset|"
    r"grant permission|allow access|run as admin|disable firewall|turn off defender"
    r")\b",
    re.IGNORECASE,
)

CAPTCHA_PATTERNS = re.compile(
    r"\b(captcha|recaptcha|hcaptcha|turnstile|verify you are human|i am not a robot|i'm not a robot)\b",
    re.IGNORECASE,
)

DANGEROUS_TARGET_SCHEMES = (
    "javascript:",
    "vbscript:",
    "file:",
    "data:",
    "ms-msdt:",
    "search-ms:",
    "ms-appinstaller:",
    "smb:",
)
DANGEROUS_SHELL_RE = re.compile(
    r"\b(cmd(?:\.exe)?\s*/[ck]|powershell(?:\.exe)?\s+-(?:enc|encodedcommand|command|c)\b|"
    r"format\s+[a-z]:|diskpart|reg\s+delete|bcdedit|netsh\s+advfirewall\s+set\s+allprofiles\s+state\s+off|"
    r"rm\s+-rf|del\s+/[sfq]|rundll32|mshta|wscript|cscript|certutil)\b",
    re.IGNORECASE,
)

RISKY_HOTKEYS = {
    "alt+f4",
    "ctrl+shift+delete",
    "ctrl+shift+del",
    "shift+delete",
    "shift+del",
    "ctrl+alt+delete",
    "ctrl+alt+del",
    "win+r",
}

CARD_RE = re.compile(r"(?:\d[\s\-]*?){13,19}")


def _clean_text(s: str) -> str:
    return _INVISIBLE_RE.sub("", s or "")


def _luhn_check(digits: str) -> bool:
    nums = [int(c) for c in digits if c.isdigit()]
    if len(nums) < 13 or len(nums) > 19:
        return False
    checksum = 0
    alt = False
    for d in reversed(nums):
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        checksum += d
        alt = not alt
    return checksum % 10 == 0


def contains_card_number(text: str) -> bool:
    cleaned = _clean_text(text)
    for match in CARD_RE.findall(cleaned):
        digits = "".join(ch for ch in match if ch.isdigit())
        if _luhn_check(digits):
            return True
    return False


def _normalize_hotkey(keys: Any) -> str:
    if isinstance(keys, list):
        parts = [str(k).strip().lower() for k in keys if str(k).strip()]
    else:
        raw = _clean_text(str(keys or "")).lower()
        parts = [p.strip() for p in re.split(r"[+\-\s]+", raw) if p.strip()]
    # Normalize aliases
    alias = {"control": "ctrl", "windows": "win", "super": "win", "meta": "win", "del": "delete"}
    return "+".join(alias.get(p, p) for p in parts)


@dataclass
class GuardDecision:
    allowed: bool = True
    requires_confirm: bool = False
    blocked_reason: str = ""
    risk_reason: str = ""


def evaluate_action(
    action: dict[str, Any],
    *,
    target_element: dict[str, Any] | None = None,
    foreground_title: str = "",
    foreground_elevated: bool = False,
    confirm_risky: bool = True,
) -> GuardDecision:
    """Evaluate an agent action before executing it on the user's desktop."""
    kind = _clean_text(str(action.get("action", ""))).lower().strip()
    text = _clean_text(str(action.get("text", "") or ""))
    reason = _clean_text(str(action.get("reason", "") or ""))
    target = _clean_text(str(action.get("target", "") or ""))
    element_name = _clean_text(str((target_element or {}).get("name", "") or ""))
    fg_clean = _clean_text(foreground_title)
    is_password = bool((target_element or {}).get("is_password", False))

    # 1. Hard-block CAPTCHAs regardless of confirm_risky
    if CAPTCHA_PATTERNS.search(fg_clean) or CAPTCHA_PATTERNS.search(element_name):
        return GuardDecision(
            allowed=False,
            blocked_reason="CAPTCHA detected. Please solve it manually, then continue.",
        )

    # 2. Hard-block elevated Admin windows
    if foreground_elevated and kind in {"click", "double_click", "right_click", "type", "press_key", "hotkey", "drag", "scroll"}:
        return GuardDecision(
            allowed=False,
            blocked_reason=f"'{fg_clean}' is running as Administrator. Windows blocks standard apps from controlling it.",
        )

    # 3. Hard-block password fields and payment card numbers
    if kind == "type":
        if is_password:
            return GuardDecision(
                allowed=False,
                blocked_reason="Blocked: DeskGlide never types into password fields.",
            )
        if contains_card_number(text):
            return GuardDecision(
                allowed=False,
                blocked_reason="Blocked: Detected a possible payment card number. DeskGlide never types card numbers.",
            )
        if re.search(r"\b(password|passcode|pin|cvv|cvc)\b", element_name, re.IGNORECASE):
            return GuardDecision(
                allowed=False,
                blocked_reason=f"Blocked: Refusing to type into sensitive field '{element_name}'.",
            )

    # 4. Hard-block dangerous URI schemes and UNC paths on open_app
    if kind == "open_app":
        tl = target.strip().lower()
        if tl.startswith(("\\\\", "//")) or any(tl.startswith(sch) for sch in DANGEROUS_TARGET_SCHEMES):
            return GuardDecision(
                allowed=False,
                blocked_reason=f"Blocked unsafe target scheme: {target}",
            )
        if DANGEROUS_SHELL_RE.search(target):
            return GuardDecision(
                allowed=True,
                requires_confirm=True,
                risk_reason=f"Potentially dangerous command target: {target}",
            )

    # 5. Ask before risky actions
    if confirm_risky and kind in {"click", "double_click", "right_click", "press_key", "hotkey", "open_app"}:
        combined = f"{element_name} {reason} {target} {action.get('keys', '')}"
        m = RISKY_PATTERNS.search(combined)
        if m:
            label = element_name or target or reason or kind
            return GuardDecision(
                allowed=True,
                requires_confirm=True,
                risk_reason=f"This action may be irreversible ({m.group(1)}): {label}",
            )
        if kind == "hotkey":
            norm_hk = _normalize_hotkey(action.get("keys", ""))
            if norm_hk in RISKY_HOTKEYS:
                return GuardDecision(
                    allowed=True,
                    requires_confirm=True,
                    risk_reason=f"Hotkey '{action.get('keys')}' can close, delete, or launch privileged commands.",
                )

    return GuardDecision(allowed=True)
