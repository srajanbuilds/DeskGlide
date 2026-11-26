"""Chess board skill: move-list/vision reading, strict legality, built-in engine (+ optional Stockfish), and self-play."""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

import chess
import chess.engine
import numpy as np
from PIL import Image

from deskglide.config import DATA_DIR, Settings
from deskglide.providers import call_vision_model
from deskglide.screen import capture_screen, img_xy_to_screen, read_ui_elements

# Piece values (centipawns) and simplified PeSTO-inspired piece-square tables (white perspective, rank 8 -> 1)
_PIECE_VALUES = {
    chess.PAWN: 100,
    chess.KNIGHT: 320,
    chess.BISHOP: 330,
    chess.ROOK: 500,
    chess.QUEEN: 900,
    chess.KING: 20000,
}

_PST_PAWN = [
    0,  0,  0,  0,  0,  0,  0,  0,
    50, 50, 50, 50, 50, 50, 50, 50,
    10, 10, 20, 30, 30, 20, 10, 10,
    5,  5, 10, 27, 27, 10,  5,  5,
    0,  0,  0, 24, 24,  0,  0,  0,
    5, -5,-10,  0,  0,-10, -5,  5,
    5, 10, 10,-20,-20, 10, 10,  5,
    0,  0,  0,  0,  0,  0,  0,  0,
]
_PST_KNIGHT = [
    -50,-40,-30,-30,-30,-30,-40,-50,
    -40,-20,  0,  0,  0,  0,-20,-40,
    -30,  0, 10, 15, 15, 10,  0,-30,
    -30,  5, 15, 20, 20, 15,  5,-30,
    -30,  0, 15, 20, 20, 15,  0,-30,
    -30,  5, 10, 15, 15, 10,  5,-30,
    -40,-20,  0,  5,  5,  0,-20,-40,
    -50,-40,-30,-30,-30,-30,-40,-50,
]
_PST_BISHOP = [
    -20,-10,-10,-10,-10,-10,-10,-20,
    -10,  0,  0,  0,  0,  0,  0,-10,
    -10,  0,  5, 10, 10,  5,  0,-10,
    -10,  5,  5, 10, 10,  5,  5,-10,
    -10,  0, 10, 10, 10, 10,  0,-10,
    -10, 10, 10, 10, 10, 10, 10,-10,
    -10,  5,  0,  0,  0,  0,  5,-10,
    -20,-10,-10,-10,-10,-10,-10,-20,
]
_PST_ROOK = [
    0,  0,  0,  0,  0,  0,  0,  0,
    5, 10, 10, 10, 10, 10, 10,  5,
    -5,  0,  0,  0,  0,  0,  0, -5,
    -5,  0,  0,  0,  0,  0,  0, -5,
    -5,  0,  0,  0,  0,  0,  0, -5,
    -5,  0,  0,  0,  0,  0,  0, -5,
    -5,  0,  0,  0,  0,  0,  0, -5,
    0,  0,  0,  5,  5,  0,  0,  0,
]
_PST_QUEEN = [
    -20,-10,-10, -5, -5,-10,-10,-20,
    -10,  0,  0,  0,  0,  0,  0,-10,
    -10,  0,  5,  5,  5,  5,  0,-10,
    -5,  0,  5,  5,  5,  5,  0, -5,
    0,  0,  5,  5,  5,  5,  0, -5,
    -10,  5,  5,  5,  5,  5,  0,-10,
    -10,  0,  5,  0,  0,  0,  0,-10,
    -20,-10,-10, -5, -5,-10,-10,-20,
]
_PST_KING = [
    -30,-40,-40,-50,-50,-40,-40,-30,
    -30,-40,-40,-50,-50,-40,-40,-30,
    -30,-40,-40,-50,-50,-40,-40,-30,
    -30,-40,-40,-50,-50,-40,-40,-30,
    -20,-30,-30,-40,-40,-30,-30,-20,
    -10,-20,-20,-20,-20,-20,-20,-10,
    20, 20,  0,  0,  0,  0, 20, 20,
    20, 30, 10,  0,  0, 10, 30, 20,
]
_PSTS = {
    chess.PAWN: _PST_PAWN,
    chess.KNIGHT: _PST_KNIGHT,
    chess.BISHOP: _PST_BISHOP,
    chess.ROOK: _PST_ROOK,
    chess.QUEEN: _PST_QUEEN,
    chess.KING: _PST_KING,
}

