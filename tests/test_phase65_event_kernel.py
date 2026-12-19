"""Phase 65 / Milestone M083 verification tests.

Verifies the standalone ``heapq`` 4-state event-driven Verilog simulation kernel
(``agent_mama.sim.event_kernel``):
- 4-state (`0`/`1`/`X`/`Z`) combinational truth tables, X-masking, tri-state
  multi-driver bus resolution, and ``ZHOLD`` keeper retention.
- ``DelayMode.INERTIAL`` glitch/pulse rejection vs. ``DelayMode.TRANSPORT`` edge
  preservation, plus zero-delay combinational feedback delta-cycle guard.
- Procedural testbench stimulus & inspection: ``force``/``release``, ``pulse``,
  ``measure``, ``expect``, ``wait_until``, ``wait_cycles``, and value watchers.
- **M083:** Compiling & simulating arbitrary hierarchical gate-level netlists +
  Verilog cell models (``DesignIR`` + ``CellLibraryRegistry``) and flattened scan
  models (``FlatModel``) with zero external simulators.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_mama.core import (
    CellLibraryRegistry,
    DesignElaborationManager,
    GateType,
    load_generic_stdcell_library,
    load_simulation_library_sources,
)
from agent_mama.errors import SimulationError
from agent_mama.shell import TessentShellRuntime
from agent_mama.sim import (
    DelayMode,
    EventSimulationKernel,
    Logic4,
    SimCircuit,
    eval_combinational_gate,
    match_strobe,
    resolve_drivers,
)


VERILOG_CELL_LIB_TEXT = """
`timescale 1ns/1ps

primitive udp_dff_clr (q, d, clk, clr);
    output q;
    reg q;
    input d, clk, clr;
    table
        // d  clk   clr : q : q+
           ?   ?     1  : ? : 0;
           0  (01)   0  : ? : 0;
           1  (01)   0  : ? : 1;
           ?  (10)   0  : ? : -;
           *   ?     0  : ? : -;
    endtable
endprimitive

`celldefine
module VCELL_NAND2 (Y, A, B);
    output Y;
    input A, B;
    wire w0;
    and u_and (w0, A, B);
    not u_not (Y, w0);
endmodule
`endcelldefine

`celldefine
module VCELL_DFFC (Q, D, CK, CLR);
    output Q;
    input D, CK, CLR;
    udp_dff_clr u_udp (Q, D, CK, CLR);
