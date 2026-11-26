"""Unit tests for DeskGlide's chess skill."""

from __future__ import annotations

import chess

from deskglide.chess_skill import (
    extract_san_tokens_from_uia,
    is_chess_command,
    is_self_play_command,
    parse_named_move,
    pick_best_move,
    reconstruct_board_from_moves,
    square_to_screen,
)


def test_chess_intent_detection() -> None:
    assert is_chess_command("play chess and win") is True
    assert is_self_play_command("play chess and win") is True
    assert is_chess_command("knight to f3") is True
    assert is_self_play_command("knight to f3") is False
    assert is_chess_command("castle") is True
    assert is_chess_command("open notepad") is False


def test_named_move_parsing() -> None:
    b = chess.Board()
    assert b.san(parse_named_move("knight to f3", b)) == "Nf3"
