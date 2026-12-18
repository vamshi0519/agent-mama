"""Phase 44 / Milestone M056 verification tests.

Verifies Clock Gating (ICG), Async Set/Reset & Internal Clock Test Logic:
- ``ClockGatingAnalyzer`` detection of library ``GEN_ICG`` and discrete
  ``DLAT+AND`` clock gaters, Type-A/Type-B polarity classification, and automated
  ``TE`` pin hookup (``scan_enable``, ``test_enable``, ``or`` via ``GEN_OR2``).
- Internal/divider clock test-muxing (``set_test_logic -clock on``), active-low &
  active-high async set/reset test gating (``-set on -reset on``, both MUX and
  gate styles), and RAM write-disable insertion (``-ram_write on``).
- Full clearance of clock/reset/ICG/RAM DRCs (``C1``, ``C2``, ``C6``, ``C8``,
  ``C13``, ``C22``, ``C26``, ``A1``, ``A2``) and 100% scannability of gated/reset
  flops after test-logic insertion (``Milestone M056``).
"""

from __future__ import annotations

import unittest

from agent_mama.core import (
    BitRef,
    CellDef,
    CellRole,
    DesignAbstraction,
    DesignIR,
    Instance,
    ModuleDef,
    Net,
    PinDef,
    PinDirection,
    Port,
    load_generic_stdcell_library,
    parse_liberty_text,
)
from agent_mama.errors import TessentModeError
from agent_mama.shell import TessentShellRuntime


_EXTRA_LIBERTY = """
library (phase44_extra) {
  cell (GEN_DFF_S) {
    area : 4.0; cell_footprint : "dffs";
    ff (IQ, IQN) { clocked_on : "CK"; next_state : "D"; preset : "SET"; }
    pin (D) { direction : input; }
    pin (CK) { direction : input; clock : true; }
    pin (SET) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }
  cell (GEN_SDFF_S) {
    area : 5.2; cell_footprint : "dffs";
    ff (IQ, IQN) { clocked_on : "CK"; next_state : "(D * !SE) + (SI * SE)"; preset : "SET"; }
    test_cell () {
      pin (SI) { direction : input; signal_type : test_scan_in; }
      pin (SE) { direction : input; signal_type : test_scan_enable; }
      pin (Q) { direction : output; signal_type : test_scan_out; }
    }
    pin (D) { direction : input; }
    pin (SI) { direction : input; }
    pin (SE) { direction : input; }
    pin (CK) { direction : input; clock : true; }
    pin (SET) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }
}
"""


