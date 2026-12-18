"""Native 4-state event-driven simulator, SDF timing, VCD writer, and mismatch debug.

Layer 2 package: may import Layer 0 and core IR only; must not import sibling
Layer 2 engines (dft, atpg) or higher layers (shell, agents, ui).
"""

from __future__ import annotations

__all__: list[str] = []
