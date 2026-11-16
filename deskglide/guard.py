"""Safety guardrails: password/card protection, risky-action detection, and UAC/CAPTCHA checks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# Zero-width / invisible formatting chars that can evade naive regex checks
_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")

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