def _build_icg_design() -> DesignIR:
    top = ModuleDef(
        name="icg_top",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port("clk", PinDirection.INPUT),
            "func_en": Port("func_en", PinDirection.INPUT),
            "d0": Port("d0", PinDirection.INPUT),
            "d1": Port("d1", PinDirection.INPUT),
            "q0": Port("q0", PinDirection.OUTPUT),
            "q1": Port("q1", PinDirection.OUTPUT),
        },
        nets={
            n: Net(n)
            for n in (
                "clk",
                "func_en",
                "d0",
                "d1",
                "q0",
                "q1",
                "clk_n",
                "lat_en",
                "gclk_lib",
                "gclk_disc",
            )
        },
    )
    top.instances = {
        # 1. Liberty GEN_ICG with TE tied to constant 0 -> fails C22 during shift
        "u_icg_lib": Instance(
            name="u_icg_lib",
            cell_or_module="GEN_ICG",
            connections={
                "CK": (BitRef(net_name="clk"),),
                "E": (BitRef(net_name="func_en"),),
                "TE": (BitRef(const_val="0"),),
                "ECK": (BitRef(net_name="gclk_lib"),),
            },
        ),
        "u_ff_icg": Instance(
            name="u_ff_icg",
            cell_or_module="GEN_DFF",
            connections={
                "D": (BitRef(net_name="d0"),),
                "CK": (BitRef(net_name="gclk_lib"),),
                "Q": (BitRef(net_name="q0"),),
            },
        ),
        # 2. Discrete Type-A ICG (INV + GEN_DLAT + GEN_AND2) without TE pin
        "u_icg_inv": Instance(
            name="u_icg_inv",
            cell_or_module="GEN_INV",
            connections={"A": (BitRef(net_name="clk"),), "Y": (BitRef(net_name="clk_n"),)},
        ),
        "u_icg_lat": Instance(
            name="u_icg_lat",
            cell_or_module="GEN_DLAT",
            connections={
                "D": (BitRef(net_name="func_en"),),
                "G": (BitRef(net_name="clk_n"),),
                "Q": (BitRef(net_name="lat_en"),),
            },
        ),
        "u_icg_and": Instance(
            name="u_icg_and",
            cell_or_module="GEN_AND2",
            connections={
                "A": (BitRef(net_name="clk"),),
                "B": (BitRef(net_name="lat_en"),),
                "Y": (BitRef(net_name="gclk_disc"),),
            },
        ),
        "u_ff_disc": Instance(
            name="u_ff_disc",
            cell_or_module="GEN_DFF",
            connections={
                "D": (BitRef(net_name="d1"),),
                "CK": (BitRef(net_name="gclk_disc"),),
                "Q": (BitRef(net_name="q1"),),
            },
        ),
    }
    return DesignIR(top_module="icg_top", modules={"icg_top": top})


def _build_divclk_async_reset_design() -> DesignIR:
    sub = ModuleDef(
        name="sub_core",
        abstraction=DesignAbstraction.GATE,
        ports={
            "s_clk": Port("s_clk", PinDirection.INPUT),
            "s_rst_n": Port("s_rst_n", PinDirection.INPUT),
            "s_d": Port("s_d", PinDirection.INPUT),
            "s_q": Port("s_q", PinDirection.OUTPUT),
        },
        nets={
            n: Net(n) for n in ("s_clk", "s_rst_n", "s_d", "s_q", "mid_q")
        },
        instances={
            "u_ff1": Instance(
                name="u_ff1",
                cell_or_module="GEN_DFF_R",
                connections={
                    "D": (BitRef(net_name="s_d"),),
                    "CK": (BitRef(net_name="s_clk"),),
                    "RN": (BitRef(net_name="s_rst_n"),),
                    "Q": (BitRef(net_name="mid_q"),),
                },
            ),
            "u_ff2": Instance(
                name="u_ff2",
                cell_or_module="GEN_DFF_R",
                connections={
                    "D": (BitRef(net_name="mid_q"),),
                    "CK": (BitRef(net_name="s_clk"),),
                    "RN": (BitRef(net_name="s_rst_n"),),
                    "Q": (BitRef(net_name="s_q"),),
                },
            ),
        },
    )

    top = ModuleDef(
        name="soc_top",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port("clk", PinDirection.INPUT),
            "din": Port("din", PinDirection.INPUT),
            "rst_seed": Port("rst_seed", PinDirection.INPUT),
            "set_seed": Port("set_seed", PinDirection.INPUT),
            "q_out": Port("q_out", PinDirection.OUTPUT),
            "q_set": Port("q_set", PinDirection.OUTPUT),
        },
        nets={
            n: Net(n)
            for n in (
                "clk",
                "din",
                "rst_seed",
                "set_seed",
                "q_out",
                "q_set",
                "div_clk",
                "div_d",
                "int_rst_n",
                "int_set",
            )
        },
    )
    top.instances = {
        # Clock divider flop generating internal div_clk -> fails C2/C13 on u_sub/* & u_ff3
        "u_div": Instance(
            name="u_div",
            cell_or_module="GEN_DFF",
            connections={
                "D": (BitRef(net_name="div_d"),),
                "CK": (BitRef(net_name="clk"),),
                "Q": (BitRef(net_name="div_clk"),),
            },
        ),
        "u_div_inv": Instance(
            name="u_div_inv",
            cell_or_module="GEN_INV",
            connections={"A": (BitRef(net_name="div_clk"),), "Y": (BitRef(net_name="div_d"),)},
        ),
        # Sequential reset/set generators -> fail C6 & C8 on downstream flops
        "u_rst_gen": Instance(
            name="u_rst_gen",
            cell_or_module="GEN_DFF",
            connections={
                "D": (BitRef(net_name="rst_seed"),),
                "CK": (BitRef(net_name="clk"),),
                "Q": (BitRef(net_name="int_rst_n"),),
            },
        ),
        "u_set_gen": Instance(
            name="u_set_gen",
            cell_or_module="GEN_DFF",
            connections={
                "D": (BitRef(net_name="set_seed"),),
                "CK": (BitRef(net_name="clk"),),
                "Q": (BitRef(net_name="int_set"),),
            },
        ),
        # Hierarchical core with divider clock and internal async reset
        "u_sub": Instance(
            name="u_sub",
            cell_or_module="sub_core",
            is_leaf_cell=False,
            connections={
                "s_clk": (BitRef(net_name="div_clk"),),
                "s_rst_n": (BitRef(net_name="int_rst_n"),),
                "s_d": (BitRef(net_name="din"),),
                "s_q": (BitRef(net_name="q_out"),),
            },
        ),
        # Active-high async set flop clocked by divider
        "u_ff3": Instance(
            name="u_ff3",
            cell_or_module="GEN_DFF_S",
            connections={
                "D": (BitRef(net_name="din"),),
                "CK": (BitRef(net_name="div_clk"),),
                "SET": (BitRef(net_name="int_set"),),
                "Q": (BitRef(net_name="q_set"),),
            },
        ),
    }
    return DesignIR(top_module="soc_top", modules={"soc_top": top, "sub_core": sub})


