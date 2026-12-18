"""Phase 45 / Milestone M057 verification tests.

Verifies Tri-State & Bidirectional Pin Gating (``set_bidi_gating``,
``set_tristate_gating``):
- Active-high (``OE``) and active-low (``OEN``) bidirectional ``INOUT`` OE gating
  with ``GEN_AND2``/``GEN_OR2``/``GEN_INV`` controlled by ``scan_en``, clearing
  ``E13`` and generating ``force <pin> Z`` in ``.testproc`` (``ProcFileDocument``).
- Multi-driver tri-state bus contention elimination in ``keep_first``,
  ``all_off -insert_keeper on``, and ``mutex`` modes (clearing ``E9``, ``E7``,
  ``E4``, ``E10``) (``Milestone M057``).
- ``add_bidi_pins``, ``report_bidi_gating``, ``get_tristate_cells``, and KB
  mode guardrails.
"""

from __future__ import annotations

import unittest

from agent_mama.core import (
    ApplyStmt,
    BitRef,
    CycleStmt,
    DesignAbstraction,
    DesignIR,
    ForceStmt,
    Instance,
    ModuleDef,
    Net,
    PinDirection,
    Port,
    ProcFileDocument,
    ProcedureSpec,
    PulseSpec,
    PulseStmt,
    TimeplateSpec,
    load_generic_stdcell_library,
    parse_liberty_text,
)
from agent_mama.errors import TessentModeError
from agent_mama.shell import TessentShellRuntime


_TRISTATE_EXTRA_LIB = """
library (phase45_tri) {
  cell (TBUF_N) {
    area : 1.8;
    pin (A) { direction : input; }
    pin (OEN) { direction : input; }
    pin (Y) { direction : output; function : "A"; three_state : "OEN"; }
  }
}
"""


def _build_bidi_design() -> DesignIR:
    top = ModuleDef(
        name="bidi_top",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port("clk", PinDirection.INPUT),
            "d_a": Port("d_a", PinDirection.INPUT),
            "d_b": Port("d_b", PinDirection.INPUT),
            "oe_a": Port("oe_a", PinDirection.INPUT),
            "oen_b": Port("oen_b", PinDirection.INPUT),
            "io_a": Port("io_a", PinDirection.INOUT),
            "io_b": Port("io_b", PinDirection.INOUT),
            "q_obs": Port("q_obs", PinDirection.OUTPUT),
        },
        nets={
            n: Net(n)
            for n in ("clk", "d_a", "d_b", "oe_a", "oen_b", "io_a", "io_b", "q_obs")
        },
    )
    top.instances = {
        "u_tbuf_a": Instance(
            name="u_tbuf_a",
            cell_or_module="GEN_TBUF",
            connections={
                "A": (BitRef(net_name="d_a"),),
                "OE": (BitRef(net_name="oe_a"),),
                "Y": (BitRef(net_name="io_a"),),
            },
        ),
        "u_tbuf_b": Instance(
            name="u_tbuf_b",
            cell_or_module="TBUF_N",
            connections={
                "A": (BitRef(net_name="d_b"),),
                "OEN": (BitRef(net_name="oen_b"),),
                "Y": (BitRef(net_name="io_b"),),
            },
        ),
        "u_ff_obs": Instance(
            name="u_ff_obs",
            cell_or_module="GEN_DFF",
            connections={
                "D": (BitRef(net_name="io_a"),),
                "CK": (BitRef(net_name="clk"),),
                "Q": (BitRef(net_name="q_obs"),),
            },
        ),
    }
    return DesignIR(top_module="bidi_top", modules={"bidi_top": top})


