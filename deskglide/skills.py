"""Smart built-in skills: calculator fast-path, pre-click element verification, and app aliases."""

from __future__ import annotations

import ast
import operator
import re
from typing import Any

# Common Windows app & Settings aliases
APP_ALIASES: dict[str, str] = {