# Pre-build mirrored PST lookup (python-chess squares are a1=0..h8=63)
def _pst_score(piece_type: int, sq: int, color: bool) -> int:
    table = _PSTS[piece_type]
    rank = chess.square_rank(sq)
    file = chess.square_file(sq)
    idx = (7 - rank) * 8 + file if color == chess.WHITE else rank * 8 + file
    return table[idx]


def evaluate_board(board: chess.Board) -> int:
    """Static evaluation from White's perspective in centipawns."""
    if board.is_checkmate():
        return -99999 if board.turn == chess.WHITE else 99999
    if board.is_stalemate() or board.is_insufficient_material() or board.can_claim_draw():
        return 0

    score = 0
    for sq, piece in board.piece_map().items():
        val = _PIECE_VALUES[piece.piece_type] + _pst_score(piece.piece_type, sq, piece.color)
        score += val if piece.color == chess.WHITE else -val
    return score


def _move_order_key(board: chess.Board, move: chess.Move) -> int:
    score = 0
    if board.is_capture(move):
        victim = board.piece_at(move.to_square)
        attacker = board.piece_at(move.from_square)
        score += 1000 + (_PIECE_VALUES.get(victim.piece_type, 100) if victim else 100) - (_PIECE_VALUES.get(attacker.piece_type, 100) if attacker else 0)
    if move.promotion:
        score += 800 + _PIECE_VALUES.get(move.promotion, 0)
    if board.gives_check(move):
        score += 300
    return score


def _alphabeta(board: chess.Board, depth: int, alpha: int, beta: int, deadline: float) -> int:
    if depth <= 0 or board.is_game_over() or time.monotonic() >= deadline:
        return evaluate_board(board) if board.turn == chess.WHITE else -evaluate_board(board)

    best = -1000000
    moves = sorted(board.legal_moves, key=lambda m: _move_order_key(board, m), reverse=True)
    for move in moves:
        board.push(move)
        val = -_alphabeta(board, depth - 1, -beta, -alpha, deadline)
        board.pop()
        if val > best:
            best = val
        if best > alpha:
            alpha = best
        if alpha >= beta:
            break
    return best


def find_stockfish_path() -> str | None:
    for cand in [
        shutil.which("stockfish"),
        str(DATA_DIR / "stockfish.exe"),
        str(DATA_DIR / "stockfish" / "stockfish.exe"),
    ]:
        if cand and os.path.isfile(cand):
            return cand
    return None


def pick_best_move(board: chess.Board, *, time_limit: float = 0.6, depth: int = 3) -> chess.Move:
    """Choose the best legal move using Stockfish if installed, otherwise fast built-in alpha-beta."""
    legal = list(board.legal_moves)
    if not legal:
        raise ValueError("No legal moves available.")
    if len(legal) == 1:
        return legal[0]

    sf = find_stockfish_path()
    if sf:
        try:
            with chess.engine.SimpleEngine.popen_uci(sf) as engine:
                res = engine.play(board, chess.engine.Limit(time=max(0.15, min(2.0, time_limit))))
                if res.move and res.move in board.legal_moves:
                    return res.move
        except Exception:
            pass

    deadline = time.monotonic() + max(0.3, time_limit)
    moves = sorted(legal, key=lambda m: _move_order_key(board, m), reverse=True)
    best_move = moves[0]
    best_score = -1000000

    for move in moves:
        board.push(move)
        score = -_alphabeta(board, max(1, depth - 1), -1000000, -best_score, deadline)
        board.pop()
        if score > best_score:
            best_score = score
            best_move = move
        if time.monotonic() >= deadline:
            break
    return best_move


