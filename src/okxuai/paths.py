"""Dev vs frozen (PyInstaller) path helpers — same idea as okai."""
from __future__ import annotations

import sys
from pathlib import Path


def app_root() -> Path:
    """Writable root: project dir in dev, folder containing the .exe when frozen."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def resource_path(*parts: str) -> Path:
    """Bundled read-only resources (_MEIPASS) or project root."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS")) / Path(*parts)
    return app_root() / Path(*parts)