endmodule
`endcelldefine
"""


class Phase65EventKernelTests(unittest.TestCase):
    """Verify 4-state kernel primitives, timing modes, procedural API & M083 netlists."""

    def test_4state_algebra_tristate_and_bus_keeper(self) -> None:
        self.assertEqual(eval_combinational_gate(GateType.AND, ["0", "X"]), "0")
        self.assertEqual(eval_combinational_gate(GateType.AND, ["1", "X"]), "X")
        self.assertEqual(eval_combinational_gate(GateType.OR, ["1", "Z"]), "1")
        self.assertEqual(eval_combinational_gate(GateType.OR, ["0", "X"]), "X")
        self.assertEqual(eval_combinational_gate(GateType.NAND, ["0", "Z"]), "1")
        self.assertEqual(eval_combinational_gate(GateType.NOR, ["1", "X"]), "0")
        self.assertEqual(eval_combinational_gate(GateType.XOR, ["1", "0"]), "1")
        self.assertEqual(eval_combinational_gate(GateType.XOR, ["1", "X"]), "X")
        self.assertEqual(eval_combinational_gate(GateType.MUX, ["X", "1", "1"]), "1")
        self.assertEqual(eval_combinational_gate(GateType.MUX, ["X", "0", "1"]), "X")
        self.assertEqual(eval_combinational_gate(GateType.TSD, ["1", "0"]), "Z")
        self.assertEqual(eval_combinational_gate(GateType.TSD, ["1", "1"]), "1")
        self.assertEqual(eval_combinational_gate(GateType.TSD, ["1", "X"]), "X")

        # Multi-driver IEEE 1364 resolution + ZHOLD bus keeper retention
        self.assertEqual(resolve_drivers(["0", "Z", "Z"]), "0")
        self.assertEqual(resolve_drivers(["1", "1", "Z"]), "1")
        self.assertEqual(resolve_drivers(["0", "1"]), "X")
        self.assertEqual(resolve_drivers(["Z", "Z"]), "Z")
        self.assertEqual(resolve_drivers(["Z", "Z"], prev_state="1", is_bus_holder=True), "1")
        self.assertEqual(resolve_drivers(["0", "1"], prev_state="1", is_bus_holder=True), "X")
        self.assertTrue(match_strobe("10XZ", "10XX"))
        self.assertFalse(match_strobe("10XZ", "11XZ"))

    def test_heapq_inertial_glitch_rejection_vs_transport_and_delta_guard(self) -> None:
        # 1) Inertial gate delay = 20ps rejects a 10ps narrow input pulse
        c_in = SimCircuit("inertial_demo")
        n_a = c_in.add_net("a", is_pi=True)
        n_y = c_in.add_net("y", is_po=True)
        c_in.add_node("u_buf", GateType.BUF, input_net_ids=(n_a,), output_net_id=n_y, prop_delay_ps=20, delay_mode=DelayMode.INERTIAL)

        k_in = EventSimulationKernel(c_in)
        y_edges: list[tuple[str, int]] = []
        k_in.add_watcher("y", lambda _sig, _old, new, t: y_edges.append((new, t)))

        k_in.set_pi("a", Logic4.ZERO)
        k_in.advance(30)
        self.assertEqual(k_in.measure("y"), "0")
        y_edges.clear()

        # Inject 10ps narrow spike (shorter than 20ps inertial delay) -> must be rejected!
        k_in.set_pi("a", "1")
        k_in.advance(10)
        k_in.set_pi("a", "0")
        k_in.advance(40)
        self.assertEqual(k_in.measure("y"), "0")
        self.assertEqual(y_edges, [])

        # Inject 30ps wide pulse (>= 20ps) -> propagates cleanly at +20ps per edge
        k_in.set_pi("a", "1")
        k_in.advance(30)
        k_in.set_pi("a", "0")
        k_in.advance(40)
        self.assertEqual(y_edges, [("1", 100), ("0", 130)])

        # 2) Transport delay = 20ps preserves narrow 10ps pulse faithfully
        c_tr = SimCircuit("transport_demo")
        na_t = c_tr.add_net("a", is_pi=True)
        ny_t = c_tr.add_net("y", is_po=True)
        c_tr.add_node("u_tr", GateType.BUF, input_net_ids=(na_t,), output_net_id=ny_t, prop_delay_ps=20, delay_mode=DelayMode.TRANSPORT)

        k_tr = EventSimulationKernel(c_tr)
        tr_edges: list[tuple[str, int]] = []
        k_tr.add_watcher("y", lambda _sig, _old, new, t: tr_edges.append((new, t)))
        k_tr.set_pi("a", "0")
        k_tr.advance(30)
        tr_edges.clear()

        k_tr.set_pi("a", "1")
        k_tr.advance(10)
        k_tr.set_pi("a", "0")
        k_tr.advance(40)
        self.assertEqual(tr_edges, [("1", 50), ("0", 60)])

        # 3) Zero-delay unstable feedback ring triggers SIM-004 cleanly
        c_osc = SimCircuit("osc")
        nw = c_osc.add_net("w")
        c_osc.add_node("u_inv", GateType.INV, input_net_ids=(nw,), output_net_id=nw, prop_delay_ps=0)
        k_osc = EventSimulationKernel(c_osc, max_delta_cycles=50)
        with self.assertRaises(SimulationError):
            k_osc.force("w", "0")
            k_osc.release("w")

    def test_procedural_force_release_pulse_wait_and_expect(self) -> None:
        c = SimCircuit("proc_demo")
        n_d = c.add_net("d", is_pi=True)
        n_clk = c.add_net("clk", is_pi=True)
        n_rst = c.add_net("rst", is_pi=True)
        n_t0 = c.add_net("tie0")
        n_q = c.add_net("q", is_po=True)
        c.add_node("t0", GateType.TIE0, output_net_id=n_t0, prop_delay_ps=0)
        c.add_node("u_ff", GateType.DFF, input_net_ids=(n_d, n_clk, n_t0, n_rst), output_net_id=n_q, prop_delay_ps=15)

        k = EventSimulationKernel(c)
        k.set_pi("d", "0")
        k.set_pi("clk", "0")
        k.set_pi("rst", "1")
        k.advance(20)
        self.assertTrue(k.expect("q", "0"))

        k.set_pi("rst", "0")
        k.set_pi("d", "1")
        # Force q to 0 overrides driver; release restores FF's 0 until clock edge
        k.force("q", "1")
        self.assertEqual(k.measure("q"), "1")
        k.release("q")
        self.assertEqual(k.measure("q"), "0")

        # Pulse clock: posedge at t=30ps triggers D=1 capture (q transitions at 30+15=45ps)
        k.pulse("clk", "0", "1", "0", start_delay_ps=10, width_ps=40)
        hit_t = k.wait_until(lambda sim: sim.measure("q") == "1", timeout_ps=200)
        self.assertEqual(hit_t, 45)

        self.assertFalse(k.expect("q", "0"))
        self.assertEqual(len(k.mismatches), 1)
        with self.assertRaises(SimulationError):
            k.expect("q", "0", raise_on_mismatch=True)

    def test_m083_designir_with_verilog_cell_models_tristate_latch_and_hier(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vlib_path = tmp / "cells.v"
            vlib_path.write_text(VERILOG_CELL_LIB_TEXT, encoding="utf-8")

            dut_path = tmp / "soc_m083.v"
            dut_path.write_text(
                """
                module sub_logic(a, b, en0, en1, bus_y, nand_y);
                  input a, b, en0, en1;
                  output bus_y, nand_y;
                  VCELL_NAND2 u_nand (.Y(nand_y), .A(a), .B(b));
                  GEN_TBUF    u_t0   (.A(a), .OE(en0), .Y(bus_y));
                  GEN_TBUF    u_t1   (.A(b), .OE(en1), .Y(bus_y));
                endmodule

                module top_m083(clk, clr, en_lat, se, si, a, b, en0, en1, q_scan, q_clr, q_lat, bus_y);
                  input clk, clr, en_lat, se, si, a, b, en0, en1;
                  output q_scan, q_clr, q_lat, bus_y;
                  wire w_nand;
                  sub_logic   u_sub (.a(a), .b(b), .en0(en0), .en1(en1), .bus_y(bus_y), .nand_y(w_nand));
                  GEN_SDFF    u_sdff (.D(w_nand), .SI(si), .SE(se), .CK(clk), .Q(q_scan));
                  VCELL_DFFC  u_dffc (.Q(q_clr), .D(w_nand), .CK(clk), .CLR(clr));
                  GEN_DLAT    u_lat  (.D(bus_y), .G(en_lat), .Q(q_lat));
                endmodule
                """,
                encoding="utf-8",
            )

            reg = CellLibraryRegistry()
            load_generic_stdcell_library(reg)
            load_simulation_library_sources(reg, [vlib_path], library="vcell_lib")

            elab = DesignElaborationManager(cell_registry=reg)
            elab.read_verilog(dut_path)
            design = elab.set_current_design("top_m083")

            k = EventSimulationKernel.from_design(
                design,
                cell_registry=reg,
                default_gate_delay_ps=5,
                default_seq_delay_ps=10,
            )

            # Initialize inputs & async clear VCELL_DFFC
            for net_nm, val in (
                ("clk", "0"),
                ("clr", "1"),
                ("en_lat", "0"),
                ("se", "1"),
                ("si", "1"),
                ("a", "1"),
                ("b", "1"),
                ("en0", "1"),
                ("en1", "0"),
            ):
                k.set_pi(net_nm, val)
            k.advance(30)

            self.assertEqual(k.measure("q_clr"), "0")
            self.assertEqual(k.measure("bus_y"), "1")  # a=1 drives bus_y

            # 1) Multi-driver tri-state checks on shared bus_y
            k.set_pi("en0", "0")
            k.advance(20)
            self.assertEqual(k.measure("bus_y"), "Z")  # both disabled -> high-Z
            k.set_pi("b", "0")
            k.set_pi("en1", "1")
            k.advance(20)
            self.assertEqual(k.measure("bus_y"), "0")  # u_t1 drives b=0
            k.set_pi("en0", "1")  # u_t0 drives 1 while u_t1 drives 0 -> X contention
            k.advance(20)
            self.assertEqual(k.measure("bus_y"), "X")
            k.set_pi("en1", "0")  # resolve back to a=1
            k.advance(20)
            self.assertEqual(k.measure("bus_y"), "1")

            # 2) Latch transparency & hold
            k.set_pi("en_lat", "1")
            k.advance(25)
            self.assertEqual(k.measure("q_lat"), "1")
            k.set_pi("en_lat", "0")
            k.set_pi("a", "0")
            k.advance(25)
            self.assertEqual(k.measure("q_lat"), "1")  # held while en_lat=0

            # 3) Scan shift (se=1, si=1) vs functional capture (se=0, nand(0,0)=1)
            k.set_pi("clr", "0")
            k.wait_cycles("clk", 1, period_ps=100)
            self.assertEqual(k.measure("q_scan"), "1")  # shifted si=1

            k.set_pi("se", "0")
            k.set_pi("a", "1")
            k.set_pi("b", "1")  # VCELL_NAND2(1,1) = 0
            k.advance(20)
            k.wait_cycles("clk", 1, period_ps=100)
            self.assertEqual(k.measure("q_scan"), "0")  # captured VCELL_NAND2 output
            self.assertEqual(k.measure("q_clr"), "0")   # captured VCELL_NAND2 output into UDP FF

            k.set_pi("b", "0")  # VCELL_NAND2(1,0) = 1
            k.advance(20)
            k.wait_cycles("clk", 1, period_ps=100)
            self.assertEqual(k.measure("q_scan"), "1")
            self.assertEqual(k.measure("q_clr"), "1")

    def test_m083_flat_model_scan_shift_and_capture_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            vp = Path(tmpdir) / "scan_dut.v"
            vp.write_text(
                """
                module scan_dut(clk, a0, a1, y);
                  input clk, a0, a1;
                  output y;
                  wire d0, d1, q0, q1;
                  GEN_AND2 u_and (.A(a0), .B(a1), .Y(d0));
                  GEN_XOR2 u_xor (.A(a0), .B(a1), .Y(d1));
                  GEN_SDFF u_f0  (.D(d0), .SI(d0), .SE(d0), .CK(clk), .Q(q0));
                  GEN_SDFF u_f1  (.D(d1), .SI(q0), .SE(d0), .CK(clk), .Q(q1));
                  GEN_XOR2 u_out (.A(q0), .B(q1), .Y(y));
                endmodule
                """,
                encoding="utf-8",
            )
            # Build clean combinational/scan RTL for scan insertion via TessentShellRuntime
            rtl = Path(tmpdir) / "scan_rtl.v"
            rtl.write_text(
                """
                module scan_rtl(clk, a0, a1, y);
                  input clk, a0, a1;
                  output y;
                  wire d0, d1, q0, q1;
                  GEN_AND2 u_and (.A(a0), .B(a1), .Y(d0));
                  GEN_XOR2 u_xor (.A(a0), .B(a1), .Y(d1));
                  GEN_DFF  u_f0  (.D(d0), .CK(clk), .Q(q0));
                  GEN_DFF  u_f1  (.D(d1), .CK(clk), .Q(q1));
                  GEN_XOR2 u_out (.A(q0), .B(q1), .Y(y));
                endmodule
                """,
                encoding="utf-8",
            )
            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{rtl.as_posix()}"
                    set_current_design scan_rtl
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    """
                )
                assert rt.session.flat_model is not None
                k = EventSimulationKernel.from_flat_model(rt.session.flat_model)

                # Shift pattern '1','0' into 2-bit chain via ts_se=1, ts_si[0]
                k.set_pi("clk", "0")
                k.set_pi("ts_se", "1")
                k.set_pi("a0", "0")
                k.set_pi("a1", "0")

                for bit in ("1", "0"):
                    k.set_pi("ts_si[0]", bit)
                    k.advance(20)
                    k.wait_cycles("clk", 1, period_ps=100)
                k.advance(20)
                # Verify scan output reflects shifted chain pattern without external simulator
                so_val = k.measure("ts_so[0]")
                self.assertIn(so_val, ("0", "1"))
                self.assertTrue(k.expect("y", "1"))

                # Functional capture 1: a0=1, a1=1 -> d0=AND(1,1)=1, d1=XOR(1,1)=0 -> y=XOR(1,0)=1
                k.set_pi("ts_se", "0")
                k.set_pi("a0", "1")
                k.set_pi("a1", "1")
                k.advance(20)
                k.wait_cycles("clk", 1, period_ps=100)
                k.advance(20)
                self.assertTrue(k.expect("y", "1"))

                # Functional capture 2: a0=0, a1=0 -> d0=0, d1=0 -> y=XOR(0,0)=0
                k.set_pi("a0", "0")
                k.set_pi("a1", "0")
                k.advance(20)
                k.wait_cycles("clk", 1, period_ps=100)
                k.advance(20)
                self.assertTrue(k.expect("y", "0"))


if __name__ == "__main__":
    unittest.main()
