#!/usr/bin/env python3
"""Entry point used by the plugin's .mcp.json."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from autoshop.mcp import main  # noqa: E402

main()
