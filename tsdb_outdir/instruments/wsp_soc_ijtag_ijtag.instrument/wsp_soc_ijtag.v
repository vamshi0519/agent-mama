// Agent MAMA Phase 75 IEEE 1687 IjtagNetwork (wsp_soc)
module wsp_soc_ijtag_network (
  input  wire tck,
  input  wire tms,
  input  wire tdi,
  input  wire trst_n,
  output wire tdo
);
  // TAP: main, IR width: 4, IJTAG opcode: 4'b0101
  // Root SIBs: ['s_a(sti)', 's_b(sri)']
endmodule
