"""Tessent Visualizer backend server and 13-pane interactive workspace assets.

Layer 5 package: presentation layer interfacing with shell, core, and agents.
"""

from __future__ import annotations

from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent / "static"

__all__ = ["STATIC_DIR"]
