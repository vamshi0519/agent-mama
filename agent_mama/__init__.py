"""Agent MAMA — Multi-Agent Model for Automated DFT.

Standalone, project-agnostic Design-for-Test (DFT) platform providing
Siemens Tessent-compatible Shell, Scan Insertion, ATPG, 4-state Simulation,
DFT IP Plugins, Visualizer, and Multi-Agent Automation.
"""

from __future__ import annotations

__app_name__ = "Agent MAMA"
__version__ = "0.1.0"

# Strict architectural dependency DAG (lower numeric layer -> higher only).
# Sibling packages at the same layer (e.g. dft / atpg / sim) must not import
# one another directly; shared state passes through core IR models.
PACKAGE_LAYERS: dict[str, int] = {
    "agent_mama": 0,
    "agent_mama.errors": 0,
    "agent_mama.logging_config": 0,
    "agent_mama.knowledge": 0,
    "agent_mama.core": 1,
    "agent_mama.dft": 2,
    "agent_mama.dft.plugins": 2,
    "agent_mama.atpg": 2,
    "agent_mama.sim": 2,
    "agent_mama.shell": 3,
    "agent_mama.agents": 4,
    "agent_mama.ui": 5,
    "agent_mama.cli": 5,
}

SUBPACKAGES: tuple[str, ...] = (
    "knowledge",
    "core",
    "dft",
    "dft.plugins",
    "atpg",
    "sim",
    "shell",
    "agents",
    "ui",
)

__all__ = [
    "PACKAGE_LAYERS",
    "SUBPACKAGES",
    "__app_name__",
    "__version__",
]
