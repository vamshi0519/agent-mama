"""Phase 04 / Milestone M004 verification tests.

Validates Part 1 Hierarchical Design & Library IR structures, immutability
of value objects, HDL source spans, hierarchy traversal/validation, and lossless
JSON round-trip serialization.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
import unittest

from agent_mama.core import (
    BitRange,
    BitRef,
    CellDef,
    CellRole,
    DesignAbstraction,
    DesignIR,
    Instance,
    ModuleDef,
    Net,
    ParameterDef,
    PinDef,
    PinDirection,
    Port,
    TimingArc,
)
from agent_mama.errors import ElaborationError, SourceSpan


class TestPhase04ModelsPart1(unittest.TestCase):
    """Milestone M004 test suite."""

    def test_frozen_value_objects_and_invariants(self) -> None:
        br = BitRange(7, 0)
        self.assertEqual(br.width, 8)
        self.assertTrue(br.is_descending)
        self.assertEqual(br.indices, (7, 6, 5, 4, 3, 2, 1, 0))
        self.assertTrue(br.contains(3))
        self.assertFalse(br.contains(8))

        ref_bit = BitRef("data_bus", bit=3)
        self.assertFalse(ref_bit.is_constant)
        self.assertEqual(ref_bit.full_name, "data_bus[3]")

        ref_const = BitRef(const_val="0")
        self.assertTrue(ref_const.is_constant)
        self.assertEqual(ref_const.full_name, "1'b0")

        with self.assertRaises(FrozenInstanceError):
            ref_bit.bit = 4  # type: ignore[misc]
        with self.assertRaises(ElaborationError):
            BitRef()  # neither net_name nor const_val
        with self.assertRaises(ElaborationError):
            BitRef(const_val="W")
        with self.assertRaises(ElaborationError):
            BitRef(net_name="a", const_val="0")

    def test_cell_def_library_ir_and_json_roundtrip(self) -> None:
        sdff = CellDef(
            name="SDFFQX1",
            library="generic_lib",
            role=CellRole.SDFF,
            non_scan_equiv="DFFQX1",
            area=4.5,
            footprint="sdff",
            is_sequential=True,
            is_scan=True,
            ff_state_pins=("IQ", "IQN"),
            assertions=("assert_shift: SE == 1",),
            span=SourceSpan(file="cells.tcelllib", line=12, col=1),
            pins={
                "CK": PinDef(
                    name="CK",
                    direction=PinDirection.INPUT,
                    is_clock=True,
                ),
                "D": PinDef(
                    name="D",
                    direction=PinDirection.INPUT,
                    timing_arcs=(TimingArc(related_pin="CK", timing_type="setup_rising", setup_time=0.12),),
                ),
                "SI": PinDef(name="SI", direction=PinDirection.INPUT, is_scan_in=True),
                "SE": PinDef(name="SE", direction=PinDirection.INPUT, is_scan_enable=True),
                "Q": PinDef(
                    name="Q",
                    direction=PinDirection.OUTPUT,
                    function="IQ",
                    is_scan_out=True,
                    timing_arcs=(
                        TimingArc(
                            related_pin="CK",
                            timing_type="rising_edge",
                            rise_delay=(0.10, 0.15, 0.22),
                            fall_delay=(0.09, 0.14, 0.20),
                        ),
                    ),
                    attributes={"max_capacitance": 0.5},
                ),
            },
            attributes={"drive_strength": "X1"},
        )

        with self.assertRaises(FrozenInstanceError):
            sdff.pins["CK"].is_clock = False  # type: ignore[misc]

        payload = sdff.to_json()
        restored = CellDef.from_json(payload)
        self.assertEqual(restored, sdff)
        self.assertEqual(restored.pins["Q"].attr_dict()["max_capacitance"], 0.5)
        self.assertEqual(restored.span, SourceSpan(file="cells.tcelllib", line=12, col=1))

    def test_hierarchical_design_ir_traversal_and_roundtrip(self) -> None:
        core_mod = ModuleDef(
            name="core_blk",
            abstraction=DesignAbstraction.GATE,
            span=SourceSpan(file="core_blk.v", line=1, col=1),
            parameters={
                "WIDTH": ParameterDef(
                    name="WIDTH",
                    value=2,
                    span=SourceSpan(file="core_blk.v", line=2, col=5),
                )
            },
            ports={
                "clk": Port("clk", PinDirection.INPUT, span=SourceSpan("core_blk.v", 3, 5)),
                "din": Port("din", PinDirection.INPUT, bit_range=BitRange(1, 0)),
                "dout": Port("dout", PinDirection.OUTPUT),
            },
            nets={
                "clk": Net("clk"),
                "din": Net("din", bit_range=BitRange(1, 0)),
                "n_and": Net("n_and"),
                "dout": Net("dout"),
            },
            instances={
                "u_and0": Instance(
                    name="u_and0",
                    cell_or_module="AND2X1",
                    is_leaf_cell=True,
                    connections={
                        "A": (BitRef("din", bit=1),),
                        "B": (BitRef("din", bit=0),),
                        "Y": (BitRef("n_and"),),
                    },
                    span=SourceSpan("core_blk.v", 10, 3),
                ),
                "u_ff0": Instance(
                    name="u_ff0",
                    cell_or_module="SDFFQX1",
                    is_leaf_cell=True,
                    connections={
                        "CK": (BitRef("clk"),),
                        "D": (BitRef("n_and"),),
                        "SI": (BitRef(const_val="0"),),
                        "SE": (BitRef(const_val="0"),),
                        "Q": (BitRef("dout"),),
                    },
                    dont_touch=True,
                    span=SourceSpan("core_blk.v", 11, 3),
                ),
            },
        )

        top_mod = ModuleDef(
            name="chip_top",
            abstraction=DesignAbstraction.GATE,
            span=SourceSpan(file="chip_top.v", line=1, col=1),
            ports={
                "clk": Port("clk", PinDirection.INPUT),
                "in_bus": Port("in_bus", PinDirection.INPUT, bit_range=BitRange(1, 0)),
                "out_q": Port("out_q", PinDirection.OUTPUT),
            },
            nets={
                "clk": Net("clk"),
                "in_bus": Net("in_bus", bit_range=BitRange(1, 0)),
                "out_q": Net("out_q"),
            },
            instances={
                "u_core": Instance(
                    name="u_core",
                    cell_or_module="core_blk",
                    is_leaf_cell=False,
                    parameter_overrides={"WIDTH": 2},
                    connections={
                        "clk": (BitRef("clk"),),
                        "din": (BitRef("in_bus", bit=1), BitRef("in_bus", bit=0)),
                        "dout": (BitRef("out_q"),),
                    },
                    span=SourceSpan("chip_top.v", 8, 3),
                )
            },
        )

        design = DesignIR(
            top_module="chip_top",
            modules={"chip_top": top_mod, "core_blk": core_mod},
            design_libraries=["work"],
            timescale="1ns/1ps",
            attributes={"dft_ready": True},
        )

        self.assertEqual(design.validate_hierarchy(), [])
        paths = [p for p, _, _ in design.iter_hierarchy()]
        self.assertEqual(paths, ["u_core", "u_core/u_and0", "u_core/u_ff0"])

        ff_inst = design.resolve_instance("u_core/u_ff0")
        self.assertEqual(ff_inst.cell_or_module, "SDFFQX1")
        self.assertTrue(ff_inst.dont_touch)

        restored = DesignIR.from_json(design.to_json())
        self.assertEqual(restored, design)

    def test_hierarchy_validation_and_error_cases(self) -> None:
        bad_design = DesignIR(top_module="missing_top")
        self.assertIn("Missing top_module 'missing_top'.", bad_design.validate_hierarchy())
        with self.assertRaises(ElaborationError):
            bad_design.get_top_module()

        mod_a = ModuleDef(
            name="mod_a",
            ports={"p1": Port("p1", PinDirection.INPUT)},
            instances={
                "u_b": Instance(
                    name="u_b",
                    cell_or_module="mod_b",
                    is_leaf_cell=False,
                    connections={"bad_port": (BitRef(const_val="1"),)},
                )
            },
        )
        mod_b = ModuleDef(
            name="mod_b",
            ports={"p2": Port("p2", PinDirection.INPUT)},
            instances={
                "u_a": Instance(name="u_a", cell_or_module="mod_a", is_leaf_cell=False)
            },
        )
        cyclic = DesignIR(top_module="mod_a", modules={"mod_a": mod_a, "mod_b": mod_b})
        errs = cyclic.validate_hierarchy()
        self.assertTrue(any("Recursive instantiation cycle" in e for e in errs))
        self.assertTrue(any("unknown port 'bad_port'" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
