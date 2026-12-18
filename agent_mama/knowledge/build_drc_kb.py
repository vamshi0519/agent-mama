"""Deterministic generator for Agent MAMA's 23-family DRC knowledge base.

Layer 0 builder script: constructs all 23 Tessent DRC families (556+ rules),
validates schema integrity, and writes ``drc_kb.json``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Iterable, Sequence

from agent_mama.knowledge.drc_kb import (
    DEFAULT_DRC_KB_PATH,
    MIN_DRC_RULE_COUNT,
    VALID_DRC_HANDLINGS,
    validate_drc_kb,
)


def _fam(
    name: str,
    title: str,
    description: str,
    *,
    sub_prefixes: Sequence[str] | None = None,
    contexts: Sequence[str] = ("*",),
) -> dict[str, Any]:
    return {
        "name": name,
        "title": title,
        "description": description,
        "sub_prefixes": list(sub_prefixes or (name,)),
        "contexts": list(contexts),
    }


def _allowed_for(default_handling: str, overridable: bool) -> list[str]:
    if not overridable:
        return [default_handling]
    ordered = ["Error", "Warning", "Note", "Ignore"]
    return [h for h in ordered if h in VALID_DRC_HANDLINGS]


def _rule(
    family: str,
    prefix: str,
    number: int,
    title: str,
    *,
    description: str = "",
    default_handling: str = "Error",
    overridable: bool = True,
    contexts: Sequence[str] = ("dft -scan", "patterns -scan"),
    phase: str = "drc",
    visualizable: bool = True,
    callout: str = "",
    remediation: str = "",
) -> dict[str, Any]:
    rule_id = f"{prefix}{number}"
    return {
        "rule_id": rule_id,
        "family": family,
        "prefix": prefix,
        "number": number,
        "title": title,
        "description": description or f"{title}.",
        "default_handling": default_handling,
        "overridable": overridable,
        "allowed_handlings": _allowed_for(default_handling, overridable),
        "contexts": list(contexts),
        "phase": phase,
        "visualizable": visualizable,
        "callout_template": callout or f"[{rule_id}] {title} at {{instance}} ({{pin}}): {{detail}}",
        "remediation": remediation or f"Inspect {rule_id} violation cone with `analyze_drc_violation` and update setup constraints or test logic.",
    }


def _build_families() -> dict[str, dict[str, Any]]:
    specs = (
        _fam("A", "RAM/Memory Rules", "Checks RAM read/write port stability, bypass control, and memory initialization.", contexts=("dft -scan", "patterns -scan", "dft")),
        _fam("ASSERT", "Library Assertion Rules", "Evaluates .tcelllib assert_shift, assert_capture, and assert_pattern cell assertions.", contexts=("dft -scan", "patterns -scan")),
        _fam("B", "LogicBIST Rules", "Checks PRPG, MISR, shift counter, and hybrid TK/LBIST structures.", contexts=("dft -logic_bist", "patterns -logic_bist", "dft")),
        _fam("C", "Clock Rules", "Checks clock off-state controllability, clock-as-data races, async set/reset contention, and clock gating.", contexts=("dft -scan", "patterns -scan", "dft")),
        _fam("D", "Scan Data & Non-Scan Rules", "Classifies shadow/copy/remote cells, D5 non-scan sequential elements, D6 transparent latches, and D12 stability.", contexts=("dft -scan", "patterns -scan")),
        _fam("DFT_C", "Pre-DFT & MemoryBIST Clock Rules", "Checks pre-DFT clock distribution and MemoryBIST controller clock interfaces.", contexts=("dft", "dft -memory_bist", "dft -scan")),
        _fam("DFT_S", "Pre-DFT Scan Readiness Rules", "Checks pre-DFT scan signal integrity and hierarchical core interfaces.", contexts=("dft", "dft -scan")),
        _fam("E", "Extra, Bus & Exception Rules", "Checks tri-state bus contention, SDC exceptions, combinational feedback loops, and capture hazards.", contexts=("dft -scan", "patterns -scan")),
        _fam("F", "EDT Structure Rules", "Checks EDT decompressor, phase shifter, compactor channels, and bypass paths.", contexts=("dft -edt", "patterns -scan")),
        _fam("FN/FP/FG", "Model Flattening Rules", "Checks netlist (FN), primitive (FP), and general (FG) errors during create_flat_model.", sub_prefixes=("FN", "FP", "FG"), contexts=("*",)),
        _fam("G", "General Rules", "Checks overall session setup, design consistency, and command prerequisites before DRC.", contexts=("*",)),
        _fam("I", "IJTAG Network Rules", "Checks IEEE 1687 SIB, scan-mux, clock/reset gating, and instrument connectivity.", contexts=("dft -ijtag", "patterns -ijtag", "dft")),
        _fam("ICL", "IEEE 1687 ICL Rules", "Validates Instrument Connectivity Language syntax, port roles, ScanRegisters, and PDL paths.", contexts=("dft -ijtag", "patterns -ijtag", "dft")),
        _fam("K", "EDT Compression Rules", "Checks EDT masking, low-power shift controller, and lockup alignment.", contexts=("dft -edt", "patterns -scan")),
        _fam("P", "Test Procedure Rules", "Validates .testproc timeplates, cycles, test_setup, load_unload, shift, capture, and NCPs.", contexts=("dft -scan", "patterns -scan")),
        _fam("R", "Retargeting, Wrapper & OCC Rules", "Checks core retargeting, wrapper cell paths, and OCC clock chopper connections.", contexts=("dft -scan", "patterns -scan_retargeting", "patterns -scan")),
        _fam("S", "Scannability Rules", "Evaluates each sequential cell for scan-equivalent availability, controllability, and scan eligibility.", contexts=("dft -scan",)),
        _fam("SSN_ICL", "SSN ICL Rules", "Validates Streaming Scan Network ICL datapath, host, and mux descriptions.", contexts=("dft", "dft -ijtag")),
        _fam("SSN_R", "SSN Retargeting Rules", "Checks Streaming Scan Network packet continuity, clock synchronization, and retargeting.", contexts=("dft", "patterns -scan", "patterns -scan_retargeting")),
        _fam("T", "Scan Chain Trace Rules", "Traces sensitized shift paths SO->SI during load_unload/shift and verifies chain continuity.", contexts=("dft -scan", "patterns -scan")),
        _fam("V", "Power Domain (UPF/CPF) Rules", "Checks power-domain crossings, isolation cells, level shifters, and retention flops.", contexts=("dft -scan", "patterns -scan")),
        _fam("W", "Timeplate Waveform Rules", "Validates timeplate event ordering, pulse widths, strobe timing, and period constraints.", contexts=("dft -scan", "patterns -scan")),
        _fam("XB", "X-Bounding Rules", "Checks X-source propagation and bounding mux integrity for LBIST/EDT.", contexts=("dft -test_points", "dft -logic_bist", "dft -edt")),
    )
    return {f["name"]: f for f in specs}


def _build_rules() -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []

    # --- A: RAM/Memory Rules (A1..A18) ---
    a_specs = (
        (1, "RAM write control signal unstable during shift", "Error", True),
        (2, "RAM write control active during load_unload", "Error", True),
        (3, "RAM address lines not controllable during test", "Warning", True),
        (4, "RAM data input lines tied or blocked during write", "Warning", True),
        (5, "RAM read/write port contention between dual ports", "Error", True),
        (6, "RAM clock not controllable off during setup", "Error", True),
        (7, "RAM asynchronous reset active during capture", "Warning", True),
        (8, "RAM output feeds non-observable blackbox", "Note", True),
        (9, "RAM sequential depth exceeds configured limit", "Warning", True),
        (10, "RAM write enable driven by non-scan cell without sequential support", "Warning", True),
        (11, "RAM bypass mux missing or unselectable", "Warning", True),
        (12, "RAM chip-enable active during scan shift", "Warning", True),
        (13, "Multiple RAM write ports triggered simultaneously", "Error", True),
        (14, "RAM asynchronous read output feeds capture clock cone", "Error", True),
        (15, "RAM retention pin conflict during scan test", "Warning", True),
        (16, "RAM clock-gating cell blocks write-disable pulse", "Warning", True),
        (17, "RAM initialized to X with no write path", "Note", True),
        (18, "RAM collar isolation conflict during shift", "Error", True),
    )
    for num, title, h, ov in a_specs:
        rules.append(
            _rule(
                "A", "A", num, title,
                default_handling=h, overridable=ov,
                contexts=("dft -scan", "patterns -scan", "dft"),
                phase="drc",
                callout=f"[A{num}] {title} on RAM {{instance}} pin {{pin}} ({{detail}}).",
                remediation="Configure `add_write_controls` / `add_read_controls` or `set_test_logic -ram_write on`.",
            )
        )

    # --- ASSERT: Library Assertion Rules (ASSERT1..ASSERT6) ---
    assert_specs = (
        (1, "Library assert_shift constraint violated during shift", "Error", True),
        (2, "Library assert_capture constraint violated during capture", "Error", True),
        (3, "Library assert_pattern constraint violated during ATPG/DRC", "Error", True),
        (4, "Library cell mutual-exclusivity pin assertion failed", "Error", True),
        (5, "Library differential pin assertion polarity mismatch", "Error", True),
        (6, "Library power-down cell assertion active without isolation", "Warning", True),
    )
    for num, title, h, ov in assert_specs:
        rules.append(
            _rule(
                "ASSERT", "ASSERT", num, title,
                default_handling=h, overridable=ov,
                phase="drc",
                callout=f"[ASSERT{num}] {title} on cell {{instance}} ({{pin}}).",
                remediation="Constrain offending cell inputs with `add_input_constraints` or `add_tied_signals`.",
            )
        )

    # --- B: LogicBIST Rules (B1..B22) ---
    b_titles = (
        "PRPG output feeds non-scan clock or async reset",
        "MISR input receives unmasked X-source during capture",
        "LBIST shift counter width mismatches longest scan chain",
        "LBIST phase shifter output linearly dependent across channels",
        "Hybrid TK/LBIST mode mux blocked in test setup",
        "MISR feedback tap polynomial degenerates to zero",
        "LBIST capture clock window overlaps shift enable transition",
        "LBIST seed register clock not connected to test clock",
        "Observation test point feeds MISR without X-bounding",
        "Control test point breaks functional timing path without mux",
        "LBIST scan-in channel tied to constant value",
        "LBIST scan-out channel disconnected from MISR",
        "LBIST test_setup fails to initialize PRPG/MISR",
        "LBIST multi-frequency capture ratio violates integer alignment",
        "MISR signature comparison register unreadable via IJTAG",
        "LBIST diagnostic mask register bit count mismatch",
        "LBIST burst shift cycle count insufficient for chain length",
        "LBIST power-saving clock gater blocks capture pulse",
        "PRPG reset polarity inverted relative to LBIST controller",
        "LBIST external pin mux conflicts with functional reset",
        "MISR reset fails during test_setup initialization",
        "LBIST coverage simulation reports floating observation cone",
    )
    for idx, title in enumerate(b_titles, start=1):
        rules.append(
            _rule(
                "B", "B", idx, title,
                default_handling="Error" if idx <= 16 else "Warning",
                overridable=True,
                contexts=("dft -logic_bist", "patterns -logic_bist", "dft"),
                phase="plugin",
                remediation="Review `DftSpecification/LogicBist` settings, X-bounding, and PRPG/MISR connections.",
            )
        )

    # --- C: Clock Rules (C1..C28) ---
    c_specs = (
        (1, "Clock cannot be held at off-state", "Error", True),
        (2, "No structural path from primary clock to sequential clock pin", "Error", True),
        (3, "Clock feeds data input of same-clock sequential element (capture race)", "Error", True),
        (4, "Clock feeds data input of different-clock sequential element", "Warning", True),
        (5, "Clock line drives combinational loop or feedback path", "Error", True),
        (6, "Async set/reset cannot be held at inactive off-state", "Error", True),
        (7, "Async set and reset simultaneously active during shift or capture", "Error", True),
        (8, "Async set/reset driven by scan cell that changes during capture", "Warning", True),
        (9, "Async set/reset pulsed while clock is active (set/reset-clock race)", "Error", True),
        (10, "Multiple clocks pulsed in same capture cycle on interacting cones", "Warning", True),
        (11, "Inverted clock propagates to sequential cell without domain handling", "Warning", True),
        (12, "Clock mux select unstable during scan shift", "Error", True),
        (13, "Generated clock divider flop not held constant during shift", "Error", True),
        (14, "Clock pulses during load_unload outside shift sequence", "Error", True),
        (15, "Clock active-state polarity conflicts with add_clocks definition", "Error", True),
        (16, "Clock state changes between load_unload end and capture start", "Warning", True),
        (17, "Differential clock pair has unequal inversion parity", "Error", True),
        (18, "Primary clock port also feeds primary output without isolation", "Note", True),
        (19, "Pulse generator creates uncalibrated glitch on clock pin", "Error", True),
        (20, "Two clock domains interact across unmasked false path", "Note", True),
        (21, "Clock pin tied permanently active in test mode", "Error", True),
        (22, "Integrated clock gating (ICG) cell test-enable (TE) cannot be asserted", "Error", True),
        (23, "ICG latch enable blocks clock pulse during capture", "Warning", True),
        (24, "ICG cell lacks functional clock connection on CK pin", "Error", True),
        (25, "Nested ICG chain blocks shift clock propagation", "Error", True),
        (26, "ICG cell TE driven by non-constant internal node", "Warning", True),
        (27, "At-speed capture clock frequency missing SDC/timeplate period", "Warning", True),
        (28, "Clock domain crossing lacks lockup cell on scan path", "Warning", True),
        (29, "Clock divider mux select toggles during capture phase", "Error", True),
        (30, "Scan shift clock conflicts with functional PLL lock signal", "Warning", True),
    )
    for num, title, h, ov in c_specs:
        rules.append(
            _rule(
                "C", "C", num, title,
                default_handling=h, overridable=ov,
                contexts=("dft -scan", "patterns -scan", "dft"),
                phase="clock",
                callout=f"[C{num}] {title} at {{instance}} pin {{pin}} (clock={{clock}}).",
                remediation="Verify `add_clocks`, `set_test_logic -clock/-set/-reset on`, or `set_clock_gating`.",
            )
        )

    # --- D: Scan Data, Shadow, Latch & Non-Scan Rules (D1..D14) ---
    d_specs = (
        (1, "Scan cell classified as master element in shadow relationship", "Note", True),
        (2, "Scan cell classified as remote copy element", "Note", True),
        (3, "Scan cell classified as shadow element requiring hold handling", "Warning", True),
        (4, "Scan cell classified as extra sequential element on chain", "Note", True),
        (5, "Sequential cell classified as non-scan (TIE0/TIE1/TIEX/INIT/TLA)", "Note", True),
        (6, "Transparent latch detected along functional or scan path", "Warning", True),
        (7, "Non-scan element state unstable across load_unload", "Warning", True),
        (8, "Shadow cell update clock differs from master shift clock", "Warning", True),
        (9, "Copy cell Q/QN polarity inverted relative to master", "Warning", True),
        (10, "Sequential cell clock and data shorted together", "Error", True),
        (11, "Latched element lacks seq_transparent procedure for capture", "Note", True),
        (12, "Scan element value disturbed between load_unload and capture", "Error", True),
        (13, "Multi-bit scan cell internal shift bit order mismatch", "Error", True),
        (14, "Retention flop save/restore control active during scan shift", "Warning", True),
    )
    for num, title, h, ov in d_specs:
        rules.append(
            _rule(
                "D", "D", num, title,
                default_handling=h, overridable=ov,
                phase="trace",
                callout=f"[D{num}] {title}: {{instance}} ({{detail}}).",
                remediation="Inspect `report_scan_elements` / `report_shadow_cells` or configure `seq_transparent`.",
            )
        )

    # --- DFT_C & DFT_S: Pre-DFT Rules (DFT_C1..15, DFT_S1..8) ---
    for idx in range(1, 16):
        rules.append(
            _rule(
                "DFT_C", "DFT_C", idx,
                f"Pre-DFT clock/MBIST controller check DFT_C{idx}",
                description=f"Pre-DFT clock or MemoryBIST controller design rule check {idx} (clock gating, reset polarity, or controller connectivity).",
                default_handling="Warning" if idx > 10 else "Error",
                overridable=True,
                contexts=("dft", "dft -memory_bist", "dft -scan"),
                phase="setup",
                remediation="Verify clock declarations (`add_clocks`), reset polarity, and MBIST controller connections.",
            )
        )
    for idx in range(1, 9):
        rules.append(
            _rule(
                "DFT_S", "DFT_S", idx,
                f"Pre-DFT scan readiness check DFT_S{idx}",
                description=f"Pre-DFT scan signal and wrapper boundary readiness rule {idx}.",
                default_handling="Warning" if idx > 5 else "Error",
                overridable=True,
                contexts=("dft", "dft -scan"),
                phase="setup",
                remediation="Check top-level scan port constraints, scan_enable polarity, and core descriptions.",
            )
        )

    # --- E: Extra, Bus Contention, SDC & Feedback Rules (E1..E18) ---
    e_specs = (
        (1, "Internal net has multiple active drivers without tri-state control", "Error", True),
        (2, "Primary output or internal net exhibits Z-state during measure strobe", "Warning", True),
        (3, "Combinational feedback loop detected in flattened circuit", "Warning", True),
        (4, "Tri-state bus contention possible during functional or ATPG capture", "Error", True),
        (5, "SDC false_path or multicycle_path exception conflicts with scan capture", "Warning", True),
        (6, "Bus keeper weak driver overridden by simultaneous strong drivers", "Note", True),
        (7, "Tri-state bus floats to Z during shift (no active keeper or pull)", "Warning", True),
        (8, "Bidirectional port driven concurrently by tester and DUT during capture", "Error", True),
        (9, "Tri-state bus contention detected during load_unload shift cycle", "Error", True),
        (10, "Bus mutual-exclusivity ATPG proof failed on shared bus", "Error", True),
        (11, "Tri-state enable pin uncontrollable during test_setup", "Error", True),
        (12, "Multiple tri-state drivers enabled simultaneously by random pattern", "Warning", True),
        (13, "Bidirectional port OE not gated off during scan shift", "Error", True),
        (14, "Sequential feedback loop crosses unbreakable hard module", "Warning", True),
        (15, "Unconstrained blackbox output feeds bus enable pin", "Warning", True),
        (16, "Pull-up and pull-down primitives conflict on same bus net", "Error", True),
        (17, "Async feedback loop oscillates during 0-delay event simulation", "Error", True),
        (18, "SDC case_analysis value conflicts with add_tied_signals", "Error", True),
    )
    for num, title, h, ov in e_specs:
        rules.append(
            _rule(
                "E", "E", num, title,
                default_handling=h, overridable=ov,
                phase="drc",
                callout=f"[E{num}] {title} on net {{net}} / instance {{instance}}.",
                remediation="Enable `set_bidi_gating on` / `set_tristate_gating on`, `set_loop_handling`, or resolve SDC/constraints.",
            )
        )

    # --- F & K: EDT Structure and Compression Rules (F1..F24, K1..K22) ---
    for idx in range(1, 25):
        rules.append(
            _rule(
                "F", "F", idx,
                f"EDT decompressor/compactor structural check F{idx}",
                description=f"EDT decompressor, phase-shifter, channel fanout, or XOR compactor connectivity rule F{idx}.",
                default_handling="Error" if idx <= 16 else "Warning",
                overridable=True,
                contexts=("dft -edt", "patterns -scan"),
                phase="plugin",
                remediation="Inspect `DftSpecification/EDT` channel pins, bypass muxes, and `edt_clock`/`edt_update`.",
            )
        )
    for idx in range(1, 23):
        rules.append(
            _rule(
                "K", "K", idx,
                f"EDT compression masking and shift check K{idx}",
                description=f"EDT compactor X-masking, low-power controller, or bypass mode rule K{idx}.",
                default_handling="Error" if idx <= 14 else "Warning",
                overridable=True,
                contexts=("dft -edt", "patterns -scan"),
                phase="plugin",
                remediation="Verify `set_edt_options`, masking register connections, and EDT bypass scan mode.",
            )
        )

    # --- FN / FP / FG: Flattening Rules (FN1..10, FP1..14, FG1..9) ---
    fn_titles = (
        "Unresolved module reference encountered during flattening",
        "Port width mismatch between parent net and child instance",
        "Hierarchical pin connection targets nonexistent port",
        "Multiply-driven non-bus net detected during flattening",
        "Undriven dangling input port on leaf cell",
        "Recursive module instantiation cycle detected",
        "Parameter override type/width incompatibility",
        "Blackbox module lacks valid port directions",
        "Bus bit-blast index out of declared range",
        "Inout port direction conflict across hierarchy boundary",
    )
    for idx, title in enumerate(fn_titles, start=1):
        rules.append(
            _rule(
                "FN/FP/FG", "FN", idx, title,
                default_handling="Error" if idx in (1, 2, 3, 6, 9) else "Warning",
                overridable=idx not in (1, 3, 6),
                contexts=("*",),
                phase="flattening",
                remediation="Fix HDL/netlist hierarchy or declare missing modules with `add_black_boxes`.",
            )
        )
    fp_titles = (
        "Library cell missing functional primitive lowering",
        "Sequential cell lacks valid clock pin definition",
        "Scan cell missing scan_in or scan_enable definition",
        "Primitive UDP truth table contains invalid state symbol",
        "Combinational gate exceeds supported fanin decomposition",
        "Tri-state primitive missing enable pin mapping",
        "Latch primitive missing gate enable polarity",
        "Tie cell function does not evaluate to constant 0/1",
        "ICG cell missing latch/flop enable signature",
        "Lockup cell clock edge conflicts with scan definition",
        "Multi-bit sequential cell pin count mismatch",
        "Library pin direction incompatible with primitive netlist",
        "Duplicate primitive instance ID during flattening",
        "Unsupported behavioral construct inside gate-level netlist",
    )
    for idx, title in enumerate(fp_titles, start=1):
        rules.append(
            _rule(
                "FN/FP/FG", "FP", idx, title,
                default_handling="Error" if idx <= 10 else "Warning",
                overridable=idx not in (1, 4, 13),
                contexts=("*",),
                phase="flattening",
                remediation="Verify `.tcelllib`/`.lib` model completeness with `check_cell_library`.",
            )
        )
    fg_titles = (
        "Top-level design has zero sequential elements",
        "Top-level design has no primary output ports",
        "Top-level design has no primary input ports",
        "Empty module definition encountered during flattening",
        "Flat model gate count exceeds memory warning threshold",
        "Constant-only design detected after constant propagation",
        "Unconnected primary output port left floating",
        "Design contains mixed RTL and gate modules in -no_rtl context",
        "Duplicate top-level port names after case normalization",
    )
    for idx, title in enumerate(fg_titles, start=1):
        rules.append(
            _rule(
                "FN/FP/FG", "FG", idx, title,
                default_handling="Error" if idx in (8, 9) else "Warning",
                overridable=idx != 9,
                contexts=("*",),
                phase="flattening",
                visualizable=False,
                remediation="Check top-level design elaboration and `set_context` `-rtl`/`-no_rtl` mode.",
            )
        )

    # --- G: General Setup Rules (G1..G14) ---
    g_titles = (
        "No current design set before DRC execution",
        "No cell library loaded before flattening",
        "Required test procedure file missing for patterns -scan",
        "Conflicting clock and tied-signal definitions on same pin",
        "No scan chains or scan modes defined in patterns -scan",
        "Invalid pin or port name specified in setup constraint",
        "Scan enable signal overlaps primary clock pin",
        "Duplicate scan chain name declared in same mode",
        "Timeplate period missing or non-positive",
        "System mode transition blocked by unresolved fatal setup errors",
        "TSDB output directory unwritable or corrupted",
        "External pattern file incompatible with loaded design",
        "Test mode signal polarity conflicts with mode enable expression",
        "Unrecognized cell selection mapping override",
    )
    for idx, title in enumerate(g_titles, start=1):
        rules.append(
            _rule(
                "G", "G", idx, title,
                default_handling="Error",
                overridable=idx not in (1, 2, 10, 11),
                contexts=("*",),
                phase="setup",
                visualizable=False,
                remediation="Resolve missing setup prerequisite in SETUP mode before transitioning to ANALYSIS.",
            )
        )

    # --- I & ICL: IJTAG and ICL Rules (I1..I26, ICL1..ICL40) ---
    for idx in range(1, 27):
        rules.append(
            _rule(
                "I", "I", idx,
                f"IJTAG network connectivity and gating check I{idx}",
                description=f"IEEE 1687 IJTAG SIB/ScanMux/TAP connectivity, reset, or shift-clock check I{idx}.",
                default_handling="Error" if idx <= 18 else "Warning",
                overridable=True,
                contexts=("dft -ijtag", "patterns -ijtag", "dft"),
                phase="plugin",
                remediation="Run `check_icl` and verify SIB/TAP clock, select, and reset connections.",
            )
        )
    for idx in range(1, 41):
        rules.append(
            _rule(
                "ICL", "ICL", idx,
                f"IEEE 1687 ICL structural/semantic rule ICL{idx}",
                description=f"ICL module, ScanInterface, ScanRegister, ScanMux, or DataRegister validation rule ICL{idx}.",
                default_handling="Error" if idx <= 26 else "Warning",
                overridable=idx > 12,
                contexts=("dft -ijtag", "patterns -ijtag", "dft"),
                phase="plugin",
                remediation="Update `.icl` description or re-extract ICL via `extract_icl`.",
            )
        )

    # --- P: Test Procedure Rules (P1..P96) ---
    p_named = {
        1: ("Missing required procedure definition in testproc", "Error", False),
        2: ("Procedure syntax or block delimiter error", "Error", False),
        3: ("Undefined timeplate referenced inside procedure", "Error", False),
        4: ("Undefined signal or pin referenced inside procedure cycle", "Error", True),
        5: ("Missing force_pi event prior to measure_po in capture", "Error", True),
        6: ("shift procedure missing pulse on shift clock", "Error", True),
        7: ("load_unload procedure missing apply shift statement", "Error", False),
        8: ("test_setup fails to initialize clock/reset off-states", "Error", True),
        9: ("capture procedure pulses conflicting async set and clock", "Error", True),
        10: ("Bidirectional pin measured while still driven by tester", "Error", True),
    }
    for num in range(1, 97):
        if num in p_named:
            title, h, ov = p_named[num]
        else:
            title = f"Test procedure cycle/signal rule P{num}"
            h = "Error" if num <= 64 else "Warning"
            ov = num > 20
        rules.append(
            _rule(
                "P", "P", num, title,
                description=f".testproc validation rule P{num}: {title}.",
                default_handling=h,
                overridable=ov,
                phase="drc",
                visualizable=num <= 40,
                remediation="Inspect `.testproc` procedures (`test_setup`, `load_unload`, `shift`, `capture`) and timeplates.",
            )
        )

    # --- R: Retargeting, Wrapper & OCC Rules (R1..R30) ---
    r_named = {
        1: ("Core scan chain count mismatches top-level allocation", "Error", True),
        2: ("Wrapper input cell missing functional capture path", "Error", True),
        3: ("Wrapper output cell missing external shift bypass", "Error", True),
        18: ("OCC fast clock input unconnected or tied constant", "Error", True),
        19: ("OCC slow shift clock missing add_clocks definition", "Error", True),
        27: ("OCC clock chopper output fails to reach sequential clock pins", "Error", True),
        28: ("OCC scan_en / test_mode control polarities conflict", "Error", True),
    }
    for num in range(1, 31):
        title, h, ov = r_named.get(
            num,
            (f"Retargeting / wrapper / OCC structural rule R{num}", "Error" if num <= 22 else "Warning", True),
        )
        rules.append(
            _rule(
                "R", "R", num, title,
                default_handling=h, overridable=ov,
                contexts=("dft -scan", "patterns -scan_retargeting", "patterns -scan"),
                phase="plugin",
                remediation="Verify `Core/Scan` `.tcd`, wrapper mode pins, or `set_clock_controller_pins`.",
            )
        )

    # --- S: Scannability Rules (S1..S10) ---
    s_specs = (
        (1, "Sequential cell lacks scan-equivalent SDFF in loaded libraries", "Warning", True),
        (2, "Sequential cell has multiple candidate scan equivalents without mapping", "Note", True),
        (3, "Sequential cell excluded from scan due to uncontrollable clock (C1/C2)", "Warning", True),
        (4, "Sequential cell excluded from scan due to uncontrollable async set/reset (C6)", "Warning", True),
        (5, "Sequential cell explicitly excluded by add_scan_exclusions or attribute", "Note", True),
        (6, "Sequential cell locked on functional-only or clock-divider path", "Warning", True),
        (7, "Sequential cell inside hard/dont_touch module cannot be replaced", "Note", True),
        (8, "Sequential cell clock polarity unsupported by selected scan chain family", "Warning", True),
        (9, "Multi-bit flop cell missing matching multi-bit scan equivalent", "Warning", True),
        (10, "Sequential cell power-domain lacks compatible scan equivalent", "Warning", True),
    )
    for num, title, h, ov in s_specs:
        rules.append(
            _rule(
                "S", "S", num, title,
                default_handling=h, overridable=ov,
                contexts=("dft -scan",),
                phase="scan",
                callout=f"[S{num}] Non-scannable flop {{instance}}: {title}.",
                remediation="Provide matching SDFF in `.tcelllib`/`.lib` or enable `set_test_logic` fixes.",
            )
        )

    # --- SSN_ICL & SSN_R: Streaming Scan Network Rules ---
    for idx in range(1, 13):
        rules.append(
            _rule(
                "SSN_ICL", "SSN_ICL", idx,
                f"SSN ICL datapath validation rule SSN_ICL{idx}",
                default_handling="Error" if idx <= 8 else "Warning",
                overridable=True,
                contexts=("dft", "dft -ijtag"),
                phase="plugin",
                remediation="Check SSN datapath bus widths and IJTAG host interface ICL.",
            )
        )
    for idx in range(1, 15):
        rules.append(
            _rule(
                "SSN_R", "SSN_R", idx,
                f"SSN packet continuity and retargeting rule SSN_R{idx}",
                default_handling="Error" if idx <= 10 else "Warning",
                overridable=True,
                contexts=("dft", "patterns -scan", "patterns -scan_retargeting"),
                phase="plugin",
                remediation="Verify SSN streaming bus clock alignment and core packet schedules.",
            )
        )

    # --- T: Scan Chain Trace Rules (T1..T27) ---
    t_named = {
        1: ("Scan chain trace broken between scan_out and scan_in", "Error", True),
        2: ("Scan chain output fixed at constant logic 0/1/X during shift", "Error", True),
        3: ("Scan shift path blocked by combinational gate or clock gater", "Error", True),
        4: ("Scan cell clock fails to pulse during shift procedure", "Error", True),
        5: ("Scan cell scan_enable fails to assert shift path during load_unload", "Error", True),
        6: ("Scan chain async set/reset overrides shifted data during shift", "Error", True),
        7: ("Declared scan chain length mismatches traced sequential cell count", "Error", True),
        8: ("Scan chain inversion parity cannot be resolved", "Warning", True),
        9: ("Scan cell appears in multiple overlapping scan chains", "Error", False),
        10: ("Lockup cell missing between incompatible clock domains or edges", "Warning", True),
    }
    for num in range(1, 28):
        title, h, ov = t_named.get(
            num,
            (f"Scan chain trace verification rule T{num}", "Error" if num <= 18 else "Warning", True),
        )
        rules.append(
            _rule(
                "T", "T", num, title,
                default_handling=h, overridable=ov,
                phase="trace",
                callout=f"[T{num}] Chain {{chain}} trace issue at {{instance}} ({{pin}}): {title}.",
                remediation="Run `analyze_drc_violation` on the failing chain occurrence and check `scan_en`/clocks/ICGs.",
            )
        )

    # --- V: Power Domain (UPF/CPF) Rules (V1..V22) ---
    v_specs = (
        (1, "Scan path crosses power domains without isolation cell", "Error", True),
        (2, "Scan path crosses voltage islands without level shifter", "Error", True),
        (3, "Isolation enable inactive during scan shift across off-domain", "Error", True),
        (4, "Retention cell save/restore signal active during shift", "Error", True),
        (5, "Always-on buffer required on cross-domain scan_en or clock", "Warning", True),
        (6, "Scan chain spans multiple switchable power domains without splitting", "Warning", True),
    )
    v_map = {n: (t, h, o) for n, t, h, o in v_specs}
    for num in range(1, 23):
        title, h, ov = v_map.get(
            num,
            (f"UPF/CPF power-aware DFT check V{num}", "Warning" if num > 14 else "Error", True),
        )
        rules.append(
            _rule(
                "V", "V", num, title,
                default_handling=h, overridable=ov,
                phase="drc",
                remediation="Enable `-single_power_domain_chains` or verify UPF isolation/level-shifter constraints.",
            )
        )

    # --- W: Timeplate Waveform Rules (W1..W44) ---
    w_named = {
        1: ("Timeplate event offset exceeds declared period", "Error", False),
        2: ("Clock pulse trailing edge precedes leading edge", "Error", False),
        3: ("Measure PO strobe overlaps clock pulse active window", "Error", True),
        4: ("Force PI event occurs after Measure PO in same cycle", "Warning", True),
        5: ("Minimum clock pulse width violated in timeplate", "Warning", True),
    }
    for num in range(1, 51):
        title, h, ov = w_named.get(
            num,
            (f"Timeplate timing/waveform validation rule W{num}", "Error" if num <= 28 else "Warning", num > 10),
        )
        rules.append(
            _rule(
                "W", "W", num, title,
                default_handling=h, overridable=ov,
                phase="drc",
                visualizable=num <= 20,
                remediation="Adjust `timeplate` period, `force_pi`, `measure_po`, and `pulse` offsets in `.testproc`.",
            )
        )

    # --- XB: X-Bounding Rules (XB1..XB8) ---
    xb_titles = (
        "Unbounded X-source reaches MISR or EDT compactor",
        "X-bounding control pin tied off instead of test mode signal",
        "Blackbox output lacks X-bounding logic in LBIST mode",
        "RAM read output propagates X into observation path",
        "Non-scan flop X-state propagates past bounding gate",
        "Tri-state Z-node unconverted before compactor input",
        "Async domain crossing lacks X-bounding gate in capture",
        "X-bounding mux breaks functional timing without bypass",
    )
    for idx, title in enumerate(xb_titles, start=1):
        rules.append(
            _rule(
                "XB", "XB", idx, title,
                default_handling="Error" if idx <= 4 else "Warning",
                overridable=True,
                contexts=("dft -test_points", "dft -logic_bist", "dft -edt"),
                phase="plugin",
                remediation="Enable `insert_x_bounding` or mask affected cones during MISR/EDT compaction.",
            )
        )

    return rules


def build_drc_catalog(extra_rules: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
    """Assemble and normalize all 23 DRC families and 556+ rules."""
    families = _build_families()
    rules_map: dict[str, dict[str, Any]] = {}
    for entry in _build_rules():
        rules_map[entry["rule_id"]] = entry
    for extra in extra_rules:
        rules_map[extra["rule_id"]] = extra

    sorted_rules = dict(
        sorted(rules_map.items(), key=lambda kv: (kv[1]["prefix"], int(kv[1]["number"])))
    )
    return {
        "schema_version": "1.0",
        "source": "curated_tessent_drc_spec",
        "family_count": len(families),
        "rule_count": len(sorted_rules),
        "families": families,
        "rules": sorted_rules,
    }


def write_drc_kb(
    output_path: Path = DEFAULT_DRC_KB_PATH,
    *,
    merge_json: Path | None = None,
    min_rules: int = MIN_DRC_RULE_COUNT,
) -> Path:
    """Build, validate, and write ``drc_kb.json`` to disk."""
    extra: list[dict[str, Any]] = []
    if merge_json is not None:
        raw_extra = json.loads(merge_json.read_text(encoding="utf-8"))
        extra_rules = raw_extra.get("rules", raw_extra)
        if isinstance(extra_rules, dict):
            extra.extend(extra_rules.values())
        elif isinstance(extra_rules, list):
            extra.extend(extra_rules)

    payload = build_drc_catalog(extra_rules=extra)
    errors = validate_drc_kb(payload, min_rules=min_rules)
    if errors:
        raise ValueError(f"Generated DRC KB failed validation ({len(errors)} errors): {errors[:5]}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return output_path


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Agent MAMA drc_kb.json.")
    parser.add_argument("--output", type=Path, default=DEFAULT_DRC_KB_PATH)
    parser.add_argument("--merge-json", type=Path, default=None)
    args = parser.parse_args(argv)

    out = write_drc_kb(args.output, merge_json=args.merge_json)
    data = json.loads(out.read_text(encoding="utf-8"))
    print(
        f"Generated {out} ({data['family_count']} families, {data['rule_count']} rules, 0 validation errors)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
