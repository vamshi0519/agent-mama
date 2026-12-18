"""Phase 13 / Milestones M015-M017 Stage B Regression Tests.

Validates write_cell_library .tcelllib export & round-trip (M015),
report_cell_models / report_dft_cell_selection_mapping tabular output (M016),
and full Stage B mixed .tcelllib + .lib + .v regression across reference
fixtures (M017).
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    CellLibraryRegistry,
    CellRole,
    load_generic_stdcell_library,
    load_simulation_library_sources,
    lower_cell,
    register_liberty_parser,
    register_tcelllib_parser,
    verify_cell_equivalence,
    write_cell_library,
)
from agent_mama.errors import LibraryError

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


class TestPhase13StageBRegression(unittest.TestCase):
    """Milestones M015, M016, and M017 test suite."""

    def test_m015_write_cell_library_exports_valid_roundtrip_tcelllib(self) -> None:
        src_reg = CellLibraryRegistry()
        register_liberty_parser(src_reg)
        src_reg.read_liberty(FIXTURES_DIR / "generic_stdcell.lib", library="lib_src")
        src_reg.pair_scan_equivalents()

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "exported.tcelllib"
            write_cell_library(src_reg, out_path)
            self.assertTrue(out_path.is_file())

            # Refuses overwrite without replace=True.
            with self.assertRaises(LibraryError):
                write_cell_library(src_reg, out_path, replace=False)
            write_cell_library(src_reg, out_path, replace=True)

            # Reload exported .tcelllib into a brand-new registry and verify equivalence.
            dst_reg = CellLibraryRegistry()
            register_tcelllib_parser(dst_reg)
            reloaded = dst_reg.read_cell_library(out_path, library="reloaded")
            self.assertEqual(len(reloaded), src_reg.cell_count)

            for orig in src_reg.list_cells():
                got = dst_reg.get_cell(orig.name)
                self.assertIsNotNone(got)
                assert got is not None
                self.assertEqual(got.role, orig.role)
                self.assertEqual(got.is_sequential, orig.is_sequential)
                self.assertEqual(got.is_scan, orig.is_scan)
                self.assertEqual(got.scan_equiv, orig.scan_equiv)
                self.assertEqual(got.non_scan_equiv, orig.non_scan_equiv)
                sub = lower_cell(got)
                self.assertTrue(verify_cell_equivalence(got, sub))

    def test_m016_report_cell_models_and_dft_selection_tables(self) -> None:
        reg = CellLibraryRegistry()
        self.assertEqual(reg.cell_count, 0)  # Never auto-loads builtin stdcell!

        register_tcelllib_parser(reg)
        reg.read_cell_library(FIXTURES_DIR / "generic_stdcell.tcelllib", library="gen_tc")

        full_report = reg.report_cell_models()
        self.assertIn("Cell Models Report (24 cells across 1 libraries)", full_report)
        self.assertIn("Cell", full_report)
        self.assertIn("Scan Equiv", full_report)
        self.assertIn("GEN_DFF_R", full_report)
        self.assertIn("GEN_SDFF_R", full_report)

        sdff_only = reg.report_cell_models(role=CellRole.SDFF)
        self.assertIn("4 cells", sdff_only)
        self.assertIn("GEN_SDFF_SR", sdff_only)
        self.assertNotIn("GEN_NAND2", sdff_only)

        dft_report = reg.report_dft_cell_selection_mapping()
        self.assertIn("DFT Cell Selection Mapping Report", dft_report)
        self.assertIn("Selected Cell", dft_report)
        self.assertIn("GEN_ICG", dft_report)
        self.assertIn("GEN_LOCKUP_L", dft_report)
        self.assertIn("GEN_LOCKUP_F", dft_report)
        self.assertIn("Scan Equivalent Pairings (4 paired):", dft_report)

    def test_m017_mixed_tcelllib_liberty_verilog_stage_b_regression(self) -> None:
        reg = CellLibraryRegistry()
        register_tcelllib_parser(reg)
        register_liberty_parser(reg)

        # Load .tcelllib + .lib + .v in mixed combination with no_overwrite & replace.
        reg.read_cell_library(FIXTURES_DIR / "generic_stdcell.tcelllib", library="tc_base")
        reg.read_liberty(FIXTURES_DIR / "generic_stdcell.lib", library="lib_extra")
        load_simulation_library_sources(reg, [FIXTURES_DIR / "generic_stdcell.v"], library="v_sim")

        pairing = reg.pair_scan_equivalents()
        self.assertEqual(pairing.missing_scan_dffs, ())

        for role_alias in (
            "buf",
            "inv",
            "and2",
            "or2",
            "nand2",
            "nor2",
            "xor2",
            "xnor2",
            "mux2",
            "tristate",
            "tie0",
            "tie1",
            "icg",
            "lockup_latch",
            "lockup_flop",
        ):
            self.assertIsNotNone(reg.get_dft_cell(role_alias))

        # Lower and verify every cell loaded from all 3 formats cleanly.
        for fmt in ("tcelllib", "liberty", "verilog"):
            fmt_reg = CellLibraryRegistry()
            loaded = load_generic_stdcell_library(fmt_reg, fmt=fmt, library=f"opt_{fmt}")
            self.assertGreater(len(loaded), 10)
            for cell in fmt_reg.list_cells():
                sub = lower_cell(cell)
                self.assertTrue(
                    verify_cell_equivalence(cell, sub),
                    f"Lowering equivalence failed for {fmt}:{cell.name}",
                )


if __name__ == "__main__":
    unittest.main()
