"""Phase 46 / Milestone M058 verification tests.

Verifies Scan Mode, Chain Family & Constraint Planner
(``agent_mama/dft/scan_inserter.py``):
- Virtual chain allocation via ``analyze_scan_chains`` balancing by
  ``-chain_count`` and ``-chain_length`` without modifying ``DesignIR``.
- All six ``-single_*_chains`` splitting rules (clock domain, clock edge,
  power domain, cluster, class, attribute_set), atomic ``add_scan_segments``
  preservation, and falling-edge before rising-edge ordering in mixed chains.
- Interactive constraint refinement & re-running ``analyze_scan_chains`` /
  ``report_scan_chains`` inside ``ANALYSIS>`` (``Milestone M058``).
- Up-to-64 ``add_scan_mode`` enforcement, ``create_scan_chain_family``,
  ``set_scan_enable``, ``set_scan_signals``, ``set_scan_pins``,
  ``set_lockup_options``, ``set_si_pipelining``, ``report_scan_volume``, and
  KB mode guardrails.
"""

from __future__ import annotations

import unittest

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
from agent_mama.errors import TessentCommandError, TessentModeError
from agent_mama.shell import TessentShellRuntime


def _build_mixed_edge_segment_design() -> DesignIR:
    seg_mod = ModuleDef(
        name="seg_blk",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port("clk", PinDirection.INPUT),
            "se": Port("se", PinDirection.INPUT),
            "si": Port("si", PinDirection.INPUT),
            "so": Port("so", PinDirection.OUTPUT),
        },
        nets={n: Net(n) for n in ("clk", "se", "si", "so", "n_q0")},
        instances={
            "s0": Instance(
                name="s0",
                cell_or_module="GEN_SDFF",
                connections={
                    "D": (BitRef(net_name="si"),),
                    "SI": (BitRef(net_name="si"),),
                    "SE": (BitRef(net_name="se"),),
                    "CK": (BitRef(net_name="clk"),),
                    "Q": (BitRef(net_name="n_q0"),),
                },
            ),
            "s1": Instance(
                name="s1",
                cell_or_module="GEN_SDFF",
                connections={
                    "D": (BitRef(net_name="n_q0"),),
                    "SI": (BitRef(net_name="n_q0"),),
                    "SE": (BitRef(net_name="se"),),
                    "CK": (BitRef(net_name="clk"),),
                    "Q": (BitRef(net_name="so"),),
                },
            ),
        },
    )
    top = ModuleDef(
        name="mix_top",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port("clk", PinDirection.INPUT),
            "se": Port("se", PinDirection.INPUT),
            "din": Port("din", PinDirection.INPUT),
            "seg_si": Port("seg_si", PinDirection.INPUT),
            "seg_so": Port("seg_so", PinDirection.OUTPUT),
            "qout": Port("qout", PinDirection.OUTPUT),
        },
        nets={n: Net(n) for n in ("clk", "se", "din", "seg_si", "seg_so", "qout", "n1", "n2", "n3")},
        instances={
            "u_pos_0": Instance("u_pos_0", "GEN_DFF", connections={"D": (BitRef("din"),), "CK": (BitRef("clk"),), "Q": (BitRef("n1"),)}),
            "u_pos_1": Instance("u_pos_1", "GEN_DFF", connections={"D": (BitRef("n1"),), "CK": (BitRef("clk"),), "Q": (BitRef("n2"),)}),
            "u_neg_0": Instance("u_neg_0", "GEN_DFF_N", connections={"D": (BitRef("n2"),), "CKN": (BitRef("clk"),), "Q": (BitRef("n3"),)}),
            "u_neg_1": Instance("u_neg_1", "GEN_DFF_N", connections={"D": (BitRef("n3"),), "CKN": (BitRef("clk"),), "Q": (BitRef("qout"),)}),
            "u_seg": Instance(
                name="u_seg",
                cell_or_module="seg_blk",
                is_leaf_cell=False,
                connections={
                    "clk": (BitRef("clk"),),
                    "se": (BitRef("se"),),
                    "si": (BitRef("seg_si"),),
                    "so": (BitRef("seg_so"),),
                },
            ),
        },
    )
    return DesignIR(top_module="mix_top", modules={"mix_top": top, "seg_blk": seg_mod})


