// Agent MAMA Phase 73 On-Chip Clock Controller (mini)
module m093_pipe_occ_occ0 (
  input  wire fast_clk,
  input  wire shift_clk,
  input  wire scan_en,
  input  wire occ_bypass,
  input  wire fast_capture_en,
  input  wire capture_trigger,
  output wire clk_out
);
  localparam int PLL_CYCLES = 2;
  reg [PLL_CYCLES-1:0] cap_sr;
  always @(posedge shift_clk) begin
    cap_sr <= {cap_sr[PLL_CYCLES-2:0], fast_capture_en};
  end
  wire cap_gate_en = ~scan_en & (fast_capture_en | cap_sr[PLL_CYCLES-1] | capture_trigger);
  wire gated_fast = fast_clk & (cap_gate_en | occ_bypass);
  assign clk_out = scan_en ? shift_clk : gated_fast;
endmodule