def _build_tristate_bus_design() -> DesignIR:
    top = ModuleDef(
        name="bus_top",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port("clk", PinDirection.INPUT),
            "d0": Port("d0", PinDirection.INPUT),
            "d1": Port("d1", PinDirection.INPUT),
            "oe0": Port("oe0", PinDirection.INPUT),
            "oe1": Port("oe1", PinDirection.INPUT),
            "bus_y": Port("bus_y", PinDirection.OUTPUT),
        },
        nets={n: Net(n) for n in ("clk", "d0", "d1", "oe0", "oe1", "bus_y")},
    )
    top.instances = {
        "u_drv0": Instance(
            name="u_drv0",
            cell_or_module="GEN_TBUF",
            connections={
                "A": (BitRef(net_name="d0"),),
                "OE": (BitRef(net_name="oe0"),),
                "Y": (BitRef(net_name="bus_y"),),
            },
        ),
        "u_drv1": Instance(
            name="u_drv1",
            cell_or_module="GEN_TBUF",
            connections={
                "A": (BitRef(net_name="d1"),),
                "OE": (BitRef(net_name="oe1"),),
                "Y": (BitRef(net_name="bus_y"),),
            },
        ),
    }
    return DesignIR(top_module="bus_top", modules={"bus_top": top})


def _attach_sample_procfile(rt: TessentShellRuntime) -> None:
    doc = ProcFileDocument()
    doc.timeplates["gen_tp"] = TimeplateSpec(
        name="gen_tp",
        period=100.0,
        force_pi=0.0,
        measure_po=40.0,
        pulses={"clk": PulseSpec(pin="clk", offset=45.0, width=10.0, off_state="0")},
    )
    doc.procedures["shift"] = ProcedureSpec(
        name="shift",
        timeplate_name="gen_tp",
        statements=[ForceStmt("scan_en", "1"), PulseStmt("clk"), CycleStmt()],
    )
    doc.procedures["load_unload"] = ProcedureSpec(
        name="load_unload",
        timeplate_name="gen_tp",
        statements=[ForceStmt("scan_en", "1"), ApplyStmt("shift", count=1)],
    )
    rt.procfile.document = doc


