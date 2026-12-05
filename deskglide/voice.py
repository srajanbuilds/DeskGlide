"""Voice pipeline: microphone recording (sounddevice), cloud/local Whisper STT, and Windows SAPI TTS."""

from __future__ import annotations

import base64
import io
import subprocess
import threading
import wave
from typing import Any

import numpy as np

from deskglide.config import PROVIDER_PRESETS, Settings, get_api_key
