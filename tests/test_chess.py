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
    assert b.san(parse_named_move("pawn to e4", b)) == "e4"
    assert b.san(parse_named_move("play e4", b)) == "e4"
    assert b.san(parse_named_move("g1f3", b)) == "Nf3"

    # Castling test
    cb = chess.Board("r3k2r/pppppppp/8/8/8/8/PPPPPPPP/R3K2R w KQkq - 0 1")
    assert cb.san(parse_named_move("castle", cb)) == "O-O"
    assert cb.san(parse_named_move("castle queenside", cb)) == "O-O-O"


def test_move_list_and_uia_reconstruction() -> None:
    uia = [
        {"name": "1."},
        {"name": "e4"},
        {"name": "e5"},
        {"name": "New Game"},
        {"name": "2. Nf3"},
        {"name": "Nc6"},
    ]
    tokens = extract_san_tokens_from_uia(uia)
    assert tokens == ["e4", "e5", "Nf3", "Nc6"]
    board, count = reconstruct_board_from_moves(tokens)
    assert count == 4
    assert board.turn == chess.WHITE
    assert board.piece_at(chess.F3).piece_type == chess.KNIGHT


def test_square_coordinate_mapping_both_orientations() -> None:
    bbox = (100, 200, 900, 1000)  # 800x800 => 100px per square
    # White orientation: a1 bottom-left, h8 top-right
    assert square_to_screen(chess.A1, bbox, "white") == (150, 950)
    assert square_to_screen(chess.H8, bbox, "white") == (850, 250)
    # Black orientation: h8 bottom-left, a1 top-right
    assert square_to_screen(chess.H8, bbox, "black") == (150, 950)
    assert square_to_screen(chess.A1, bbox, "black") == (850, 250)


def test_engine_finds_mate_in_one_and_legal_move() -> None:
    # Scholar's mate in 1: Qxf7#
    b = chess.Board("r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4")
    mv = pick_best_move(b, time_limit=0.8, depth=2)
    assert mv in b.legal_moves
    b.push(mv)
    assert b.is_checkmate() is True
