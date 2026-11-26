#!/usr/bin/env python3
"""soda-runner entry point. See ``sodarun/client.py`` and ``sodarun/protocol.py``."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sodarun.client import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