# --- Intent & spoken move parsing ---

_PIECE_WORDS = {
    "knight": chess.KNIGHT,
    "horse": chess.KNIGHT,
    "bishop": chess.BISHOP,
    "rook": chess.ROOK,
    "castle": chess.ROOK,
    "queen": chess.QUEEN,
    "king": chess.KING,
    "pawn": chess.PAWN,
}

_CHESS_CMD_RE = re.compile(
    r"\b(play chess|play this game|chess\.com|lichess|next move|best move|make a move|"
    r"castle(?: kingside| queenside)?|checkmate|"
    r"(?:knight|bishop|rook|queen|king|pawn)\s+(?:to|takes|x)\s+[a-h][1-8]|"
    r"start (?:a )?new (?:chess )?game)\b",
    re.IGNORECASE,
)

_SELF_PLAY_RE = re.compile(
    r"\b(play chess and win|play this game|play the whole game|play for me|auto ?play chess|keep playing)\b",
    re.IGNORECASE,
)

_NEW_GAME_RE = re.compile(r"\b(new game|start (?:a )?new (?:chess )?game|rematch|play again)\b", re.IGNORECASE)


def is_chess_command(goal: str) -> bool:
    return bool(_CHESS_CMD_RE.search(goal or ""))


def is_self_play_command(goal: str) -> bool:
    return bool(_SELF_PLAY_RE.search(goal or ""))


def is_new_game_command(goal: str) -> bool:
    return bool(_NEW_GAME_RE.search(goal or ""))


def parse_named_move(text: str, board: chess.Board) -> chess.Move | None:
    """Parse SAN, UCI, or spoken moves ('knight to f3', 'castle queenside', 'e4') against legal moves."""
    t = (text or "").strip().lower()
    if not t:
        return None

    # Castling
    if "castle" in t or "o-o" in t or "0-0" in t:
        want_queen = bool(re.search(r"\b(queen(?:side)?|long)\b|o-o-o|0-0-0", t))
        want_king = bool(re.search(r"\b(king(?:side)?|short)\b", t)) or bool(re.search(r"(?<![o0-])(?:o-o|0-0)(?![o0-])", t))
        if want_queen:
            for m in board.legal_moves:
                if board.is_castling(m) and chess.square_file(m.to_square) == 2:
                    return m
            return None
        if want_king:
            for m in board.legal_moves:
                if board.is_castling(m) and chess.square_file(m.to_square) == 6:
                    return m
            return None
        # Generic "castle" without side specified: prefer kingside, else queenside
        for m in board.legal_moves:
            if board.is_castling(m) and chess.square_file(m.to_square) == 6:
                return m
        for m in board.legal_moves:
            if board.is_castling(m) and chess.square_file(m.to_square) == 2:
                return m
        return None

    # Spoken piece + target square ("knight to f3", "queen takes d5") — check BEFORE bare square regex!
    m_spoken = re.search(r"\b(knight|horse|bishop|rook|queen|king|pawn)\s+(?:to|takes|on|x|captures)\s+([a-h][1-8])\b", t)
    if m_spoken:
        ptype = _PIECE_WORDS[m_spoken.group(1)]
        target_sq = chess.parse_square(m_spoken.group(2))
        matches = [
            mv for mv in board.legal_moves
            if mv.to_square == target_sq and (p := board.piece_at(mv.from_square)) and p.piece_type == ptype
        ]
        # If the user explicitly named a piece, NEVER fall through and move a different piece!
        return matches[0] if matches else None

    # Direct SAN / UCI match inside text (including 5-char UCI promotion like e7e8q)
    for tok in re.findall(r"\b(?:[a-h][1-8][a-h][1-8][nbrq]?|[NBRQK]?[a-h]?[1-8]?x?[a-h][1-8](?:=[NBRQ])?[+#]?|O-O-O|O-O)\b", text, re.IGNORECASE):
        if len(tok) in (4, 5) and tok[0].lower() in "abcdefgh" and tok[1] in "12345678" and tok[2].lower() in "abcdefgh" and tok[3] in "12345678":
            try:
                m = chess.Move.from_uci(tok.lower())
                if m in board.legal_moves:
                    return m
            except Exception:
                pass
        for cand in (tok, tok[0].upper() + tok[1:] if tok else tok):
            try:
                m = board.parse_san(cand)
                if m in board.legal_moves:
                    return m
            except Exception:
                continue

    # Simple destination square ("move to e4", "play e4")
    m_sq = re.search(r"\b(?:move|play|go|push)?\s*(?:to\s+)?([a-h][1-8])\b", t)
    if m_sq:
        target_sq = chess.parse_square(m_sq.group(1))
        pawn_moves = [mv for mv in board.legal_moves if mv.to_square == target_sq and (p := board.piece_at(mv.from_square)) and p.piece_type == chess.PAWN]
        if len(pawn_moves) == 1:
            return pawn_moves[0]
        any_moves = [mv for mv in board.legal_moves if mv.to_square == target_sq]
        if len(any_moves) == 1:
            return any_moves[0]

    return None