class Phase45BidiTristateTests(unittest.TestCase):
    """Verify bidirectional & tri-state OE gating, .testproc force Z, and M057."""

    def _new_runtime(self, design: DesignIR) -> TessentShellRuntime:
        rt = TessentShellRuntime()
        load_generic_stdcell_library(rt.cell_registry)
        extra = parse_liberty_text(_TRISTATE_EXTRA_LIB, library="phase45_tri")
        rt.cell_registry.register_cells(extra.cells)
        rt.session.design = design
        return rt

    def test_bidi_active_high_and_low_oe_gating_and_procfile_force_z(self) -> None:
        rt = self._new_runtime(_build_bidi_design())
        _attach_sample_procfile(rt)
        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            add_tied_signals 1 oe_a
            add_tied_signals 0 oen_b
            set_bidi_gating -enable on -direction input -control_signal scan_en
            """
        )

        # Discovery reports both active_high (GEN_TBUF) and active_low (TBUF_N) bidi sites
        rpt = rt.eval("report_bidi_gating")
        self.assertIn("[bidi:UNGATED] io_a <- u_tbuf_a/OE (GEN_TBUF, pol=active_high", rpt)
        self.assertIn("[bidi:UNGATED] io_b <- u_tbuf_b/OEN (TBUF_N, pol=active_low", rpt)
        self.assertIn("u_tbuf_a", rt.eval("get_tristate_cells"))
        self.assertIn("u_tbuf_b", rt.eval("get_tristate_cells"))

        rt.eval("set_system_mode analysis -ignore_errors")
        pre_e13 = rt.eval("check_design_rules -rule E13 -ignore_errors")
        self.assertIn("E13-", pre_e13)

        ins_out = rt.eval("insert_test_logic -scan off")
        self.assertIn("bidi_gated=2", ins_out)
        self.assertEqual(rt.session.system_mode.value, "insertion")

        # Verify AND2 + INV for active-high OE and OR2 for active-low OEN
        top = rt.session.design.get_top_module()
        self.assertIn("scan_en", top.ports)
        self.assertTrue(any("ts_bidi_and_" in k for k in top.instances))
        self.assertTrue(any("ts_bidi_or_" in k for k in top.instances))

        # Verify .testproc has `force <pin> Z` in load_unload & shift procedures
        sh_forces = {(s.pin, s.value) for s in rt.procfile.document.procedures["shift"].statements if isinstance(s, ForceStmt)}
        lu_forces = {(s.pin, s.value) for s in rt.procfile.document.procedures["load_unload"].statements if isinstance(s, ForceStmt)}
        self.assertIn(("io_a", "Z"), sh_forces)
        self.assertIn(("io_b", "Z"), sh_forces)
        self.assertIn(("io_a", "Z"), lu_forces)
        self.assertIn(("io_b", "Z"), lu_forces)
        self.assertEqual(rt.procfile.document.shift_constraints.get("io_a"), "Z")

        # Verify E13 drops to 0 and report_bidi_gating reports GATED
        self.assertIn("[bidi:GATED]", rt.eval("report_bidi_gating"))
        rt.eval("set_system_mode setup")
        rt.eval("set_system_mode analysis -ignore_errors")
        post_e13 = rt.eval("check_design_rules -rule E13 -ignore_errors")
        self.assertNotIn("E13-", post_e13)

    def test_m057_tristate_bus_gating_keep_first_all_off_and_mutex(self) -> None:
        # 1. keep_first: prevents shift contention (E9) and float-to-Z (E7)
        rt1 = self._new_runtime(_build_tristate_bus_design())
        rt1.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            add_tied_signals 1 oe0
            add_tied_signals 1 oe1
            set_tristate_gating -enable on -mode keep_first -control_signal scan_en
            create_flat_model
            set_system_mode analysis -ignore_errors
            """
        )
        self.assertIn("E9-", rt1.eval("check_design_rules -rule E9 -ignore_errors"))
        ins1 = rt1.eval("insert_test_logic -scan off")
        self.assertIn("tristate_gated=2", ins1)
        rt1.eval("set_system_mode setup")
        rt1.eval("set_system_mode analysis -ignore_errors")
        self.assertNotIn("E9-", rt1.eval("check_design_rules -rule E9 -ignore_errors"))
        self.assertNotIn("E7-", rt1.eval("check_design_rules -rule E7 -ignore_errors"))

        # 2. all_off + insert_keeper: disables both drivers in shift & registers bus keeper
        rt2 = self._new_runtime(_build_tristate_bus_design())
        rt2.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            add_tied_signals 1 oe0
            add_tied_signals 1 oe1
            set_tristate_gating -enable on -mode all_off -insert_keeper on -control_signal scan_en
            set_system_mode analysis -ignore_errors
            insert_test_logic -scan off
            set_system_mode setup
            set_system_mode analysis -ignore_errors
            """
        )
        self.assertNotIn("E9-", rt2.eval("check_design_rules -rule E9 -ignore_errors"))
        self.assertNotIn("E7-", rt2.eval("check_design_rules -rule E7 -ignore_errors"))

        # 3. mutex: clears ALL of E4, E7, E9, and E10 (even with free oe0/oe1 PIs in ATPG check)
        rt3 = self._new_runtime(_build_tristate_bus_design())
        rt3.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            set_tristate_gating -enable on -mode mutex -control_signal scan_en
            create_flat_model
            set_system_mode analysis -ignore_errors
            """
        )
        self.assertIn("E4-", rt3.eval("check_design_rules -rule E4 -ignore_errors"))
        ins3 = rt3.eval("insert_test_logic -scan off")
        self.assertIn("tristate_gated=2", ins3)
        rt3.eval("set_system_mode setup")
        rt3.eval("set_system_mode analysis -ignore_errors")
        for r in ("E4", "E7", "E9", "E10"):
            out = rt3.eval(f"check_design_rules -rule {r} -ignore_errors")
            self.assertNotIn(f"{r}-", out, f"Expected {r} to clear in mutex mode, got:\n{out}")

    def test_add_bidi_pins_and_mode_guardrails(self) -> None:
        rt = self._new_runtime(_build_tristate_bus_design())
        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            add_bidi_pins bus_y
            set_system_mode analysis -ignore_errors
            insert_test_logic -scan off
            """
        )
        self.assertIn("bus_y", rt.session.design.attributes.get("bidi_pins", []))
        with self.assertRaises(TessentModeError):
            rt.eval("set_bidi_gating -enable off")
        with self.assertRaises(TessentModeError):
            rt.eval("set_tristate_gating -enable off")
        # Read/query commands work in INSERTION>
        self.assertIn("u_drv0", rt.eval("get_tristate_cells"))


if __name__ == "__main__":
    unittest.main()
