"""Phase 72 / Milestone M092 verification tests.

Verifies Hierarchical Wrapper Cell Plugin (``WrapperPlugin``) & Retargeting:
- ``set_wrapper_analysis_options`` / ``get_wrapper_analysis_options``
- ``set_dedicated_wrapper_cell_options`` / ``get_dedicated_wrapper_cell_options``
- ``add_wrapper_exclusions`` / ``delete_wrapper_exclusions``
- ``set_wrapper_mode`` / ``get_wrapper_mode``
- ``analyze_wrapper_cells`` / ``report_wrapper_cells``: distinguishes
  ``SHARED`` (registered boundary flop within ``max_shared_depth``),
  ``DEDICATED`` (combinational pass-through or deep boundary cone), and
  ``EXCLUDED`` (clocks, resets, scan pins, explicit exclusions).
- **M092:** ``insert_wrapper_cells`` and ``create_dft_specification -sections Wrapper``
  + ``process_dft_specification`` insert dedicated boundary wrapper flops + bypass
  muxes (``GEN_MUX2``), wire ``wrp_int_en``/``wrp_ext_en``/``wsi``/``wso``/``wse``,
  synthesize separate ``internal`` and ``external`` ``ScanMode`` definitions, emit
  retargetable ``Core/Scan`` ``.tcd`` metadata, and store TSDB container
  ``instruments/<core>_<id>_wrapper.instrument/`` discoverable via
  ``get_tsdb_instrument_info``.
- ``patterns -scan_retargeting`` ``retarget_core_patterns`` & ``report_retargeting_mapping``:
  translates a core-level ``.patdb`` file + ``.tcd`` core file into a top-level
  ``.patdb`` with shifted chain bit offsets and asserted ``wrp_int_en=1``, ``wrp_ext_en=0``.
- Structural ``R``-family DRC checks (``R1``–``R5``).
"""

from __future__ import annotations

from array import array
import json
import tempfile
import unittest
from pathlib import Path

from agent_mama.atpg.pattern_io import read_patdb_patterns, write_patdb_patterns
from agent_mama.core import (
    BitRef,
    CellLibraryRegistry,
    DesignIR,
    Instance,
    ModuleDef,
    Net,
    Pattern,
    PatternSet,
    PinDirection,
    Port,
    ScanChain,
    ScanMode,
    load_generic_stdcell_library,
)
from agent_mama.core.tcd_engine import TcdManager
from agent_mama.dft import DrcEngine
from agent_mama.dft.drc_engine import DrcContext
from agent_mama.dft.plugins import (
    CoreInstanceMapping,
    DedicatedWrapperOptions,
    RetargetMapping,
    WrapperAnalysisOptions,
    WrapperPlugin,
    analyze_wrapper_design,
    evaluate_wrapper_r_rules,
    insert_wrapper_cells_on_design,
    retarget_core_pattern_set,
)
from agent_mama.shell import TessentShellRuntime


