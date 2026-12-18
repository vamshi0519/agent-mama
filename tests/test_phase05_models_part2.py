"""Phase 05 / Milestone M005 verification tests.

Validates Part 2 Flattened Primitive, Scan, Fault, Pattern, and DRC IR models,
array-backed IDs, __slots__ memory efficiency, 25k-gate topological scaling,
Tessent fault coverage calculations, and JSON round-trip serialization.
"""

from __future__ import annotations

from array import array
import time
import unittest

from agent_mama.core import (
    DrcViolation,
    Fault,
    FaultClass,
    FaultStatistics,
    FaultType,
    FlatGate,
    FlatModel,
    GateType,
    Pattern,
    PatternSet,
    PatternType,
    ScanChain,
    ScanElement,
    ScanMode,
)
from agent_mama.errors import FlatteningError, SourceSpan


class TestPhase05ModelsPart2(unittest.TestCase):
    """Milestone M005 test suite."""

    def test_all_gate_types_and_topo_levelization(self) -> None:
        fm = FlatModel(design_name="all_prims")
        pi_a = fm.add_gate(GateType.PI, "a", hier_pin="a")
        pi_b = fm.add_gate(GateType.PI, "b", hier_pin="b")
        pi_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
        t0 = fm.add_gate(GateType.TIE0, "tie0")
        inv_a = fm.add_gate(GateType.INV, "u_inv", fanins=(pi_a,))
        and0 = fm.add_gate(GateType.AND, "u_and", fanins=(inv_a, pi_b))
        mux0 = fm.add_gate(GateType.MUX, "u_mux", fanins=(t0, and0, pi_a))
        dff0 = fm.add_gate(
            GateType.DFF,
            "u_ff",
            fanins=(mux0, pi_clk),
            hier_instance="u_ff",
            cell_name="DFFQX1",
            clock_polarity=1,
        )
        buf0 = fm.add_gate(GateType.BUF, "u_buf", fanins=(dff0,))
        po_q = fm.add_gate(GateType.PO, "q", fanins=(buf0,), hier_pin="q")

        # Smoke-register remaining primitive variants in GateType.
        for gt in (
            GateType.DLAT,
            GateType.OR,
            GateType.NAND,
            GateType.NOR,
            GateType.XOR,
            GateType.XNOR,
            GateType.TSD,
            GateType.BUS,
            GateType.ZHOLD,
            GateType.TIE1,
            GateType.TIEX,
            GateType.RAM,
        ):
            fm.add_gate(gt, f"prim_{gt.value}")

        topo = fm.compute_topo_order()
        self.assertIsInstance(topo, array)
        self.assertEqual(len(topo), fm.gate_count)
        self.assertEqual(list(fm.pi_ids), [pi_a, pi_b, pi_clk])
        self.assertEqual(list(fm.po_ids), [po_q])
        self.assertEqual(list(fm.dff_ids), [dff0])

        # Verify combinational ordering & levels: pi_a(0) -> inv_a(1) -> and0(2) -> mux0(3),
        # and dff0 acts as a level-0 sequential boundary feeding buf0(1) -> po_q(2).
        pos = {gid: idx for idx, gid in enumerate(topo)}
        self.assertLess(pos[pi_a], pos[inv_a])
        self.assertLess(pos[inv_a], pos[and0])
        self.assertLess(pos[and0], pos[mux0])
        self.assertLess(pos[dff0], pos[buf0])
        self.assertLess(pos[buf0], pos[po_q])
        self.assertEqual(fm.gate_levels[inv_a], 1)
        self.assertEqual(fm.gate_levels[and0], 2)
        self.assertEqual(fm.gate_levels[mux0], 3)
        self.assertEqual(fm.gate_levels[buf0], 1)
        self.assertEqual(fm.gate_levels[po_q], 2)

        restored = FlatModel.from_json(fm.to_json())
        self.assertEqual(restored, fm)
        self.assertIsInstance(restored.topo_order, array)

    def test_invalid_fanin_and_combinational_loop_handling(self) -> None:
        bad = FlatModel(design_name="bad")
        bad.add_gate(GateType.BUF, "u0", fanins=(99,))
        with self.assertRaises(FlatteningError):
            bad.rebuild_fanouts()

        # Combinational cycle must not hang compute_topo_order.
        cyc = FlatModel(design_name="cyc")
        g0 = cyc.add_gate(GateType.INV, "g0")
        g1 = cyc.add_gate(GateType.INV, "g1", fanins=(g0,))
        cyc.gates[g0].fanins = (g1,)
        order = cyc.compute_topo_order()
        self.assertEqual(len(order), 2)

    def test_slots_memory_efficiency_and_large_netlist_scale(self) -> None:
        # Confirm zero per-instance __dict__ on memory-critical classes.
        sample_objs = (
            FlatGate(0, GateType.PI, "pi0"),
            FlatModel("m"),
            ScanElement(0, "u_ff", "SDFF"),
            ScanChain("c0", "si", "so"),
            ScanMode("internal"),
            Fault(0, 0, 0, "u_ff/Q", FaultType.SA0),
            Pattern(0),
            PatternSet("pset"),
            DrcViolation("C1-1", "C1", "C", "Error", "msg"),
        )
        for obj in sample_objs:
            self.assertFalse(hasattr(obj, "__dict__"), f"{type(obj).__name__} should use __slots__")

        # 25,000-gate netlist scale + 50,000 fault objects smoke benchmark.
        large = FlatModel(design_name="scale_25k")
        prev = large.add_gate(GateType.PI, "in0")
        for i in range(1, 24999):
            gtype = GateType.DFF if (i % 500 == 0) else GateType.BUF
            prev = large.add_gate(gtype, f"g_{i}", fanins=(prev,))
        large.add_gate(GateType.PO, "out0", fanins=(prev,))

        t0 = time.perf_counter()
        order = large.compute_topo_order()
        elapsed = time.perf_counter() - t0
        self.assertEqual(len(order), 25000)
        self.assertLess(elapsed, 2.0)

        faults = [
            Fault(i, i // 2, 0, f"g_{i // 2}/Y", FaultType.SA0 if i % 2 == 0 else FaultType.SA1)
            for i in range(50000)
        ]
        self.assertEqual(len(faults), 50000)

    def test_scan_fault_pattern_and_drc_models(self) -> None:
        chain = ScanChain(
            name="chain_0",
            scan_in="si0",
            scan_out="so0",
            scan_enable="se",
            element_gate_ids=array("I", [10, 11, 12]),
            lockup_count=1,
        )
        self.assertEqual(chain.length, 3)
        mode = ScanMode(name="internal", mode_enable={"test_mode": "1"}, chains=[chain])
        restored_mode = ScanMode.from_dict(mode.to_dict())
        self.assertEqual(restored_mode, mode)
        self.assertIsInstance(restored_mode.chains[0].element_gate_ids, array)

        elem = ScanElement(
            gate_id=15,
            hier_instance="u_core/u_nonscan",
            cell_name="DFFQX1",
            is_non_scannable=True,
            is_non_scannable_reason="missing_scan_model",
            non_scan_class="TIE0",
        )
        self.assertEqual(ScanElement.from_dict(elem.to_dict()), elem)

        # Fault statistics calculation:
        # 4 DS (weight 1), 2 PT (weight 1 -> +1.0 credit), 1 RE (excluded), 1 AU.PC, 2 UC -> total 10, testable 9.
        # Effective detected = 4 + 1.0 = 5.0 -> FC = 50.0%, TC = 5/9 = 55.56%, ATPG Eff = (5+1+1)/10 = 70.0%
        fault_list = [
            *[Fault(i, i, 0, f"n{i}", FaultType.SA0, FaultClass.DS) for i in range(4)],
            *[Fault(4 + i, 4 + i, 0, f"n{4+i}", FaultType.SA1, FaultClass.PT) for i in range(2)],
            Fault(6, 6, 0, "n6", FaultType.SA0, FaultClass.RE),
            Fault(7, 7, 0, "n7", FaultType.SA0, FaultClass.AU_PC),
            Fault(8, 8, 0, "n8", FaultType.SA0, FaultClass.UC),
            Fault(9, 9, 0, "n9", FaultType.SA1, FaultClass.ND),
        ]
        stats = FaultStatistics.from_faults(fault_list, possible_credit=0.5)
        self.assertEqual(stats.total_faults, 10)
        self.assertEqual(stats.testable_faults, 9)
        self.assertEqual(stats.detected_faults, 4)
        self.assertEqual(stats.fault_coverage_pct, 50.0)
        self.assertEqual(stats.test_coverage_pct, 55.56)
        self.assertEqual(stats.atpg_effectiveness_pct, 70.0)

        empty_stats = FaultStatistics.from_faults([])
        self.assertEqual(empty_stats.total_faults, 0)
        self.assertEqual(empty_stats.test_coverage_pct, 0.0)

        pset = PatternSet(
            name="scan_sa_pats",
            fault_type=FaultType.SA0,
            pi_order=("in0", "in1"),
            po_order=("out0",),
            chain_order=("chain_0",),
            patterns=[
                Pattern(
                    pattern_id=0,
                    pattern_type=PatternType.CHAIN_TEST,
                    pi_values="00",
                    po_expected="X",
                    scan_loads={"chain_0": "0011"},
                    scan_unloads={"chain_0": "0011"},
                    cycles=4,
                ),
                Pattern(
                    pattern_id=1,
                    pattern_type=PatternType.BASIC_SCAN,
                    pi_values="10",
                    po_expected="1",
                    scan_loads={"chain_0": "101"},
                    scan_unloads={"chain_0": "010"},
                    capture_clocks=("clk",),
                    procedure_name="capture",
                ),
            ],
        )
        self.assertEqual(pset.pattern_count, 2)
        self.assertEqual(PatternSet.from_json(pset.to_json()), pset)

        viol = DrcViolation(
            occurrence_id="C1-1",
            rule_id="C1",
            family="C",
            severity="Error",
            message="Clock clk cannot be held off",
            hier_instance="u_ff0",
            hier_pin="CK",
            gate_id=10,
            clock_name="clk",
            cone_gate_ids=(2, 5, 10),
            span=SourceSpan("top.v", 20, 4),
        )
        self.assertEqual(DrcViolation.from_dict(viol.to_dict()), viol)


if __name__ == "__main__":
    unittest.main()