def _build_multi_split_design() -> DesignIR:
    top = ModuleDef(
        name="split_top",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk1": Port("clk1", PinDirection.INPUT),
            "clk2": Port("clk2", PinDirection.INPUT),
            "din": Port("din", PinDirection.INPUT),
            "q0": Port("q0", PinDirection.OUTPUT),
            "q1": Port("q1", PinDirection.OUTPUT),
            "q2": Port("q2", PinDirection.OUTPUT),
            "q3": Port("q3", PinDirection.OUTPUT),
        },
        nets={n: Net(n) for n in ("clk1", "clk2", "din", "q0", "q1", "q2", "q3")},
        instances={
            "u_ctrl_0": Instance(
                "u_ctrl_0",
                "GEN_DFF",
                connections={"D": (BitRef("din"),), "CK": (BitRef("clk1"),), "Q": (BitRef("q0"),)},
                attributes={"cluster": "cl_A", "class": "ctrl", "attribute_set": "set1"},
            ),
            "u_ctrl_1": Instance(
                "u_ctrl_1",
                "GEN_DFF_N",
                connections={"D": (BitRef("q0"),), "CKN": (BitRef("clk1"),), "Q": (BitRef("q1"),)},
                attributes={"cluster": "cl_A", "class": "ctrl", "attribute_set": "set2"},
            ),
            "u_dp_0": Instance(
                "u_dp_0",
                "GEN_DFF",
                connections={"D": (BitRef("din"),), "CK": (BitRef("clk2"),), "Q": (BitRef("q2"),)},
                attributes={"cluster": "cl_B", "class": "datapath", "attribute_set": "set1"},
            ),
            "u_dp_1": Instance(
                "u_dp_1",
                "GEN_DFF_N",
                connections={"D": (BitRef("q2"),), "CKN": (BitRef("clk2"),), "Q": (BitRef("q3"),)},
                attributes={"cluster": "cl_B", "class": "datapath", "attribute_set": "set2"},
            ),
        },
    )
    return DesignIR(top_module="split_top", modules={"split_top": top})