def _build_mixed_boundary_core(name: str = "crypto_core") -> DesignIR:
    """Build a gate-level core with:
    - ``clk``, ``rst_n`` (excluded control ports)
    - ``in_shared`` -> registered directly in ``u_in_reg`` (depth 1 -> SHARED)
    - ``in_comb`` -> drives combinational buffer chain -> ``u_deep_reg`` (depth 4) and comb path to ``out_comb`` (DEDICATED)
    - ``in_user_excl`` -> explicit exclusion port
    - ``out_reg`` <- ``Q`` of ``u_out_reg`` (depth 0 -> SHARED)
    - ``out_comb`` <- combinational ``AND2`` cone (DEDICATED)
    """
    mod = ModuleDef(name=name)
    for p, direction in (
        ("clk", PinDirection.INPUT),
        ("rst_n", PinDirection.INPUT),
        ("in_shared", PinDirection.INPUT),
        ("in_comb", PinDirection.INPUT),
        ("in_user_excl", PinDirection.INPUT),
        ("out_reg", PinDirection.OUTPUT),
        ("out_comb", PinDirection.OUTPUT),
    ):
        mod.add_port(Port(name=p, direction=direction))
        mod.add_net(Net(name=p))

    for n in ("n_b1", "n_b2", "n_b3", "n_reg_q", "n_deep_q", "n_uexcl_q"):
        mod.add_net(Net(name=n))

    # Shared input flop (D <- in_shared directly)
    mod.add_instance(
        Instance(
            name="u_in_reg",
            cell_or_module="GEN_DFF",
            is_leaf_cell=True,
            connections={
                "D": (BitRef(net_name="in_shared"),),
                "CK": (BitRef(net_name="clk"),),
                "Q": (BitRef(net_name="n_reg_q"),),
            },
        )
    )
    # Deep combinational chain (> max_shared_depth=2) -> DEDICATED for in_comb
    mod.add_instance(
        Instance(
            name="u_buf1",
            cell_or_module="GEN_BUF",
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="in_comb"),), "Y": (BitRef(net_name="n_b1"),)},
        )
    )
    mod.add_instance(
        Instance(
            name="u_buf2",
            cell_or_module="GEN_BUF",
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="n_b1"),), "Y": (BitRef(net_name="n_b2"),)},
        )
    )
    mod.add_instance(
        Instance(
            name="u_buf3",
            cell_or_module="GEN_BUF",
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="n_b2"),), "Y": (BitRef(net_name="n_b3"),)},
        )
    )
    mod.add_instance(
        Instance(
            name="u_deep_reg",
            cell_or_module="GEN_DFF",
            is_leaf_cell=True,
            connections={
                "D": (BitRef(net_name="n_b3"),),
                "CK": (BitRef(net_name="clk"),),
                "Q": (BitRef(net_name="n_deep_q"),),
            },
        )
    )
    # Combinational output cone -> out_comb (DEDICATED)
    mod.add_instance(
        Instance(
            name="u_comb_and",
            cell_or_module="GEN_AND2",
            is_leaf_cell=True,
            connections={
                "A": (BitRef(net_name="n_b1"),),
                "B": (BitRef(net_name="n_deep_q"),),
                "Y": (BitRef(net_name="out_comb"),),
            },
        )
    )
    # Registered output flop -> out_reg (SHARED)
    mod.add_instance(
        Instance(
            name="u_out_reg",
            cell_or_module="GEN_DFF",
            is_leaf_cell=True,
            connections={
                "D": (BitRef(net_name="n_reg_q"),),
                "CK": (BitRef(net_name="clk"),),
                "Q": (BitRef(net_name="out_reg"),),
            },
        )
    )
    # Explicit user exclusion target
    mod.add_instance(
        Instance(
            name="u_excl_reg",
            cell_or_module="GEN_DFF",
            is_leaf_cell=True,
            connections={
                "D": (BitRef(net_name="in_user_excl"),),
                "CK": (BitRef(net_name="clk"),),
                "Q": (BitRef(net_name="n_uexcl_q"),),
            },
        )
    )

    design = DesignIR(top_module=name, modules={name: mod})
    return design


def _make_lib() -> CellLibraryRegistry:
    lib = CellLibraryRegistry()
    load_generic_stdcell_library(lib)
    return lib


