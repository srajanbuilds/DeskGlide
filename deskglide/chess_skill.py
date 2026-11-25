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
