# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification for Agent MAMA & Tessent CLI (Phase 84)."""

from pathlib import Path

ROOT = Path(SPECPATH).resolve()

DATAS = [
    (str(ROOT / "agent_mama" / "knowledge" / "commands_kb.json"), "agent_mama/knowledge"),
    (str(ROOT / "agent_mama" / "knowledge" / "drc_kb.json"), "agent_mama/knowledge"),
    (str(ROOT / "agent_mama" / "ui" / "static"), "agent_mama/ui/static"),
]

a_gui = Analysis(
    [str(ROOT / "agent_mama_main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=DATAS,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "test"],
    noarchive=False,
)
pyz_gui = PYZ(a_gui.pure)

exe_gui = EXE(
    pyz_gui,
    a_gui.scripts,
    [],
    exclude_binaries=True,
    name="AgentMAMA",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

coll = COLLECT(
    exe_gui,
    a_gui.binaries,
    a_gui.datas,
    strip=False,
    upx=False,
    name="AgentMAMA",
)