class TestPhase72WrapperPlugin(unittest.TestCase):
    def test_analyze_shared_vs_dedicated_and_exclusions(self) -> None:
        lib = _make_lib()
        design = _build_mixed_boundary_core()
        opts = WrapperAnalysisOptions(
            reuse_shared_cells=True,
            max_shared_depth=2,
            excluded_ports=["in_user_excl"],
        )
        rep = analyze_wrapper_design(
            design,
            cell_registry=lib,
            analysis_opts=opts,
            clocks=("clk",),
        )
        by_port = {p.port_name: p for p in rep.plans}
        self.assertEqual(by_port["clk"].kind, "EXCLUDED")
        self.assertEqual(by_port["rst_n"].kind, "EXCLUDED")
        self.assertEqual(by_port["in_user_excl"].kind, "EXCLUDED")
        self.assertEqual(by_port["in_shared"].kind, "SHARED")
        self.assertEqual(by_port["in_shared"].functional_target_instance, "u_in_reg")
        self.assertEqual(by_port["out_reg"].kind, "SHARED")
        self.assertEqual(by_port["out_reg"].functional_target_instance, "u_out_reg")
        self.assertEqual(by_port["in_comb"].kind, "DEDICATED")
        self.assertEqual(by_port["out_comb"].kind, "DEDICATED")

        # Disabling shared reuse promotes previously shared I/O to DEDICATED
        opts_no_share = WrapperAnalysisOptions(reuse_shared_cells=False, excluded_ports=["in_user_excl"])
        rep2 = analyze_wrapper_design(design, cell_registry=lib, analysis_opts=opts_no_share, clocks=("clk",))
        by_port2 = {p.port_name: p for p in rep2.plans}
        self.assertEqual(by_port2["in_shared"].kind, "DEDICATED")
        self.assertEqual(by_port2["out_reg"].kind, "DEDICATED")

    def test_insert_dual_scan_modes_and_tcd_m092(self) -> None:
        lib = _make_lib()
        design = _build_mixed_boundary_core("aes_core")
        rep = analyze_wrapper_design(design, cell_registry=lib, clocks=("clk",))
        scan_modes: dict[str, ScanMode] = {
            "internal": ScanMode(
                name="internal",
                mode_enable={"wrp_int_en": "1", "wrp_ext_en": "0"},
                chains=[
                    ScanChain(
                        name="aes_int_ch0",
                        scan_in="si0",
                        scan_out="so0",
                        scan_enable="se",
                        element_gate_ids=array("I", [0, 1, 2]),
                        mode_name="internal",
                        clock_domain="clk",
                    )
                ],
                is_internal=True,
            )
        }
        tcd_out = {}
        bundle = insert_wrapper_cells_on_design(
            design,
            rep,
            cell_registry=lib,
            scan_modes=scan_modes,
            tcd_core_out=tcd_out,
            design_id="wrapped",
        )
        top = design.get_top_module()
        # Wrapper control & scan boundary ports created
        for port_name in ("wrp_int_en", "wrp_ext_en", "wsi", "wso", "wse"):
            self.assertIn(port_name, top.ports)
        # Dedicated cells + bypass muxes inserted for combinational ports
        self.assertIn("u_wrap_in_in_comb", top.instances)
        self.assertIn("u_wrap_in_mux_in_comb", top.instances)
        self.assertIn("u_wrap_out_out_comb", top.instances)
        self.assertIn("u_wrap_out_mux_out_comb", top.instances)

        # Dual internal / external ScanMode entries
        self.assertIn("internal", scan_modes)
        self.assertIn("external", scan_modes)
        self.assertTrue(scan_modes["internal"].is_internal)
        self.assertFalse(scan_modes["external"].is_internal)
        self.assertEqual(scan_modes["internal"].mode_enable, {"wrp_int_en": "1", "wrp_ext_en": "0"})
        self.assertEqual(scan_modes["external"].mode_enable, {"wrp_ext_en": "1", "wrp_int_en": "0"})

        # Retargetable Core/Scan TCD structure
        tcd_core = bundle["tcd_core"]
        self.assertEqual(tcd_core.core_name, "aes_core")
        self.assertIn("internal", tcd_core.scan_modes)
        self.assertIn("external", tcd_core.scan_modes)
        self.assertEqual(tcd_core.scan_modes["internal"].mode_enables[0].pin, "wrp_int_en")
        self.assertEqual(tcd_core.scan_modes["external"].mode_enables[0].pin, "wrp_ext_en")

    def test_shell_end_to_end_wrapper_spec_tsdb_and_retargeting(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            tsdb_dir = tmp / "tsdb_outdir"
            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.dispatcher.session.design = _build_mixed_boundary_core("sub_core")
                rt.eval(f'set_tsdb_output_directory "{tsdb_dir.as_posix()}"')

                # Move to dft -scan analysis mode & configure wrapper options via shell commands
                rt.eval("set_context dft -scan")
                rt.eval("add_clocks 0 clk -period 100")
                rt.eval("set_system_mode analysis")

                out_opt = rt.eval("set_wrapper_analysis_options -shared on -max_depth 2")
                self.assertIn("shared=on", out_opt)
                out_ded = rt.eval("set_dedicated_wrapper_cell_options -input_cell_style WC_D1 -bypass_mux on")
                self.assertIn("WC_D1", out_ded)
                rt.eval("add_wrapper_exclusions in_user_excl")
                ana_json = json.loads(rt.eval("analyze_wrapper_cells -json"))
                self.assertEqual(ana_json["design_name"], "sub_core")
                self.assertGreaterEqual(ana_json["dedicated_input_count"], 1)
                self.assertGreaterEqual(ana_json["dedicated_output_count"], 1)
                self.assertGreaterEqual(ana_json["shared_count"], 2)

                # M092: create & process DftSpecification Wrapper section -> TSDB instrument + TCD
                spec_name = rt.eval("create_dft_specification -sections Wrapper")
                self.assertIn("DftSpecification", spec_name)
                self.assertIn("Wrapper", rt.eval("report_dft_specification"))
                proc_out = rt.eval("process_dft_specification")
                self.assertIn("sub_core", proc_out)

                tsdb_info = rt.eval("get_tsdb_instrument_info")
                self.assertIn("sub_core", tsdb_info)
                self.assertIn("wrapper", tsdb_info)
                wrapped_tcd_path = (
                    tsdb_dir
                    / "instruments"
                    / "sub_core_gate_wrapper.instrument"
                    / "sub_core_wrapper.tcd"
                )
                self.assertTrue(wrapped_tcd_path.is_file())
                treg = TcdManager()
                parsed_cores = treg.read_core_descriptions(wrapped_tcd_path)
                self.assertEqual(len(parsed_cores), 1)
                self.assertEqual(parsed_cores[0].core_name, "sub_core")
                self.assertIn("internal", parsed_cores[0].scan_modes)
                self.assertIn("external", parsed_cores[0].scan_modes)

                # Author core .patdb and retarget to top SoC in patterns -scan_retargeting context
                core_pat_path = tmp / "core_internal.patdb"
                out_pat_path = tmp / "top_retargeted.patdb"
                core_ps = PatternSet(
                    name="core_stuckat",
                    fault_type="SA0",
                    mode_name="internal",
                    pi_order=("in_shared", "in_comb"),
                    po_order=("out_reg", "out_comb"),
                    chain_order=("core_chain_0",),
                    patterns=[
                        Pattern(
                            pattern_id=0,
                            pattern_type="basic_scan",
                            pi_values="10",
                            po_expected="HL",
                            scan_loads={"core_chain_0": "10110"},
                            scan_unloads={"core_chain_0": "HLHHL"},
                            capture_clocks=("clk",),
                        )
                    ],
                )
                write_patdb_patterns(core_ps, patdb_path=core_pat_path)

                # Switch context cleanly and run patterns -scan_retargeting
                rt.eval("set_system_mode setup")
                rt.eval("set_context patterns -scan_retargeting")
                ret_json = json.loads(
                    rt.eval(
                        f'retarget_core_patterns -core_patdb "{core_pat_path.as_posix()}" '
                        f'-out_patdb "{out_pat_path.as_posix()}" -core_tcd "{wrapped_tcd_path.as_posix()}" '
                        f"-core_instance u_sub -top_chain top_ch0 -offset 4 -json"
                    )
                )
                self.assertEqual(ret_json["pattern_count"], 1)
                self.assertTrue(out_pat_path.is_file())

                top_ps = read_patdb_patterns(out_pat_path)
                self.assertEqual(len(top_ps.patterns), 1)
                top_pat = top_ps.patterns[0]
                # Core bits "10110" placed starting at bit offset 4 inside top_ch0
                self.assertIn("top_ch0", top_pat.scan_loads)
                self.assertEqual(top_pat.scan_loads["top_ch0"][4:9], "10110")
                self.assertEqual(top_pat.scan_unloads["top_ch0"][4:9], "HLHHL")
                # wrp_int_en asserted HIGH, wrp_ext_en LOW in top PI vector
                int_idx = top_ps.pi_order.index("wrp_int_en")
                ext_idx = top_ps.pi_order.index("wrp_ext_en")
                self.assertEqual(top_pat.pi_values[int_idx], "1")
                self.assertEqual(top_pat.pi_values[ext_idx], "0")

                rep_map = rt.eval("report_retargeting_mapping")
                self.assertIn("u_sub", rep_map)
                self.assertIn("wrp_int_en=1", rep_map)

                # Exercise delete_wrapper_exclusions and set_wrapper_mode
                rt.eval("set_context dft -scan")
                rt.eval("delete_wrapper_exclusions in_user_excl")
                self.assertIn("exclusions 0", rt.eval("get_wrapper_analysis_options"))
                self.assertIn("WC_D1", rt.eval("get_dedicated_wrapper_cell_options"))
                rt.eval("set_wrapper_mode external")
                self.assertEqual(rt.eval("get_wrapper_mode").strip(), "external")

    def test_wrapper_r_family_drc_rules(self) -> None:
        lib = _make_lib()
        design = _build_mixed_boundary_core("drc_core")
        rep = analyze_wrapper_design(design, cell_registry=lib, clocks=("clk",))
        # Insert without bypass mux -> triggers R2 & R3
        insert_wrapper_cells_on_design(
            design,
            rep,
            cell_registry=lib,
            dedicated_opts=DedicatedWrapperOptions(include_bypass_mux=False),
        )
        design.attributes["retargeting_config"] = {
            "core_name": "drc_core",
            "core_chain_count": 4,
            "top_chain_count": 2,
            "missing_mode_en": True,
        }
        ctx = DrcContext(
            design=design,
            cell_registry=lib,
            input_constraints={"wrp_int_en": "1", "wrp_ext_en": "1"},
        )
        rule_ids = {f.rule_id for f in evaluate_wrapper_r_rules(ctx)}
        self.assertEqual(rule_ids, {"R1", "R2", "R3", "R4", "R5"})

        # Also verify retarget_core_pattern_set API directly and WrapperPlugin DRC registration
        rt = TessentShellRuntime()
        engine: DrcEngine = rt.dispatcher.drc_engine
        self.assertIn("R1", engine._plugin_rules)
        self.assertIn("R5", engine._plugin_rules)
        self.assertEqual(engine.get_rule_spec("R1").family, "R")
        core_ps = PatternSet(
            name="c0",
            fault_type="SA0",
            mode_name="internal",
            pi_order=("a",),
            po_order=("y",),
            chain_order=("c_ch0",),
            patterns=[Pattern(pattern_id=0, pattern_type="basic_scan", pi_values="1", po_expected="H", scan_loads={"c_ch0": "11"}, scan_unloads={"c_ch0": "HL"})],
        )
        rmap = RetargetMapping(
            top_design="soc",
            top_pi_order=("wrp_int_en", "wrp_ext_en", "a"),
            top_po_order=("y",),
            top_chain_order=("soc_ch0",),
            core_mappings=(
                CoreInstanceMapping(
                    core_instance="u_c0",
                    core_name="c0",
                    chain_map={"c_ch0": ("soc_ch0", 2, 6)},
                    top_mode_enables={"wrp_int_en": "1", "wrp_ext_en": "0"},
                ),
            ),
        )
        rres = retarget_core_pattern_set(core_ps, rmap)
        self.assertEqual(rres.pattern_set.patterns[0].scan_loads["soc_ch0"][2:4], "11")


if __name__ == "__main__":
    unittest.main()
