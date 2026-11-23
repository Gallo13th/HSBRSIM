#!/usr/bin/env python
"""Print the Windows desktop/input-desktop facts used by the live driver."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hsbg.live.desktop import main

if __name__ == "__main__":
    raise SystemExit(main())
