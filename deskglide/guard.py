"""Safety guardrails: password/card protection, risky-action detection, and UAC/CAPTCHA checks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# Zero-width / invisible formatting chars that can evade naive regex checks
_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")

# Words indicating potentially irreversible or sensitive actions
RISKY_PATTERNS = re.compile(