# --- Move list reconstruction & square mapping ---

_SAN_TOKEN_RE = re.compile(r"^(?:O-O-O|O-O|[NBRQK]?[a-h]?[1-8]?x?[a-h][1-8](?:=[NBRQ])?[+#]?)$")


def reconstruct_board_from_moves(tokens: list[str]) -> tuple[chess.Board, int]:
    """Rebuild a chess.Board from raw SAN tokens extracted from a game's move list."""
    board = chess.Board()
    played = 0
    for raw in tokens:
        t = raw.strip().replace("0-0-0", "O-O-O").replace("0-0", "O-O")
        t = re.sub(r"^\d+\.+\s*", "", t).strip()
        if not t or not _SAN_TOKEN_RE.match(t):
            continue
        try:
            mv = board.parse_san(t)
            board.push(mv)
            played += 1
        except Exception:
            break
    return board, played


def extract_san_tokens_from_uia(elements: list[dict[str, Any]]) -> list[str]:
    """Pull sequential SAN move tokens from UI Automation elements (chess.com/lichess move lists)."""
    tokens: list[str] = []
    for e in elements:
        name = str(e.get("name", "")).strip()
        if not name or len(name) > 12:
            continue
        cleaned = re.sub(r"^\d+\.+\s*", "", name).strip()
        if _SAN_TOKEN_RE.match(cleaned.replace("0-0-0", "O-O-O").replace("0-0", "O-O")):
            tokens.append(cleaned)
    return tokens


def square_to_screen(square: chess.Square, board_bbox: tuple[int, int, int, int], orientation: str = "white") -> tuple[int, int]:
    """Map a python-chess square to its center (x, y) pixel coordinate inside board_bbox."""
    left, top, right, bottom = board_bbox
    sq_w = (right - left) / 8.0
    sq_h = (bottom - top) / 8.0
    file_idx = chess.square_file(square)  # 0=a .. 7=h
    rank_idx = chess.square_rank(square)  # 0=1 .. 7=8

    if orientation.lower() == "black":
        col = 7 - file_idx
        row = rank_idx
    else:
        col = file_idx
        row = 7 - rank_idx

    return int(round(left + (col + 0.5) * sq_w)), int(round(top + (row + 0.5) * sq_h))


def board_region_hash(board_bbox: tuple[int, int, int, int], shot: dict[str, Any]) -> str:
    """Compute a fast downscaled hash of the chess board area to detect board state changes."""
    import base64

    img = Image.open(io.BytesIO(base64.b64decode(shot["b64_jpeg"]))).convert("L")
    scale = float(shot.get("scale", 1.0)) or 1.0
    l = max(0, int((board_bbox[0] - shot["screen_left"]) * scale))
    t = max(0, int((board_bbox[1] - shot["screen_top"]) * scale))
    r = min(img.width, int((board_bbox[2] - shot["screen_left"]) * scale))
    b = min(img.height, int((board_bbox[3] - shot["screen_top"]) * scale))
    if r <= l or b <= t:
        return ""
    crop = img.crop((l, t, r, b)).resize((24, 24), Image.Resampling.BILINEAR)
    arr = np.asarray(crop, dtype=np.int16) // 16
    return hashlib.blake2b(arr.tobytes(), digest_size=12).hexdigest()


