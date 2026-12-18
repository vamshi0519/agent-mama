"""Phase 19 / Milestone M023 verification tests.

Tests native sequential RTL lowering: ``always_ff`` / ``always @(posedge/negedge ...)``,
clock edge preservation, async set/reset polarity and per-bit non-zero reset
values (``PosedgeDff*`` / ``NegedgeDff*``), synchronous reset & clock-enable muxing,
multi-cycle counters, bounded-loop shift registers, pipelines, and closed-loop
``always_ff`` + ``always_comb`` FSMs.
"""

from __future__ import annotations

import unittest

from agent_mama.core import (
    DesignAbstraction,
    elaborate_verilog_design,
    simulate_generic_cycles,
    synthesize_rtl_design,
)


class TestPhase19SeqSynthesizer(unittest.TestCase):
    """Milestone M023 sequential RTL lowering test suite."""

    def test_async_set_reset_polarity_non_zero_init_and_negedge_dff(self) -> None:
        rtl = """
        module seq_controls (
            input  logic       clk,
            input  logic       rst_n,
            input  logic       set_p,
            input  logic [3:0] d_bus,
            output logic [3:0] q_mixed,
            output logic       q_neg_sr
        );
            // Active-low async reset with pattern 4'b1010 -> Set on [3,1], Reset on [2,0]
            always_ff @(posedge clk or negedge rst_n) begin
                if (!rst_n)
                    q_mixed <= 4'b1010;
                else
                    q_mixed <= d_bus;
            end

            // Negedge clock + async active-low reset + active-high set priority
            always @(negedge clk or negedge rst_n or posedge set_p) begin
                if (!rst_n)
                    q_neg_sr <= 1'b0;
                else if (set_p)
                    q_neg_sr <= 1'b1;
                else
                    q_neg_sr <= d_bus[0];
            end
        endmodule
        """
        elab = elaborate_verilog_design(rtl, "seq_controls")
        ir, synth_map = synthesize_rtl_design(elab)
        mod = ir.modules["seq_controls"]
        res = synth_map["seq_controls"]

        self.assertEqual(mod.abstraction, DesignAbstraction.GATE)
        self.assertEqual(res.dff_count, 5)
        self.assertEqual(res.latch_count, 0)

        prim_types = {
            inst.cell_or_module
            for inst in mod.instances.values()
            if inst.cell_or_module.startswith(("PosedgeDff", "NegedgeDff"))
        }
        self.assertEqual(
            prim_types,
            {"PosedgeDffReset", "PosedgeDffSet", "NegedgeDffSetReset"},
        )

        # Verify async controls act immediately with _tick=False, and capture on clock ticks
        out = simulate_generic_cycles(
            mod,
            [
                {"_tick": False, "rst_n": 0, "set_p": 1, "d_bus": 0b0101},  # async rst wins: 1010, 0
                {"_tick": False, "rst_n": 1, "set_p": 1, "d_bus": 0b0000},  # async set: q_neg_sr=1
                {"_tick": True, "rst_n": 1, "set_p": 0, "d_bus": 0b0111},   # clk captures d_bus: 0111, 1
                {"_tick": True, "rst_n": 1, "set_p": 0, "d_bus": 0b1100},   # clk captures: 1100, 0
            ],
        )
        self.assertEqual(
            out,
            [
                {"q_mixed": 0b1010, "q_neg_sr": 0},
                {"q_mixed": 0b1010, "q_neg_sr": 1},
                {"q_mixed": 0b0111, "q_neg_sr": 1},
                {"q_mixed": 0b1100, "q_neg_sr": 0},
            ],
        )

    def test_counter_with_sync_reset_and_clock_enable(self) -> None:
        rtl = """
        module up_counter (
            input  logic       clk,
            input  logic       rst_n,
            input  logic       sclr,
            input  logic       en,
            output logic [3:0] count
        );
            always_ff @(posedge clk or negedge rst_n) begin
                if (!rst_n)
                    count <= 4'd0;
                else if (sclr)
                    count <= 4'd0;
                else if (en)
                    count <= count + 4'd1;
            end
        endmodule
        """
        elab = elaborate_verilog_design(rtl, "up_counter")
        ir, synth_map = synthesize_rtl_design(elab)
        mod = ir.modules["up_counter"]
        self.assertEqual(synth_map["up_counter"].dff_count, 4)
        self.assertEqual(synth_map["up_counter"].latch_count, 0)

        cycles = [
            {"rst_n": 0, "sclr": 0, "en": 1},  # async reset -> 0
            {"rst_n": 1, "sclr": 0, "en": 1},  # +1 -> 1
            {"rst_n": 1, "sclr": 0, "en": 1},  # +1 -> 2
            {"rst_n": 1, "sclr": 0, "en": 0},  # hold -> 2
            {"rst_n": 1, "sclr": 0, "en": 1},  # +1 -> 3
            {"rst_n": 1, "sclr": 1, "en": 1},  # sync clear beats en -> 0
            {"rst_n": 1, "sclr": 0, "en": 1},  # +1 -> 1
        ]
        out = simulate_generic_cycles(mod, cycles)
        self.assertEqual(
            [row["count"] for row in out],
            [0, 1, 2, 2, 3, 0, 1],
        )

    def test_shift_register_for_loop_and_pipeline(self) -> None:
        rtl = """
        module pipe_shift #(parameter STAGES = 4) (
            input  logic              clk,
            input  logic              rst_n,
            input  logic              din,
            input  logic [STAGES-1:0] p_in,
            output logic              s_out,
            output logic [STAGES-1:0] p_d2
        );
            logic [STAGES-1:0] sr;
            logic [STAGES-1:0] stage0;
            logic [STAGES-1:0] stage1;
            integer k;

            always_ff @(posedge clk or negedge rst_n) begin
                if (!rst_n) begin
                    sr     <= 4'b0;
                    stage0 <= 4'b0;
                    stage1 <= 4'b0;
                end else begin
                    sr[0] <= din;
                    for (k = 1; k < STAGES; k = k + 1) begin
                        sr[k] <= sr[k - 1];
                    end
                    stage0 <= p_in;
                    stage1 <= stage0;
                end
            end

            assign s_out = sr[STAGES - 1];
            assign p_d2  = stage1;
        endmodule
        """
        elab = elaborate_verilog_design(rtl, "pipe_shift")
        ir, synth_map = synthesize_rtl_design(elab)
        mod = ir.modules["pipe_shift"]
        self.assertEqual(synth_map["pipe_shift"].dff_count, 12)  # 4 + 4 + 4 DFFs

        cycles = [
            {"rst_n": 0, "din": 1, "p_in": 0xA},  # reset -> 0, 0
            {"rst_n": 1, "din": 1, "p_in": 0x3},  # T1: sr=0001, st0=3, st1=0
            {"rst_n": 1, "din": 0, "p_in": 0x7},  # T2: sr=0010, st0=7, st1=3
            {"rst_n": 1, "din": 1, "p_in": 0xC},  # T3: sr=0101, st0=C, st1=7
            {"rst_n": 1, "din": 0, "p_in": 0x0},  # T4: sr=1010 -> s_out=1, st1=C
            {"rst_n": 1, "din": 0, "p_in": 0x0},  # T5: sr=0100 -> s_out=0, st1=0
            {"rst_n": 1, "din": 0, "p_in": 0x0},  # T6: sr=1000 -> s_out=1
        ]
        out = simulate_generic_cycles(mod, cycles)
        self.assertEqual(
            out,
            [
                {"s_out": 0, "p_d2": 0x0},
                {"s_out": 0, "p_d2": 0x0},
                {"s_out": 0, "p_d2": 0x3},
                {"s_out": 0, "p_d2": 0x7},
                {"s_out": 1, "p_d2": 0xC},
                {"s_out": 0, "p_d2": 0x0},
                {"s_out": 1, "p_d2": 0x0},
            ],
        )

    def test_closed_loop_moore_fsm_sequence_detector(self) -> None:
        # Recognizes "101" sequence via always_ff + always_comb
        rtl = """
        module fsm_101 (
            input  logic       clk,
            input  logic       rst_n,
            input  logic       in_bit,
            output logic       match,
            output logic [1:0] state_dbg
        );
            localparam S0 = 2'd0;
            localparam S1 = 2'd1;
            localparam S2 = 2'd2;
            localparam S3 = 2'd3;

            logic [1:0] state;
            logic [1:0] next_state;

            always_comb begin
                next_state = S0;
                match      = 1'b0;
                case (state)
                    S0: next_state = in_bit ? S1 : S0;
                    S1: next_state = in_bit ? S1 : S2;
                    S2: next_state = in_bit ? S3 : S0;
                    S3: begin
                        match      = 1'b1;
                        next_state = in_bit ? S1 : S2;
                    end
                    default: next_state = S0;
                endcase
            end

            always_ff @(posedge clk or negedge rst_n) begin
                if (!rst_n)
                    state <= S0;
                else
                    state <= next_state;
            end

            assign state_dbg = state;
        endmodule
        """
        elab = elaborate_verilog_design(rtl, "fsm_101")
        ir, synth_map = synthesize_rtl_design(elab)
        mod = ir.modules["fsm_101"]
        self.assertEqual(mod.abstraction, DesignAbstraction.GATE)
        self.assertEqual(synth_map["fsm_101"].dff_count, 2)
        self.assertEqual(synth_map["fsm_101"].latch_count, 0)

        # Input stream: reset, then 1, 0, 1 (hit S3), 0, 1 (overlapping hit S3), 0
        cycles = [
            {"rst_n": 0, "in_bit": 0},  # -> S0, match=0
            {"rst_n": 1, "in_bit": 1},  # -> S1, match=0
            {"rst_n": 1, "in_bit": 0},  # -> S2, match=0
            {"rst_n": 1, "in_bit": 1},  # -> S3, match=1
            {"rst_n": 1, "in_bit": 0},  # -> S2, match=0
            {"rst_n": 1, "in_bit": 1},  # -> S3, match=1 (overlapping "101")
            {"rst_n": 1, "in_bit": 0},  # -> S2, match=0
        ]
        out = simulate_generic_cycles(mod, cycles)
        self.assertEqual(
            out,
            [
                {"state_dbg": 0, "match": 0},
                {"state_dbg": 1, "match": 0},
                {"state_dbg": 2, "match": 0},
                {"state_dbg": 3, "match": 1},
                {"state_dbg": 2, "match": 0},
                {"state_dbg": 3, "match": 1},
                {"state_dbg": 2, "match": 0},
            ],
        )


if __name__ == "__main__":
    unittest.main()
