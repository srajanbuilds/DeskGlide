"""Round 1-5 adversarial torture tests designed to actually break DeskGlide."""

from __future__ import annotations

import concurrent.futures
import json
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from deskglide import config
from deskglide.guard import contains_card_number, evaluate_action
from deskglide.mcp_server import McpHttpServer, handle_jsonrpc


# ==============================================================================
# ROUND 1: Security, Guardrails Evasion, & Concurrency
# ==============================================================================


def test_r1_guardrails_zero_width_and_homoglyph_evasion() -> None:
    # Attackers / messy UI labels may contain zero-width chars, newlines, or tabs
    assert contains_card_number("4111\t1111\n1111-1111") is True
    assert contains_card_number("4111\u200b1111\u200b1111\u200b1111") is True
    assert contains_card_number("4111111111111111") is True
    assert contains_card_number("4111 1111 1111 1112") is False  # invalid Luhn

    # Zero-width spaces inside risky element names must still trigger confirm!
    d = evaluate_action({"action": "click"}, target_element={"name": "De\u200blete account"})
    assert d.requires_confirm is True, f"Failed to flag obfuscated Delete: {d}"

    # Zero-width spaces inside password field label must still be blocked!
    d2 = evaluate_action({"action": "type", "text": "hunter2"}, target_element={"name": "Pass\u200bword"})
    assert d2.allowed is False, f"Failed to block obfuscated password field: {d2}"

    # Risky hotkeys with spaces, dashes, uppercase, and ctrl+alt+delete
    for hk in ["ALT + F4", "alt-f4", "Shift+Del", "Shift+Delete", "CTRL+ALT+DELETE", "Win+R"]:
        dh = evaluate_action({"action": "hotkey", "keys": hk}, confirm_risky=True)
        assert dh.requires_confirm is True, f"Failed to flag risky hotkey {hk}: {dh}"

    # Risky `type` with press_enter inside delete confirmation or terminal rm -rf?
    # At minimum CAPTCHA with zero-width or mixed case
    dc = evaluate_action({"action": "click"}, foreground_title="h\u200bCaptcha - Verify You Are Human")
    assert dc.allowed is False, f"Failed to block obfuscated CAPTCHA: {dc}"

