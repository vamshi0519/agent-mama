"""Phase 07 / Milestone M009 verification tests.

Validates CellLibraryRegistry multi-library loading, duplicate policies,
area-sorted role lookup, report_cell_models formatting, and 100% vendor-name-free
Boolean truth-table & attribute cell role classification.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    BooleanFunctionEvaluator,
    CellDef,
    CellLibraryRegistry,
    CellRole,
    PinDef,
    PinDirection,
)
from agent_mama.errors import LibraryError


def _comb_cell(name: str, inputs: tuple[str, ...], out_name: str, func: str, *, area: float = 1.0, dont_use: bool = False) -> CellDef:
    pins = {p: PinDef(p, PinDirection.INPUT) for p in inputs}
    pins[out_name] = PinDef(out_name, PinDirection.OUTPUT, function=func)
    return CellDef(name=name, pins=pins, area=area, dont_use=dont_use)


class TestPhase07LibraryRegistry(unittest.TestCase):
    """Milestone M009 test suite."""

    def test_opaque_and_misleading_combinational_cell_classification(self) -> None:
        reg = CellLibraryRegistry()
        cells = [
            _comb_cell("OPAQUE_TIE0", (), "Z", "1'b0"),
            _comb_cell("OPAQUE_TIE1", (), "Z", "1"),
            _comb_cell("MISLEADING_NAND_IS_BUF", ("I0",), "ZN", "I0"),
            _comb_cell("MISLEADING_DFF_IS_INV", ("P",), "Q", "P'"),
            _comb_cell("XYZ_001", ("A1", "A2"), "Y", "A1 A2"),  # implicit AND
            _comb_cell("XYZ_002", ("X", "Y"), "Z", "X + Y"),
            _comb_cell("XYZ_003", ("U", "V"), "W", "!(U * V)"),
            _comb_cell("XYZ_DEMORGAN_NAND", ("P0", "P1"), "OUT", "(!P0) | (!P1)"),
            _comb_cell("XYZ_004", ("A", "B"), "Y", "~(A | B)"),
            _comb_cell("XYZ_005", ("A", "B"), "Y", "A ^ B"),
            _comb_cell("XYZ_006", ("A", "B"), "Y", "!(A ^ B)"),
            _comb_cell("XYZ_MYSTERY_MUX", ("D1", "SEL", "D0"), "Z", "(!SEL & D0) || (SEL & D1)"),
            _comb_cell("XYZ_AOI", ("A", "B", "C"), "ZN", "!((A & B) | C)"),
            _comb_cell("XYZ_OAI", ("A", "B", "C"), "ZN", "!((A | B) & C)"),
        ]
        reg.register_cells(cells, library="vendor_x")

        expected = {
            "OPAQUE_TIE0": CellRole.TIE0,
            "OPAQUE_TIE1": CellRole.TIE1,
            "MISLEADING_NAND_IS_BUF": CellRole.BUF,
            "MISLEADING_DFF_IS_INV": CellRole.INV,
            "XYZ_001": CellRole.AND,
            "XYZ_002": CellRole.OR,
            "XYZ_003": CellRole.NAND,
            "XYZ_DEMORGAN_NAND": CellRole.NAND,
            "XYZ_004": CellRole.NOR,
            "XYZ_005": CellRole.XOR,
            "XYZ_006": CellRole.XNOR,
            "XYZ_MYSTERY_MUX": CellRole.MUX,
            "XYZ_AOI": CellRole.AOI,
            "XYZ_OAI": CellRole.OAI,
        }
        for cname, exp_role in expected.items():
            loaded = reg.get_cell(cname)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded.role, exp_role, f"Cell {cname} misclassified as {loaded.role}")

    def test_opaque_sequential_and_special_role_classification(self) -> None:
        reg = CellLibraryRegistry()
        cells = [
            CellDef(
                name="V_SEQ_01",
                ff_state_pins=("IQ", "IQN"),
                pins={"D": PinDef("D", PinDirection.INPUT), "CLK": PinDef("CLK", PinDirection.INPUT, is_clock=True), "Q": PinDef("Q", PinDirection.OUTPUT)},
            ),
            CellDef(
                name="V_SEQ_02",
                pins={
                    "D": PinDef("D", PinDirection.INPUT),
                    "SI": PinDef("SI", PinDirection.INPUT, is_scan_in=True),
                    "SE": PinDef("SE", PinDirection.INPUT, is_scan_enable=True),
                    "CLK": PinDef("CLK", PinDirection.INPUT, is_clock=True),
                    "Q": PinDef("Q", PinDirection.OUTPUT, is_scan_out=True),
                },
            ),
            CellDef(
                name="V_LAT_01",
                latch_state_pins=("IQ", "IQN"),
                pins={"D": PinDef("D", PinDirection.INPUT), "G": PinDef("G", PinDirection.INPUT), "Q": PinDef("Q", PinDirection.OUTPUT)},
            ),
            CellDef(
                name="V_ICG_01",
                attributes={"clock_gating_integrated_cell": "latch_posedge_precontrol"},
                pins={
                    "CK": PinDef("CK", PinDirection.INPUT, is_clock=True),
                    "E": PinDef("E", PinDirection.INPUT),
                    "SE": PinDef("SE", PinDirection.INPUT, is_test_enable=True),
                    "ECK": PinDef("ECK", PinDirection.OUTPUT),
                },
            ),
            CellDef(
                name="V_LOCK_L",
                latch_state_pins=("IQ", "IQN"),
                attributes={"is_lockup": True},
                pins={"D": PinDef("D", PinDirection.INPUT), "EN": PinDef("EN", PinDirection.INPUT), "Q": PinDef("Q", PinDirection.OUTPUT)},
            ),
            CellDef(
                name="V_LOCK_F",
                ff_state_pins=("IQ", "IQN"),
                attributes={"is_lockup": True, "cell_type": "lockup_flop"},
                pins={"D": PinDef("D", PinDirection.INPUT), "CK": PinDef("CK", PinDirection.INPUT, is_clock=True), "Q": PinDef("Q", PinDirection.OUTPUT)},
            ),
            CellDef(
                name="V_TRI_01",
                pins={"A": PinDef("A", PinDirection.INPUT), "OE": PinDef("OE", PinDirection.INPUT, is_output_enable=True), "Y": PinDef("Y", PinDirection.OUTPUT, three_state="!OE")},
            ),
            CellDef(name="V_RAM_01", attributes={"is_memory": True}),
            CellDef(name="V_PAD_01", attributes={"pad_type": "bidirectional"}),
            CellDef(name="V_KEEP_01", attributes={"bus_keeper": True}),
        ]
        reg.register_cells(cells, library="opaque_std")

        self.assertEqual(reg.get_cell("V_SEQ_01").role, CellRole.DFF)  # type: ignore[union-attr]
        self.assertEqual(reg.get_cell("V_SEQ_02").role, CellRole.SDFF)  # type: ignore[union-attr]
        self.assertTrue(reg.get_cell("V_SEQ_02").is_scan)  # type: ignore[union-attr]
        self.assertEqual(reg.get_cell("V_LAT_01").role, CellRole.DLAT)  # type: ignore[union-attr]
        self.assertEqual(reg.get_cell("V_ICG_01").role, CellRole.ICG)  # type: ignore[union-attr]
        self.assertEqual(reg.get_cell("V_LOCK_L").role, CellRole.LOCKUP_LATCH)  # type: ignore[union-attr]
        self.assertEqual(reg.get_cell("V_LOCK_F").role, CellRole.LOCKUP_FLOP)  # type: ignore[union-attr]
        self.assertEqual(reg.get_cell("V_TRI_01").role, CellRole.TRISTATE)  # type: ignore[union-attr]
        self.assertEqual(reg.get_cell("V_RAM_01").role, CellRole.RAM)  # type: ignore[union-attr]
        self.assertEqual(reg.get_cell("V_PAD_01").role, CellRole.PAD)  # type: ignore[union-attr]
        self.assertEqual(reg.get_cell("V_KEEP_01").role, CellRole.BUS_KEEPER)  # type: ignore[union-attr]

    def test_multi_library_policies_unloading_and_area_queries(self) -> None:
        reg = CellLibraryRegistry()
        c_big = _comb_cell("CELL_BUF_BIG", ("A",), "Y", "A", area=3.5)
        c_small = _comb_cell("CELL_BUF_SMALL", ("A",), "Y", "A", area=1.2)
        c_dontuse = _comb_cell("CELL_BUF_TINY_DU", ("A",), "Y", "A", area=0.5, dont_use=True)

        reg.register_cells([c_big, c_small, c_dontuse], library="lib_a")
        reg.register_cell(_comb_cell("CELL_INV_B", ("A",), "Y", "!A", area=1.0), library="lib_b")

        bufs = reg.find_cells_by_role(CellRole.BUF)
        self.assertEqual([c.name for c in bufs], ["CELL_BUF_SMALL", "CELL_BUF_BIG"])
        all_bufs = reg.find_cells_by_role("buf", include_dont_use=True)
        self.assertEqual(all_bufs[0].name, "CELL_BUF_TINY_DU")

        # Duplicate policies: no_overwrite and error.
        reg.set_cell_library_options(duplicate_policy="no_overwrite")
        kept = reg.register_cell(_comb_cell("CELL_INV_B", ("A",), "Y", "!A", area=9.9), library="lib_c")
        self.assertEqual(kept.area, 1.0)
        self.assertEqual(kept.library, "lib_b")

        reg.set_cell_library_options(duplicate_policy="error")
        with self.assertRaises(LibraryError):
            reg.register_cell(_comb_cell("CELL_INV_B", ("A",), "Y", "!A"), library="lib_c")

        # Selective library unloading keeps lib_b intact.
        removed = reg.delete_cell_library("lib_a")
        self.assertEqual(removed, 3)
        self.assertEqual(reg.list_libraries(), ["lib_b"])
        self.assertEqual(reg.cell_count, 1)

        report = reg.report_cell_models()
        self.assertIn("CELL_INV_B", report)
        self.assertIn("inv", report)

    def test_parser_hooks_and_error_handling(self) -> None:
        reg = CellLibraryRegistry()
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = Path(tmpdir) / "missing.tcelllib"
            with self.assertRaises(LibraryError):
                reg.read_cell_library(missing)

            dummy_lib = Path(tmpdir) / "custom.tcelllib"
            dummy_lib.write_text("// test", encoding="utf-8")
            with self.assertRaises(LibraryError):
                reg.read_cell_library(dummy_lib)

            reg.register_parser(
                "tcelllib",
                lambda path, lib: [_comb_cell("HOOK_XOR", ("A", "B"), "Z", "A ^ B")],
            )
            loaded = reg.read_cell_library(dummy_lib, library="hooked")
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].role, CellRole.XOR)
            self.assertEqual(loaded[0].library, "hooked")

        # Boolean evaluator edge cases
        ev = BooleanFunctionEvaluator("(A | !A) & B")
        self.assertEqual(ev.classify_combinational_role(), CellRole.BUF)
        with self.assertRaises(LibraryError):
            BooleanFunctionEvaluator("")


if __name__ == "__main__":
    unittest.main()
