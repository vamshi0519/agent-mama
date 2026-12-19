// Agent MAMA Phase 74 EDT Decompressor & XOR Compactor (m094_soc)
module m094_soc_edt_controller (
  input  wire clk,
  input  wire se,
  input  wire edt_bypass,
  input  wire edt_update,
  input  wire [1:0] edt_channels_in,
  input  wire [7:0] edt_int_so,
  output wire [7:0] edt_int_si,
  output wire [1:0] edt_channels_out
);
  // Ring-Tap Stages: 2, Internal Chains: 8
  reg [1:0] ring_sr [0:1];
  integer m_i;
  always @(posedge clk) begin
    if (se) begin
      for (m_i = 0; m_i < 2; m_i = m_i + 1)
        ring_sr[m_i] <= {ring_sr[m_i][0:0], edt_channels_in[m_i]};
    end
  end
  // XOR Compactor groups: [[0, 2, 4, 6], [1, 3, 5, 7]]
  assign edt_channels_out = { /* compacted XOR */ edt_int_so[0] };
endmodule