class Phase44TestLogicTests(unittest.TestCase):
    """Verify ICG hookup, internal clock/reset test logic, and M056 scannability."""

    def _new_runtime(self, design: DesignIR) -> TessentShellRuntime:
        rt = TessentShellRuntime()
        load_generic_stdcell_library(rt.cell_registry)
        extra = parse_liberty_text(_EXTRA_LIBERTY, library="phase44_extra")
        rt.cell_registry.register_cells(extra.cells)
        rt.session.design = design
        return rt

    def test_icg_detection_type_a_and_te_hookup_or_mode(self) -> None:
        rt = self._new_runtime(_build_icg_design())
        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            set_clock_gating -connect or -enable_signal scan_en -test_enable_signal test_en
            set_clock_gating_enable scan_en -test_enable test_en
            """
        )
        self.assertEqual(rt.eval("get_clock_gating_enable"), "scan_en")

        cg_cells = rt.eval("get_clock_gating_cells")
        self.assertIn("u_icg_lib", cg_cells)
        self.assertIn("u_icg_lat", cg_cells)

        cg_rpt = rt.eval("report_clock_gating")
        self.assertIn("u_icg_lib (GEN_ICG): type=Type-A src=library_icg", cg_rpt)
        self.assertIn("status=tied_0", cg_rpt)
        self.assertIn("u_icg_lat (GEN_DLAT): type=Type-A src=discrete_latch", cg_rpt)

        rt.eval("set_system_mode analysis -ignore_errors")
        drc_pre = rt.eval("check_design_rules -rule C22 -ignore_errors")
        self.assertIn("C22", drc_pre)

        ins_msg = rt.eval("insert_test_logic -scan off")
        self.assertIn("icg_hooked=2", ins_msg)
        self.assertEqual(rt.session.system_mode.value, "insertion")

        # Verify scan_en & test_en ports + GEN_OR2 TE gates exist in DesignIR
        top = rt.session.design.get_top_module()
        self.assertIn("scan_en", top.ports)
        self.assertIn("test_en", top.ports)
        self.assertTrue(any("ts_icg_te_or_" in k for k in top.instances))
        self.assertTrue(any("ts_icg_en_or_" in k for k in top.instances))

        # Verify C22/C26 clear completely and unconnected report is clean
        self.assertIn("No integrated clock gating", rt.eval("report_clock_gating -unconnected"))
        rt.eval("set_system_mode setup")
        rt.eval("set_system_mode analysis -ignore_errors")
        drc_post_c22 = rt.eval("check_design_rules -rule C22 -ignore_errors")
        drc_post_c26 = rt.eval("check_design_rules -rule C26 -ignore_errors")
        self.assertNotIn("FAIL", drc_post_c22)
        self.assertNotIn("C22-", drc_post_c22)
        self.assertNotIn("C26-", drc_post_c26)

    def test_m056_internal_divider_clock_and_async_set_reset_become_scannable(self) -> None:
        rt = self._new_runtime(_build_divclk_async_reset_design())
        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            set_test_logic -clock on -set on -reset on -test_signal test_en
            set_system_mode analysis -ignore_errors
            """
        )

        # Pre-fix: preview mode finds C2/C13 clocks + C6/C8 set/reset without mutating netlist
        preview = rt.eval("analyze_testability")
        self.assertIn("[planned:clock]", preview)
        self.assertIn("[planned:reset]", preview)
        self.assertIn("[planned:set]", preview)
        top = rt.session.design.get_top_module()
        self.assertNotIn("test_en", top.ports)

        # Pre-fix scannability classifies downstream u_sub/u_ff1, u_sub/u_ff2, u_ff3 as non-scannable
        pre_scan = rt.eval("report_nonscan_elements")
        self.assertIn("u_sub/u_ff1", pre_scan)
        self.assertIn("u_sub/u_ff2", pre_scan)
        self.assertIn("u_ff3", pre_scan)

        # Insert clock, async set, and async reset testability logic
        ins_out = rt.eval("insert_test_logic -scan off")
        self.assertIn("clocks_fixed=3", ins_out)
        self.assertIn("resets_fixed=2", ins_out)
        self.assertIn("sets_fixed=1", ins_out)

        # Verify test_en propagated down into sub_core and GEN_MUX2s were spliced cleanly
        sub_mod = rt.session.design.modules["sub_core"]
        self.assertIn("test_en", top.ports)
        self.assertIn("test_en", sub_mod.ports)
        self.assertTrue(any("ts_clk_mux_" in k for k in sub_mod.instances))
        self.assertTrue(any("ts_reset_mux_" in k for k in sub_mod.instances))
        self.assertTrue(any("ts_set_mux_" in k for k in top.instances))

        # Re-enter analysis with test_en=1 and verify ALL clock/reset DRCs clear & 100% scannable
        rt.eval("set_system_mode setup")
        rt.eval("add_tied_signals 1 test_en")
        rt.eval("set_system_mode analysis -ignore_errors")

        for rule_id in ("C1", "C2", "C6", "C7", "C8", "C13"):
            out = rt.eval(f"check_design_rules -rule {rule_id} -ignore_errors")
            self.assertNotIn(f"{rule_id}-", out, f"Expected {rule_id} to clear under test_en=1, got:\n{out}")

        post_nonscan = rt.eval("report_nonscan_elements")
        self.assertIn("No non-scan elements", post_nonscan)

        # Also verify gate-style (-style gate) async set/reset gating works end-to-end
        rt_gate = self._new_runtime(_build_divclk_async_reset_design())
        rt_gate.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            set_test_logic -clock on -style mux
            set_reset_gating -enable on -style gate -test_signal test_en
            set_system_mode analysis -ignore_errors
            insert_test_logic -scan off
            set_system_mode setup
            add_tied_signals 1 test_en
            set_system_mode analysis -ignore_errors
            """
        )
        top_g = rt_gate.session.design.get_top_module()
        sub_g = rt_gate.session.design.modules["sub_core"]
        self.assertTrue(any("ts_reset_gate_" in k for k in sub_g.instances))
        self.assertTrue(any("ts_set_gate_" in k for k in top_g.instances))
        self.assertIn("No non-scan elements", rt_gate.eval("report_nonscan_elements"))

    def test_ram_write_gating_and_mode_guardrails(self) -> None:
        ram_mod = ModuleDef(
            name="ram_top",
            abstraction=DesignAbstraction.GATE,
            ports={
                "clk": Port("clk", PinDirection.INPUT),
                "func_we": Port("func_we", PinDirection.INPUT),
                "addr": Port("addr", PinDirection.INPUT),
                "din": Port("din", PinDirection.INPUT),
                "dout": Port("dout", PinDirection.OUTPUT),
            },
            nets={n: Net(n) for n in ("clk", "func_we", "addr", "din", "dout")},
            instances={
                "u_ram": Instance(
                    name="u_ram",
                    cell_or_module="SP_RAM",
                    connections={
                        "CK": (BitRef(net_name="clk"),),
                        "WE": (BitRef(net_name="func_we"),),
                        "ADDR": (BitRef(net_name="addr"),),
                        "DIN": (BitRef(net_name="din"),),
                        "DOUT": (BitRef(net_name="dout"),),
                    },
                )
            },
        )
        ir = DesignIR(top_module="ram_top", modules={"ram_top": ram_mod})
        rt = TessentShellRuntime()
        load_generic_stdcell_library(rt.cell_registry)
        rt.cell_registry.register_cell(
            CellDef(
                name="SP_RAM",
                role=CellRole.RAM,
                pins={
                    "CK": PinDef("CK", PinDirection.INPUT, is_clock=True),
                    "WE": PinDef("WE", PinDirection.INPUT),
                    "ADDR": PinDef("ADDR", PinDirection.INPUT),
                    "DIN": PinDef("DIN", PinDirection.INPUT),
                    "DOUT": PinDef("DOUT", PinDirection.OUTPUT),
                },
            )
        )
        rt.session.design = ir

        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            set_ram_test_logic -write_disable on -off_state 0 -test_signal test_en
            set_system_mode analysis -ignore_errors
            """
        )
        ram_rpt = rt.eval("report_ram_test_logic")
        self.assertIn("u_ram/WE", ram_rpt)
        self.assertIn("[PLANNED]", ram_rpt)

        pre_a1 = rt.eval("check_design_rules -rule A1 -ignore_errors")
        self.assertIn("A1-", pre_a1)

        # insert_testability_logic applies fixes while preserving ANALYSIS> mode
        ins_msg = rt.eval("insert_testability_logic")
        self.assertIn("ram_writes_fixed=1", ins_msg)
        self.assertEqual(rt.session.system_mode.value, "analysis")

        rt.eval("set_system_mode setup")
        rt.eval("add_tied_signals 1 test_en")
        rt.eval("set_system_mode analysis -ignore_errors")
        self.assertNotIn("A1-", rt.eval("check_design_rules -rule A1 -ignore_errors"))
        self.assertNotIn("A2-", rt.eval("check_design_rules -rule A2 -ignore_errors"))

        # Check KB mode guardrails: set_test_logic / set_clock_gating blocked in INSERTION>
        rt.eval("insert_test_logic -scan off")
        self.assertEqual(rt.session.system_mode.value, "insertion")
        with self.assertRaises(TessentModeError):
            rt.eval("set_test_logic -clock off")
        with self.assertRaises(TessentModeError):
            rt.eval("set_clock_gating -connect scan_enable")
        self.assertIn("fix_clocks", rt.eval("get_test_logic_options"))
        self.assertIn("inserted:ram_write", rt.eval("report_test_logic"))


if __name__ == "__main__":
    unittest.main()
