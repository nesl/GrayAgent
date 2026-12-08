"""Tiny shared CLI helper: `--help` / `-h` for entry points that take positional arguments or none."""
from __future__ import annotations

import sys


def maybe_help(doc: str | None) -> None:
    if any(a in ("-h", "--help") for a in sys.argv[1:]):
        print((doc or "").strip())
        sys.exit(0)
