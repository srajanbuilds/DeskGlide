"""CLI & GUI entrypoint for DeskGlide."""

from __future__ import annotations

import argparse
import sys
import time

from deskglide import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="deskglide",
        description="DeskGlide — Free, open-source voice-controlled Windows desktop AI agent.",
    )
    parser.add_argument("--version", action="version", version=f"DeskGlide {__version__}")
