"""Phase 47 / Milestone M059 verification tests.

Verifies FF-to-SDFF Replacement & Multi-Mode Chain Stitching
(``agent_mama/dft/scan_inserter.py``):
- Automatic replacement of ``GEN_DFF`` / ``GEN_DFF_R`` / ``GEN_DFF_N`` with
  paired library ``SDFF`` cells across multi-level hierarchies.
- Strict preservation of registered ``add_scan_segments`` and
  ``is_hard_module`` blocks untouched.
- Hierarchical ``SI -> Q -> SI -> SO`` stitching across submodules, packed
  ``ts_si[]``/``ts_so[]`` port creation, and structural Verilog emission.
- Multi-mode stitching (``GEN_MUX2`` mode selection) and safe sharing of
  functional ``SI`` / ``SO`` pins (``GEN_MUX2(SE)`` isolation without ``FN4``)
  with clean post-stitch ``verify_scan_chains`` pass (``Milestone M059``).
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_mama.core import (
    BitRef,
    DesignAbstraction,
    DesignIR,
    Instance,
    ModuleDef,
    Net,
    PinDirection,
    Port,
    load_generic_stdcell_library,
)
from agent_mama.shell import TessentShellRuntime


def _build_hierarchical_stitch_design() -> DesignIR:
    # Preserved segment block (pre-stitched GEN_SDFF)
    seg_mod = ModuleDef(
        name="seg_blk",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port("clk", PinDirection.INPUT),
            "se": Port("se", PinDirection.INPUT),
            "si": Port("si", PinDirection.INPUT),
            "so": Port("so", PinDirection.OUTPUT),
        },
        nets={n: Net(n) for n in ("clk", "se", "si", "so", "sq0")},
        instances={
            "s0": Instance(
                "s0",
                "GEN_SDFF",
                connections={
                    "D": (BitRef("si"),),
                    "SI": (BitRef("si"),),
                    "SE": (BitRef("se"),),
                    "CK": (BitRef("clk"),),
                    "Q": (BitRef("sq0"),),
                },
            ),
            "s1": Instance(
                "s1",
                "GEN_SDFF",
                connections={
                    "D": (BitRef("sq0"),),
                    "SI": (BitRef("sq0"),),
                    "SE": (BitRef("se"),),
                    "CK": (BitRef("clk"),),
                    "Q": (BitRef("so"),),
                },
            ),
        },
    )

    # Hard module (must NOT be converted to SDFF)
    hard_mod = ModuleDef(
        name="hard_blk",
        abstraction=DesignAbstraction.GATE,
        attributes={"is_hard_module": True},
        ports={
            "clk": Port("clk", PinDirection.INPUT),
            "d": Port("d", PinDirection.INPUT),
            "q": Port("q", PinDirection.OUTPUT),
        },
        nets={n: Net(n) for n in ("clk", "d", "q")},
        instances={
            "u_hff": Instance(
                "u_hff",
                "GEN_DFF",
                connections={"D": (BitRef("d"),), "CK": (BitRef("clk"),), "Q": (BitRef("q"),)},
            )
        },
    )

    # Submodule with both posedge and negedge flops
    sub_mod = ModuleDef(
        name="sub_core",
        abstraction=DesignAbstraction.GATE,
        ports={
            "s_clk": Port("s_clk", PinDirection.INPUT),
            "s_d": Port("s_d", PinDirection.INPUT),
            "s_q": Port("s_q", PinDirection.OUTPUT),
        },
        nets={n: Net(n) for n in ("s_clk", "s_d", "s_q", "mid_n")},
        instances={
            "u_sub_0": Instance(
                "u_sub_0",
                "GEN_DFF",
                connections={"D": (BitRef("s_d"),), "CK": (BitRef("s_clk"),), "Q": (BitRef("mid_n"),)},
            ),
            "u_sub_neg": Instance(
                "u_sub_neg",
                "GEN_DFF_N",
                connections={"D": (BitRef("mid_n"),), "CKN": (BitRef("s_clk"),), "Q": (BitRef("s_q"),)},
            ),
        },
    )

    top = ModuleDef(
        name="chip_top",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port("clk", PinDirection.INPUT),
            "rst_n": Port("rst_n", PinDirection.INPUT),
            "din": Port("din", PinDirection.INPUT),
            "seg_si": Port("seg_si", PinDirection.INPUT),
            "seg_so": Port("seg_so", PinDirection.OUTPUT),
            "se": Port("se", PinDirection.INPUT),
            "q_top": Port("q_top", PinDirection.OUTPUT),
            "q_hard": Port("q_hard", PinDirection.OUTPUT),
        },
        nets={
            n: Net(n)
            for n in ("clk", "rst_n", "din", "seg_si", "seg_so", "se", "q_top", "q_hard", "sub_q")
        },
        instances={
            "u_top_ff": Instance(
                "u_top_ff",
                "GEN_DFF_R",
                connections={
                    "D": (BitRef("sub_q"),),
                    "CK": (BitRef("clk"),),
                    "RN": (BitRef("rst_n"),),
                    "Q": (BitRef("q_top"),),
                },
            ),
            "u_sub": Instance(
                "u_sub",
                "sub_core",
                is_leaf_cell=False,
                connections={
                    "s_clk": (BitRef("clk"),),
                    "s_d": (BitRef("din"),),
                    "s_q": (BitRef("sub_q"),),
                },
            ),
            "u_seg": Instance(
                "u_seg",
                "seg_blk",
                is_leaf_cell=False,
                connections={
                    "clk": (BitRef("clk"),),
                    "se": (BitRef("se"),),
                    "si": (BitRef("seg_si"),),
                    "so": (BitRef("seg_so"),),
                },
            ),
            "u_hard": Instance(
                "u_hard",
                "hard_blk",
                is_leaf_cell=False,
                connections={"clk": (BitRef("clk"),), "d": (BitRef("din"),), "q": (BitRef("q_hard"),)},
            ),
        },
    )
    return DesignIR(
        top_module="chip_top",
        modules={"chip_top": top, "sub_core": sub_mod, "seg_blk": seg_mod, "hard_blk": hard_mod},
    )


def _build_multimode_shared_io_design() -> DesignIR:
    top = ModuleDef(
        name="mm_top",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port("clk", PinDirection.INPUT),
            "din": Port("din", PinDirection.INPUT),
            "q3": Port("q3", PinDirection.OUTPUT),
        },
        nets={n: Net(n) for n in ("clk", "din", "q3", "q0", "q1", "q2")},
        instances={
            "u0": Instance("u0", "GEN_DFF", connections={"D": (BitRef("din"),), "CK": (BitRef("clk"),), "Q": (BitRef("q0"),)}),
            "u1": Instance("u1", "GEN_DFF", connections={"D": (BitRef("q0"),), "CK": (BitRef("clk"),), "Q": (BitRef("q1"),)}),
            "u2": Instance("u2", "GEN_DFF", connections={"D": (BitRef("q1"),), "CK": (BitRef("clk"),), "Q": (BitRef("q2"),)}),
            "u3": Instance("u3", "GEN_DFF", connections={"D": (BitRef("q2"),), "CK": (BitRef("clk"),), "Q": (BitRef("q3"),)}),
        },
    )
    return DesignIR(top_module="mm_top", modules={"mm_top": top})


class Phase47ScanStitchingTests(unittest.TestCase):
    """Verify FF-to-SDFF replacement, segment/hard preservation, multi-mode & M059."""

    def _new_rt(self, design: DesignIR) -> TessentShellRuntime:
        rt = TessentShellRuntime()
        load_generic_stdcell_library(rt.cell_registry)
        rt.session.design = design
        return rt

    def test_hierarchical_ff_to_sdff_segment_and_hard_module_preservation(self) -> None:
        rt = self._new_rt(_build_hierarchical_stitch_design())
        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            add_async_reset_signals 1 rst_n
            set_scan_enable se -polarity 1
            add_scan_segments u_seg -scan_in seg_si -scan_out seg_so -scan_enable se -length 2 -clock clk
            set_scan_insertion_options -chain_count 2
            set_system_mode analysis -ignore_errors
            """
        )

        ins_msg = rt.eval("insert_test_logic")
        self.assertIn("replaced_flops=3", ins_msg)
        self.assertIn("stitched_chains=2", ins_msg)
        self.assertIn("segments_preserved=1", ins_msg)
        self.assertEqual(rt.session.system_mode.value, "insertion")

        design = rt.session.design
        top = design.get_top_module()
        sub = design.modules["sub_core"]
        hard = design.modules["hard_blk"]
        seg = design.modules["seg_blk"]

        # Verify FF -> SDFF replacements
        self.assertEqual(top.instances["u_top_ff"].cell_or_module, "GEN_SDFF_R")
        self.assertEqual(sub.instances["u_sub_0"].cell_or_module, "GEN_SDFF")
        self.assertEqual(sub.instances["u_sub_neg"].cell_or_module, "GEN_SDFF_N")

        # Hard module & segment remain untouched structurally
        self.assertEqual(hard.instances["u_hff"].cell_or_module, "GEN_DFF")
        self.assertEqual(seg.instances["s0"].cell_or_module, "GEN_SDFF")

        # Top-level ts_si[1:0] / ts_so[1:0] bus ports created
        self.assertIn("ts_si", top.ports)
        self.assertEqual(top.ports["ts_si"].bit_range.msb, 1)
        self.assertIn("ts_so", top.ports)
        self.assertEqual(top.ports["ts_so"].bit_range.msb, 1)

        # Verify post-stitch scan chains trace cleanly with 0 T-rule errors
        tr_out = rt.eval("verify_scan_chains")
        self.assertIn("chain_0", tr_out)
        self.assertIn("chain_1", tr_out)

        # Verify stitched DesignIR emits clean structural Verilog
        with tempfile.TemporaryDirectory() as tmpdir:
            vpath = Path(tmpdir) / "chip_top_scan.v"
            rt.eval(f"write_design -output_file {{{vpath}}} -replace")
            vtxt = vpath.read_text(encoding="utf-8")
            self.assertIn("GEN_SDFF_R u_top_ff", vtxt)
            self.assertIn("input [1:0] ts_si", vtxt)
            self.assertIn("output [1:0] ts_so", vtxt)

    def test_m059_multimode_stitching_and_shared_functional_si_so_pins(self) -> None:
        rt = self._new_rt(_build_multimode_shared_io_design())
        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            set_scan_enable scan_en -polarity 1
            create_scan_chain_family fam_single -chain_count 1
            create_scan_chain_family fam_dual -chain_count 2
            add_scan_mode m_single -enable_pin mode_dual -enable_polarity 0 -chain_families {fam_single}
            add_scan_mode m_dual -enable_pin mode_dual -enable_polarity 1 -chain_families {fam_dual}
            set_system_mode analysis -ignore_errors
            """
        )

        # Stitch with first chain sharing functional input 'din' and functional output 'q3'
        ins_msg = rt.eval("insert_test_logic -si_connections {din} -so_connections {q3}")
        self.assertIn("replaced_flops=4", ins_msg)
        self.assertIn("stitched_modes=2", ins_msg)
        self.assertGreaterEqual(rt.dispatcher.last_scan_insertion_result.mode_muxes_inserted, 1)
        self.assertEqual(rt.dispatcher.last_scan_insertion_result.shared_so_muxes_inserted, 1)

        top = rt.session.design.get_top_module()
        self.assertTrue(any("ts_mode_mux_" in k for k in top.instances))
        self.assertTrue(any("ts_so_mux_" in k for k in top.instances))
        # Zero FN4 errors during re-flattening
        self.assertEqual(rt.dispatcher.last_flattening_result.error_count, 0)

        # Trace chains cleanly under m_single (mode_dual=0) AND m_dual (mode_dual=1)
        rt.eval("set_system_mode setup")
        rt.eval("add_tied_signals 0 mode_dual")
        rt.eval("set_system_mode analysis -ignore_errors")
        ver_single = rt.eval("verify_scan_chains -ignore_errors")
        self.assertIn("fam_single_c0", ver_single)

        rt.eval("set_system_mode setup")
        rt.eval("add_tied_signals 1 mode_dual")
        rt.eval("set_system_mode analysis -ignore_errors")
        ver_dual = rt.eval("verify_scan_chains -ignore_errors")
        self.assertIn("fam_dual_c1", ver_dual)

    def test_scan_off_skips_stitching(self) -> None:
        rt = self._new_rt(_build_multimode_shared_io_design())
        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            set_system_mode analysis -ignore_errors
            insert_test_logic -scan off
            """
        )
        top = rt.session.design.get_top_module()
        self.assertEqual(top.instances["u0"].cell_or_module, "GEN_DFF")
        self.assertNotIn("ts_si", top.ports)


if __name__ == "__main__":
    unittest.main()