def detect_board_with_vision(settings: Settings, shot: dict[str, Any]) -> dict[str, Any] | None:
    """Ask the configured vision AI to locate the chess board, orientation, side to move, and FEN/moves."""
    prompt = (
        f"Locate the chess board in this {shot['width']}x{shot['height']} screenshot.\n"
        "Return EXACTLY ONE JSON object:\n"
        '{"found":true,"x1":100,"y1":100,"x2":600,"y2":600,"orientation":"white","side_to_move":"white",'
        '"fen":"rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1","moves":["e4","e5"]}\n'
        "- x1,y1,x2,y2: tight bounding box of the 8x8 playing grid in screenshot pixel coordinates.\n"
        '- orientation: "white" if rank 1 is at the bottom, "black" if rank 8 is at the bottom.\n'
        '- side_to_move: "white" or "black" (whose turn it is right now).\n'
        "- fen: exact FEN of the current position if you can read every piece, else empty string.\n"
        "- moves: list of SAN moves visible in the move list in order, else [].\n"
        'If there is no chess board visible, return {"found":false}.'
    )
    res = call_vision_model(settings, prompt_text=prompt, b64_jpeg=shot["b64_jpeg"], timeout=45.0)
    if not res or not res.get("found"):
        return None

    try:
        rx1, ry1 = float(res["x1"]), float(res["y1"])
        rx2, ry2 = float(res["x2"]), float(res["y2"])
    except (KeyError, TypeError, ValueError):
        return None

    x1, y1 = img_xy_to_screen(rx1, ry1, shot)
    x2, y2 = img_xy_to_screen(rx2, ry2, shot)
    if x2 - x1 < 120 or y2 - y1 < 120:
        return None

    orientation = "black" if str(res.get("orientation", "white")).lower().startswith("b") else "white"
    side_to_move = chess.BLACK if str(res.get("side_to_move", "white")).lower().startswith("b") else chess.WHITE

    board: chess.Board | None = None
    raw_moves = res.get("moves") or []
    if isinstance(raw_moves, list) and raw_moves:
        cand_board, played = reconstruct_board_from_moves([str(m) for m in raw_moves])
        if played > 0:
            board = cand_board

    if board is None:
        fen = str(res.get("fen", "")).strip()
        if fen:
            try:
                cand_board = chess.Board(fen)
                if cand_board.is_valid():
                    board = cand_board
            except Exception:
                pass

    if board is None:
        board = chess.Board()
        board.turn = side_to_move

    return {
        "bbox": (x1, y1, x2, y2),
        "orientation": orientation,
        "board": board,
        "our_color": chess.BLACK if orientation == "black" else chess.WHITE,
        "source": "moves" if raw_moves else "fen",
    }


def read_game_state(settings: Settings, shot: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Read current board state, combining vision bbox/orientation with UIA move-list reconstruction."""
    shot = shot or capture_screen(
        blocked_apps=settings.blocked_apps,
        shared_app=settings.shared_app,
        max_width=settings.screenshot_max_width,
        quality=settings.screenshot_quality,
    )
    info = detect_board_with_vision(settings, shot)
    if not info:
        return None

    # Refine board position from real UI Automation move list if exposed
    try:
        elems = read_ui_elements(max_elements=140, max_depth=9)
        uia_tokens = extract_san_tokens_from_uia(elems)
        if uia_tokens:
            uia_board, played = reconstruct_board_from_moves(uia_tokens)
            if played >= len(info["board"].move_stack):
                info["board"] = uia_board
                info["source"] = "uia_moves"
    except Exception:
        pass
    info["shot"] = shot
    return info
