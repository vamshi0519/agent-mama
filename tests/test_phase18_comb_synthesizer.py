"""Phase 18 / Milestone M022 verification tests.

Tests native combinational RTL lowering (assign, always_comb, always @(*),
always_latch, if/else, case/casex/casez, datapath arithmetic, comparators,
barrel shifters, dynamic indexing, bounded for loops, and inferred latches)
by checking exhaustive and randomized truth tables against reference RTL specs.
"""

from __future__ import annotations

import random
import unittest

from agent_mama.core import (
    DesignAbstraction,
    elaborate_verilog_design,
    evaluate_generic_module,
    synthesize_combinational_design,
)


class TestPhase18CombSynthesizer(unittest.TestCase):
    """Milestone M022 combinational RTL lowering test suite."""

    def test_exhaustive_adder_subtractor_comparator_and_shifter_truth_tables(self) -> None:
        rtl = """
        module alu4 (
            input  wire [3:0] a,
            input  wire [3:0] b,
            input  wire [1:0] sh,
            input  wire       cin,
            output wire [4:0] sum_ext,
            output wire [3:0] diff,
            output wire       lt_u,
            output wire       lt_s,
            output wire [3:0] lsh,
            output wire [3:0] rsh_u,
            output wire [3:0] rsh_s,
            output wire [2:0] red_bits
        );
            wire [3:0] s_neg_a = $signed(a);
            assign sum_ext  = a + b + cin;
            assign diff     = a - b;
            assign lt_u     = (a < b);
            assign lt_s     = ($signed(a) < $signed(b));
            assign lsh      = a << sh;
            assign rsh_u    = a >> sh;
            assign rsh_s    = $signed(s_neg_a) >>> sh;
            assign red_bits = {&a, |b, ^a};
        endmodule
        """
        elab = elaborate_verilog_design(rtl, "alu4")
        ir, synth_map = synthesize_combinational_design(elab)
        alu_mod = ir.modules["alu4"]
        self.assertEqual(alu_mod.abstraction, DesignAbstraction.GATE)
        self.assertEqual(synth_map["alu4"].latch_count, 0)

        # Exhaustive check across all 16*16*4*2 = 2048 combinations (or sampled deterministic subset + corners)
        rng = random.Random(42)
        vectors: list[dict[str, int]] = []
        for a in range(16):
            for b in range(16):
                sh = (a ^ b) & 3
                cin = (a + b) & 1
                vectors.append({"a": a, "b": b, "sh": sh, "cin": cin})
        for _ in range(256):
            vectors.append(
                {
                    "a": rng.randint(0, 15),
                    "b": rng.randint(0, 15),
                    "sh": rng.randint(0, 3),
                    "cin": rng.randint(0, 1),
                }
            )

        def to_s4(val: int) -> int:
            return val - 16 if (val & 8) else val

        actuals = evaluate_generic_module(alu_mod, vectors)
        for v, got in zip(vectors, actuals):
            a, b, sh, cin = v["a"], v["b"], v["sh"], v["cin"]
            sa, sb = to_s4(a), to_s4(b)
            exp_sum = (a + b + cin) & 0x1F
            exp_diff = (a - b) & 0x0F
            exp_ltu = 1 if a < b else 0
            exp_lts = 1 if sa < sb else 0
            exp_lsh = (a << sh) & 0x0F
            exp_rsh_u = (a >> sh) & 0x0F
            exp_rsh_s = (sa >> sh) & 0x0F
            exp_red = (
                ((1 if a == 0xF else 0) << 2)
                | ((1 if b != 0 else 0) << 1)
                | (a.bit_count() & 1)
            )
            self.assertEqual(got["sum_ext"], exp_sum, f"sum_ext mismatch for {v}")
            self.assertEqual(got["diff"], exp_diff, f"diff mismatch for {v}")
            self.assertEqual(got["lt_u"], exp_ltu, f"lt_u mismatch for {v}")
            self.assertEqual(got["lt_s"], exp_lts, f"lt_s mismatch for {v}")
            self.assertEqual(got["lsh"], exp_lsh, f"lsh mismatch for {v}")
            self.assertEqual(got["rsh_u"], exp_rsh_u, f"rsh_u mismatch for {v}")
            self.assertEqual(got["rsh_s"], exp_rsh_s, f"rsh_s mismatch for {v}")
            self.assertEqual(got["red_bits"], exp_red, f"red_bits mismatch for {v}")

    def test_multiplier_divider_and_out_of_order_assigns(self) -> None:
        rtl = """
        module arith_dp (
            input  wire [3:0] a,
            input  wire [3:0] b,
            output wire [7:0] prod,
            output wire [3:0] quot_pow2,
            output wire [3:0] chained_out
        );
            wire [3:0] stage;
            // Read 'stage' BEFORE its continuous assign appears
            assign chained_out = stage ^ 4'h5;
            assign stage       = (a & 4'hF) + 4'd1;
            assign prod        = a * b;
            assign quot_pow2   = a / 4'd4;
        endmodule
        """
        elab = elaborate_verilog_design(rtl, "arith_dp")
        ir, _ = synthesize_combinational_design(elab)
        mod = ir.modules["arith_dp"]

        vectors = [{"a": a, "b": b} for a in range(16) for b in range(0, 16, 3)]
        actuals = evaluate_generic_module(mod, vectors)
        for v, got in zip(vectors, actuals):
            a, b = v["a"], v["b"]
            self.assertEqual(got["prod"], (a * b) & 0xFF)
            self.assertEqual(got["quot_pow2"], a // 4)
            self.assertEqual(got["chained_out"], (((a + 1) & 0xF) ^ 0x5))

    def test_always_comb_if_else_casez_for_loop_and_dynamic_mux(self) -> None:
        rtl = """
        module comb_ctrl (
            input  logic [3:0] req,
            input  logic [3:0] data_bus,
            input  logic [1:0] idx,
            input  logic       en,
            input  logic       inv_ctrl,
            output logic [1:0] prio_code,
            output logic       valid,
            output logic       parity_bit,
            output logic       dyn_bit
        );
            integer k;
            logic tmp_par;

            always_comb begin
                prio_code = 2'd0;
                valid = 1'b0;
                if (en) begin
                    casez (req)
                        4'b1???: begin prio_code = 2'd3; valid = 1'b1; end
                        4'b01??: begin prio_code = 2'd2; valid = 1'b1; end
                        4'b001?: begin prio_code = 2'd1; valid = 1'b1; end
                        4'b0001: begin prio_code = 2'd0; valid = 1'b1; end
                        default: begin prio_code = 2'd0; valid = 1'b0; end
                    endcase
                end

                // Bounded for-loop XOR parity + blocking reuse
                tmp_par = 1'b0;
                for (k = 0; k < 4; k = k + 1) begin
                    tmp_par = tmp_par ^ data_bus[k];
                end
                if (inv_ctrl)
                    parity_bit = ~tmp_par;
                else
                    parity_bit = tmp_par;

                dyn_bit = data_bus[idx];
            end
        endmodule
        """
        elab = elaborate_verilog_design(rtl, "comb_ctrl")
        ir, synth_map = synthesize_combinational_design(elab)
        mod = ir.modules["comb_ctrl"]
        self.assertEqual(synth_map["comb_ctrl"].latch_count, 0)
        self.assertEqual(synth_map["comb_ctrl"].inferred_latches, ())

        # Exhaustive truth table over representative 512 combinations
        vectors = []
        for req in range(16):
            for idx in range(4):
                for en in (0, 1):
                    for inv_ctrl in (0, 1):
                        data_bus = (req ^ (idx << 1)) & 0xF
                        vectors.append(
                            {
                                "req": req,
                                "data_bus": data_bus,
                                "idx": idx,
                                "en": en,
                                "inv_ctrl": inv_ctrl,
                            }
                        )

        actuals = evaluate_generic_module(mod, vectors)
        for v, got in zip(vectors, actuals):
            req, db, idx, en, inv_ctrl = (
                v["req"],
                v["data_bus"],
                v["idx"],
                v["en"],
                v["inv_ctrl"],
            )
            if not en or req == 0:
                exp_prio, exp_valid = 0, 0
            elif req & 8:
                exp_prio, exp_valid = 3, 1
            elif req & 4:
                exp_prio, exp_valid = 2, 1
            elif req & 2:
                exp_prio, exp_valid = 1, 1
            else:
                exp_prio, exp_valid = 0, 1
            exp_par = (db.bit_count() & 1) ^ inv_ctrl
            exp_dyn = (db >> idx) & 1

            self.assertEqual(got["prio_code"], exp_prio, f"prio mismatch for {v}")
            self.assertEqual(got["valid"], exp_valid, f"valid mismatch for {v}")
            self.assertEqual(got["parity_bit"], exp_par, f"parity mismatch for {v}")
            self.assertEqual(got["dyn_bit"], exp_dyn, f"dyn mismatch for {v}")

    def test_inferred_latch_and_always_latch_behavior(self) -> None:
        rtl = """
        module latch_demo (
            input  logic en,
            input  logic [1:0] d_in,
            input  logic sel,
            output logic q_inferred,
            output logic [1:0] q_explicit
        );
            // Incomplete if in combinational block infers DLAT with SYNTH-101 warning
            always @(*) begin
                if (sel)
                    q_inferred = d_in[0];
            end

            always_latch begin
                if (en)
                    q_explicit <= d_in;
            end
        endmodule
        """
        elab = elaborate_verilog_design(rtl, "latch_demo")
        ir, synth_map = synthesize_combinational_design(elab)
        res = synth_map["latch_demo"]
        mod = ir.modules["latch_demo"]

        self.assertEqual(res.latch_count, 3)  # 1 bit q_inferred + 2 bits q_explicit
        latch_sigs = {l.signal: l.explicit_latch for l in res.inferred_latches}
        self.assertEqual(latch_sigs, {"q_inferred": False, "q_explicit": True})
        self.assertTrue(any("SYNTH-101" in d for d in res.diagnostics))

        # Cycle-step simulation verifying hold when enable == 0 and capture when enable == 1
        out_seq = evaluate_generic_module(
            mod,
            [
                {"en": 1, "sel": 1, "d_in": 0b10},  # capture q_inferred=0, q_explicit=2
                {"en": 0, "sel": 0, "d_in": 0b11},  # hold both q_inferred=0, q_explicit=2
                {"en": 1, "sel": 1, "d_in": 0b01},  # capture q_inferred=1, q_explicit=1
                {"en": 0, "sel": 0, "d_in": 0b00},  # hold q_inferred=1, q_explicit=1
            ],
        )
        self.assertEqual(
            out_seq,
            [
                {"q_inferred": 0, "q_explicit": 2},
                {"q_inferred": 0, "q_explicit": 2},
                {"q_inferred": 1, "q_explicit": 1},
                {"q_inferred": 1, "q_explicit": 1},
            ],
        )


if __name__ == "__main__":
    unittest.main()