class Phase46ScanPlannerTests(unittest.TestCase):
    """Verify ScanChainPlanner constraint splitting, balancing, 64 modes & M058."""

    def _new_rt(self, design: DesignIR) -> TessentShellRuntime:
        rt = TessentShellRuntime()
        load_generic_stdcell_library(rt.cell_registry)
        rt.session.design = design
        return rt

    def test_balanced_chain_count_chain_length_edge_order_and_segments(self) -> None:
        rt = self._new_rt(_build_mixed_edge_segment_design())
        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            set_scan_enable se -polarity 1
            add_scan_segments u_seg -scan_in seg_si -scan_out seg_so -scan_enable se -length 2 -clock clk
            set_scan_insertion_options -chain_count 2 -order_falling_before_rising on
            set_system_mode analysis -ignore_errors
            """
        )

        top = rt.session.design.get_top_module()
        orig_ports = set(top.ports.keys())
        orig_insts = set(top.instances.keys())

        out_2 = rt.eval("analyze_scan_chains -verbose")
        self.assertIn("2 chain(s)", out_2)
        plan = rt.dispatcher.last_scan_plan
        self.assertIsNotNone(plan)
        chains = plan.all_chains
        self.assertEqual(len(chains), 2)
        # 6 scannable flops total (2 in u_seg + 4 standalone) split cleanly into 2 balanced chains
        self.assertEqual(sorted(c.length for c in chains), [3, 3])
        # Atomic segment u_seg stays together in ONE chain
        seg_chains = {c.name for c in chains for e in c.elements if e.segment_name == "u_seg"}
        self.assertEqual(len(seg_chains), 1)
        # Mixed chains place all negedge cells BEFORE any posedge cells
        for c in chains:
            edges = [e.clock_edge for e in c.elements]
            if "negedge" in edges and "posedge" in edges:
                last_neg = max(i for i, ed in enumerate(edges) if ed == "negedge")
                first_pos = min(i for i, ed in enumerate(edges) if ed == "posedge")
                self.assertLess(last_neg, first_pos)

        # DesignIR remains 100% unmodified
        self.assertEqual(set(top.ports.keys()), orig_ports)
        self.assertEqual(set(top.instances.keys()), orig_insts)

        # M058: Adjust options to -chain_length 2 in ANALYSIS> and re-run without leaving ANALYSIS>
        rt.eval("set_scan_insertion_options -chain_length 2")
        rt.eval("analyze_scan_chains")
        rpt_after = rt.eval("report_scan_chains")
        self.assertIn("3 chain(s)", rpt_after)
        self.assertEqual(rt.session.system_mode.value, "analysis")

    def test_all_six_single_property_split_constraints_and_interactive_replan(self) -> None:
        rt = self._new_rt(_build_multi_split_design())
        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk1 -period 100 -shift -capture
            add_clocks 0 clk2 -period 100 -shift -capture
            set_scan_enable se
            read_upf {
              create_power_domain PD_A -elements {u_ctrl_0 u_ctrl_1}
              create_power_domain PD_B -elements {u_dp_0 u_dp_1}
            } -inline
            set_system_mode analysis -ignore_errors
            """
        )

        all_split_flags = (
            "-single_clock_domain_chains",
            "-single_clock_edge_chains",
            "-single_power_domain_chains",
            "-single_cluster_chains",
            "-single_class_chains",
            "-single_attribute_set_chains",
        )
        # Verify every single_*_chains rule independently splits chains cleanly
        for flag, attr_getter in (
            ("-single_clock_domain_chains", lambda e: e.clock_domain),
            ("-single_clock_edge_chains", lambda e: e.clock_edge),
            ("-single_power_domain_chains", lambda e: e.power_domain),
            ("-single_cluster_chains", lambda e: e.cluster),
            ("-single_class_chains", lambda e: e.scan_class),
            ("-single_attribute_set_chains", lambda e: e.attribute_set),
        ):
            off_args = " ".join(f"{f} off" for f in all_split_flags if f != flag)
            rt.eval(
                f"""
                set_scan_insertion_options -chain_count 2 {off_args} {flag} on
                analyze_scan_chains
                """
            )
            chains = rt.dispatcher.last_scan_plan.all_chains
            self.assertEqual(len(chains), 2, f"Expected 2 split chains for {flag}")
            for ch in chains:
                vals = {attr_getter(e) for e in ch.elements}
                self.assertEqual(len(vals), 1, f"{flag} mixed attributes in {ch.name}: {vals}")

        vol = rt.eval("report_scan_volume -patterns 50")
        self.assertIn("total_scan_cells=4", vol)
        self.assertIn("est_shift_cycles_per_pattern=", vol)

    def test_64_mode_limit_families_enable_pins_lockups_and_guardrails(self) -> None:
        rt = self._new_rt(_build_multi_split_design())
        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk1 -period 100 -shift -capture
            add_clocks 0 clk2 -period 100 -shift -capture
            set_scan_signals -scan_in custom_si -scan_out custom_so -lockup custom_lk
            set_scan_pins 0 -scan_in pin_si0 -scan_out pin_so0
            set_lockup_options -insert on -cell_type flop -clock_domain on -edge on
            set_si_pipelining -si_stages 1 -so_stages 2 -pipeline_type negedge
            create_scan_chain_family fam_ctrl -chain_count 1 -filter u_ctrl -si_template csi_ -so_template cso_ -scan_enable se_ctrl
            """
        )

        # Verify getters reflect configured options
        self.assertIn("custom_si", rt.eval("get_scan_signals"))
        self.assertIn("pin_si0:pin_so0", rt.eval("get_scan_pins"))
        self.assertIn("flop", rt.eval("get_lockup_options"))
        self.assertIn("negedge", rt.eval("get_si_pipelining"))
        self.assertIn("fam_ctrl", rt.eval("report_scan_chain_families"))

        # Test 64-mode capacity limit: 64 modes succeed, 65th raises CMD-018
        for i in range(64):
            fam_opt = " -chain_families {fam_ctrl default}" if i == 0 else ""
            rt.eval(f"add_scan_mode m_{i}{fam_opt}")
        self.assertEqual(len(rt.session.scan_modes), 64)
        with self.assertRaises(TessentCommandError):
            rt.eval("add_scan_mode m_64")

        # Keep 2 modes for fast analysis test + verify family filtering & explicit scan_pins
        rt.eval("delete_scan_mode")
        rt.eval("add_scan_mode m_prod -chain_families {fam_ctrl default}")
        rt.eval("set_system_mode analysis -ignore_errors")
        rt.eval("analyze_scan_chains")
        chains = rt.dispatcher.last_scan_plan.all_chains
        ctrl_ch = [c for c in chains if c.family_name == "fam_ctrl"]
        self.assertEqual(len(ctrl_ch), 1)
        self.assertEqual(ctrl_ch[0].scan_in, "pin_si0")
        self.assertEqual(ctrl_ch[0].scan_enable, "se_ctrl")
        # Both cross-clock / default family chains respect signal templates
        def_ch = [c for c in chains if c.family_name == "default"]
        self.assertTrue(def_ch and def_ch[0].scan_in.startswith("custom_si"))

        # Mode guardrail: INSERTION> blocks set_scan_insertion_options and create_scan_chain_family
        rt.eval("insert_test_logic -scan off")
        with self.assertRaises(TessentModeError):
            rt.eval("set_scan_insertion_options -chain_count 4")
        with self.assertRaises(TessentModeError):
            rt.eval("create_scan_chain_family bad_fam")


if __name__ == "__main__":
    unittest.main()
