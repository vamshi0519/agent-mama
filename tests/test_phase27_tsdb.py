"""Phase 27 / Milestone M033 verification tests.

Verifies the Tessent Shell Data Base (``tsdb_outdir/``) engine:
- All four container subtrees (``instruments/``, ``dft_inserted_designs/``,
  ``patterns/``, ``logic_test_cores/``), including `.tsdb_info`,
  `.design_source_dictionary`, `.v_interface`, `.tcd`, `.scandef`, `.icl`,
  `.pdl`, `.sdc`, `.vg`, `.patterns_spec_<pid>`, `simulation.data_dictionary`,
  `.flat.gz`, `.tcd.gz`, `.faults.gz`, and `.patdb`.
- Directory lifecycle (``set_tsdb_output_directory``, ``open_tsdb``,
  ``close_tsdb``, ``set_tsdb_search_directories``, ``get_tsdb_info``,
  ``get_tsdb_list``, ``verify_tsdb``, ``report_tsdb``).
- Duplicate-container conflict detection (``TSDB-001``, ``TSDB-002``) and
  stale-directory cleanup (``clean_tsdb``, ``delete_tsdb_data``, ``-replace``).
- Multi-pass handoff ``dft -scan`` -> ``patterns -scan`` via
  ``write_tsdb_data`` and ``read_design`` (``Milestone M033``).
"""

from __future__ import annotations

from array import array
from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    BitRef,
    CellLibraryRegistry,
    DesignAbstraction,
    DesignIR,
    Fault,
    FaultClass,
    FaultType,
    FlatGate,
    FlatModel,
    GENERIC_LIBERTY_TEXT,
    GateType,
    Instance,
    ModuleDef,
    Net,
    Pattern,
    PatternSet,
    PatternType,
    PinDirection,
    Port,
    ScanChain,
    ScanMode,
    TsdbManager,
    load_generic_stdcell_library,
)
from agent_mama.errors import TessentModeError, TsdbError
from agent_mama.shell import TessentShellRuntime


def _sample_scan_artifacts() -> tuple[DesignIR, dict[str, ScanMode], FlatModel, list[Fault], PatternSet]:
    mod = ModuleDef(
        name="core_top",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port(name="clk", direction=PinDirection.INPUT),
            "d": Port(name="d", direction=PinDirection.INPUT),
            "se": Port(name="se", direction=PinDirection.INPUT),
            "si": Port(name="si", direction=PinDirection.INPUT),
            "so": Port(name="so", direction=PinDirection.OUTPUT),
        },
        nets={
            "clk": Net(name="clk"),
            "d": Net(name="d"),
            "se": Net(name="se"),
            "si": Net(name="si"),
            "so": Net(name="so"),
        },
        instances={
            "u_ff0": Instance(
                name="u_ff0",
                cell_or_module="GEN_SDFF",
                connections={
                    "CK": (BitRef("clk"),),
                    "D": (BitRef("d"),),
                    "SE": (BitRef("se"),),
                    "SI": (BitRef("si"),),
                    "Q": (BitRef("so"),),
                },
            )
        },
    )
    ir = DesignIR(top_module="core_top", modules={"core_top": mod})
    modes = {
        "scan_mode0": ScanMode(
            name="scan_mode0",
            mode_enable={"edt_en": "1"},
            chains=[
                ScanChain(
                    name="ch0",
                    scan_in="si",
                    scan_out="so",
                    scan_enable="se",
                    element_gate_ids=array("I", [1]),
                )
            ],
        )
    }
    fm = FlatModel(
        design_name="core_top",
        gates=[
            FlatGate(0, GateType.PI, "clk", fanins=(), fanouts=(1,), hier_instance="clk"),
            FlatGate(
                1,
                GateType.DFF,
                "u_ff0",
                fanins=(0,),
                fanouts=(),
                hier_instance="u_ff0",
                cell_name="GEN_SDFF",
            ),
        ],
        pi_ids=array("I", [0]),
        dff_ids=array("I", [1]),
        hier_to_gate_id={"clk": 0, "u_ff0": 1},
    )
    faults = [
        Fault(0, 1, 0, "u_ff0/Q", FaultType.SA0, FaultClass.DS),
        Fault(1, 1, 0, "u_ff0/Q", FaultType.SA1, FaultClass.DS),
    ]
    pats = PatternSet(
        name="edt_patterns",
        fault_type=FaultType.SA0,
        pi_order=("clk", "d", "se", "si"),
        po_order=("so",),
        chain_order=("ch0",),
        patterns=[
            Pattern(
                pattern_id=0,
                pattern_type=PatternType.BASIC_SCAN,
                pi_values="0100",
                po_expected="1",
                scan_loads={"ch0": "1"},
                scan_unloads={"ch0": "1"},
            )
        ],
    )
    return ir, modes, fm, faults, pats


