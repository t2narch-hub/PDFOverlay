from __future__ import annotations

import os
import sys


def resource_path(rel_path: str) -> str:
    """Resolve asset path cleanly both in source tree and inside PyInstaller onefile bundle."""
    base = getattr(sys, "_MEIPASS", None)
    if base is None:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel_path)


def qss_url(rel_path: str) -> str:
    """Return forward-slash path suitable for Qt QSS url(...)."""
    return resource_path(rel_path).replace("\\", "/")