class TestPhase27Tsdb(unittest.TestCase):
    """Milestone M033 TSDB engine and multi-pass handoff test suite."""

    def test_tsdb_directory_lifecycle_and_all_four_container_types(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tsdb_root = Path(tmpdir) / "tsdb_outdir"
            ir, modes, fm, faults, pats = _sample_scan_artifacts()
            reg = CellLibraryRegistry()
            load_generic_stdcell_library(reg)

            mgr = TsdbManager()
            mgr.set_tsdb_output_directory(tsdb_root)
            mgr.open_tsdb()
            info = mgr.write_tsdb_data(
                ir,
                design_id="scan_gate",
                context="dft -scan",
                scan_modes=modes,
                flat_model=fm,
                faults=faults,
                pattern_set=pats,
                instruments=[{"type": "edt", "instance": "u_edt_0"}],
                pattern_id=1,
                atpg_mode="edt",
                cell_registry=reg,
            )

            # Verify all 4 container hierarchies and exact artifact filenames
            dft_dir = tsdb_root / "dft_inserted_designs" / "core_top_scan_gate.dft_inserted_design"
            self.assertEqual(info.path, dft_dir)
            for fname in (
                "core_top_scan_gate.tsdb_info",
                "core_top_scan_gate.design_source_dictionary",
                "core_top_scan_gate.v_interface",
                "core_top_scan_gate.tcd",
                "core_top_scan_gate.scandef",
                "core_top_scan_gate.icl",
                "core_top_scan_gate.pdl",
                "core_top_scan_gate.sdc",
                "core_top_scan_gate.vg",
            ):
                self.assertTrue((dft_dir / fname).is_file(), f"Missing {fname}")

            inst_dir = tsdb_root / "instruments" / "core_top_scan_gate_edt.instrument"
            self.assertTrue((inst_dir / "core_top_scan_gate_edt.tsdb_info").is_file())
            self.assertTrue((inst_dir / "edt.tcd").is_file())

            pat_spec = tsdb_root / "patterns" / "core_top_scan_gate.patterns_spec_1"
            pat_dir = tsdb_root / "patterns" / "core_top_scan_gate.patterns_1"
            self.assertTrue(pat_spec.is_file())
            self.assertTrue((pat_dir / "simulation.data_dictionary").is_file())

            ltc_dir = tsdb_root / "logic_test_cores" / "core_top.logic_test_core" / "core_top.atpg_mode_edt"
            for gz in ("core_top.flat.gz", "core_top.tcd.gz", "core_top.faults.gz", "core_top.patdb"):
                self.assertTrue((ltc_dir / gz).is_file(), f"Missing {gz}")

            ok, issues = mgr.verify_tsdb()
            self.assertTrue(ok, f"Unexpected verify_tsdb issues: {issues}")
            self.assertEqual(len(mgr.get_tsdb_info(design_name="core_top")), 4)
            self.assertEqual(len(mgr.get_tsdb_list(kind="dft_inserted_design")), 1)
            self.assertIn("core_top", mgr.report_tsdb())
            mgr.close_tsdb()

    def test_duplicate_container_conflict_and_stale_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            tsdb_a = root / "tsdb_a"
            tsdb_b = root / "tsdb_b"
            ir, modes, fm, faults, pats = _sample_scan_artifacts()
            reg = CellLibraryRegistry()
            load_generic_stdcell_library(reg)

            mgr_a = TsdbManager(output_dir=tsdb_a)
            mgr_a.write_tsdb_data(ir, design_id="id0", scan_modes=modes, cell_registry=reg)

            # Without replace=True -> raises TSDB-001 on same TSDB container
            with self.assertRaises(TsdbError) as dup_same:
                mgr_a.write_tsdb_data(ir, design_id="id0", scan_modes=modes, cell_registry=reg)
            self.assertEqual(dup_same.exception.code, "TSDB-001")

            # Stale temp file & stale marker inside existing container removed when -replace is passed
            dft_a = tsdb_a / "dft_inserted_designs" / "core_top_id0.dft_inserted_design"
            stale_marker = dft_a / "stale_artifact.tmp"
            stale_marker.write_text("stale", encoding="utf-8")
            mgr_a.write_tsdb_data(
                ir, design_id="id0", scan_modes=modes, cell_registry=reg, replace=True
            )
            self.assertFalse(stale_marker.exists())

            # Create colliding (core_top, id0) in tsdb_b and add tsdb_a as search path -> TSDB-002 on write/read!
            mgr_b_iso = TsdbManager(output_dir=tsdb_b)
            mgr_b_iso.write_tsdb_data(ir, design_id="id0", scan_modes=modes, cell_registry=reg)

            mgr_search = TsdbManager(output_dir=tsdb_b, search_dirs=[tsdb_a])
            with self.assertRaises(TsdbError) as dup_read:
                mgr_search.read_design("core_top", design_id="id0", cell_registry=reg)
            self.assertEqual(dup_read.exception.code, "TSDB-002")

            # Removing duplicate from tsdb_b cleanly via delete_tsdb_data resolves ambiguity
            mgr_search.delete_tsdb_data(design_name="core_top", design_id="id0")
            res = mgr_search.read_design("core_top", design_id="id0", cell_registry=reg)
            self.assertEqual(res.design.top_module, "core_top")

            # clean_tsdb cleans all containers in output dir
            mgr_a.clean_tsdb(design_name="core_top")
            self.assertEqual(mgr_a.get_tsdb_list(), [])

    def test_m033_multipass_dft_scan_to_patterns_scan_handoff(self) -> None:
        design_src = """
        module handoff_top (
            input  logic clk,
            input  logic a,
            input  logic b,
            input  logic se,
            input  logic si,
            output logic y
        );
            wire w_and;
            GEN_AND2 u_g0 (.A(a), .B(b), .Y(w_and));
            GEN_DFF  u_ff (.CK(clk), .D(w_and), .Q(y));
        endmodule
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_file = root / "std.lib"
            lib_file.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            rtl_file = root / "handoff_top.v"
            rtl_file.write_text(design_src, encoding="utf-8")
            tsdb_dir = root / "tsdb_outdir"

            # ---------------- Pass 1: dft -scan insertion ----------------
            with TessentShellRuntime() as sh1:
                sh1.session.set_screen_display(False)
                sh1.eval(
                    f"""
                    set_tsdb_output_directory "{tsdb_dir.as_posix()}"
                    set_context dft -scan
                    read_liberty "{lib_file.as_posix()}"
                    read_verilog "{rtl_file.as_posix()}" -format v
                    set_current_design handoff_top
                    set_system_mode analysis
                    set_system_mode insertion
                    replace_instances u_ff -new_cell GEN_SDFF
                    create_connections u_ff/SE se
                    create_connections u_ff/SI si
                    """
                )
                _, modes, fm, faults, pats = _sample_scan_artifacts()
                sh1.session.scan_modes = modes
                sh1.session.flat_model = fm
                sh1.session.faults = faults
                sh1.session.pattern_set = pats
                sh1.eval("write_tsdb_data -design_id gate1 -atpg_mode edt")
                self.assertFalse(sh1.session.unsaved_modules)

            # ---------------- Pass 2: fresh patterns -scan ATPG session ----------------
            with TessentShellRuntime() as sh2:
                sh2.session.set_screen_display(False)
                sh2.eval(
                    f"""
                    set_tsdb_output_directory "{tsdb_dir.as_posix()}"
                    set_context patterns -scan
                    read_liberty "{lib_file.as_posix()}"
                    """
                )
                # read_design is strictly SETUP> mode only; read succeeds in SETUP>
                cpath = sh2.eval("read_design handoff_top -design_id gate1 -atpg_mode edt")
                self.assertIn("handoff_top_gate1.dft_inserted_design", cpath)
                self.assertEqual(sh2.session.design.top_module, "handoff_top")
                self.assertEqual(
                    sh2.session.design.get_top_module().instances["u_ff"].cell_or_module,
                    "GEN_SDFF",
                )
                self.assertIn("scan_mode0", sh2.session.scan_modes)
                self.assertIsNotNone(sh2.session.flat_model)
                self.assertEqual(len(sh2.session.faults), 2)
                self.assertIsNotNone(sh2.session.pattern_set)

                # Mode check: read_design in ANALYSIS> must fail with MODE-001
                sh2.eval("set_system_mode analysis")
                with self.assertRaises(TessentModeError) as m_err:
                    sh2.eval("read_design handoff_top -design_id gate1")
                self.assertEqual(m_err.exception.code, "MODE-001")

                self.assertEqual(sh2.eval("verify_tsdb"), "PASS")
                self.assertIn("gate1", sh2.eval("get_tsdb_design_info -design_name handoff_top"))


if __name__ == "__main__":
    unittest.main()
