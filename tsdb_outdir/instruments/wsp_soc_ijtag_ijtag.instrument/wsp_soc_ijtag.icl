// Agent MAMA Phase 75 Extracted IEEE 1687 ICL (wsp_soc)

Module sib_s_a_sti {
  TCKPort tck ;
  ResetPort reset_n ;
  SelectPort sel ;
  ShiftEnPort se ;
  CaptureEnPort ce ;
  UpdateEnPort ue ;
  ScanInPort si ;
  ScanInPort child_so ;
  ScanOutPort so ;
  ScanOutPort child_si ;
  ScanRegister s_a[0:0] {
    ScanInSource si ;
    ResetValue 1'b0 ;
  }
  ScanMux mux_so SelectedBy s_a {
    1'b0 : s_a ;
    1'b1 : child_so ;
  }
  Attribute sib_kind = "sti" ;
}

Module sib_s_b_sri {
  TCKPort tck ;
  ResetPort reset_n ;
  SelectPort sel ;
  ShiftEnPort se ;
  CaptureEnPort ce ;
  UpdateEnPort ue ;
  ScanInPort si ;
  ScanInPort child_so ;
  ScanOutPort so ;
  ScanOutPort child_si ;
  ScanRegister s_b[0:0] {
    ScanInSource mux_so ;
    ResetValue 1'b0 ;
  }
  ScanMux mux_so SelectedBy s_b {
    1'b0 : si ;
    1'b1 : child_so ;
  }
  Attribute sib_kind = "sri" ;
}

Module tdr_reg_a {
  TCKPort tck ;
  ResetPort reset_n ;
  SelectPort sel ;
  ShiftEnPort se ;
  CaptureEnPort ce ;
  UpdateEnPort ue ;
  ScanInPort si ;
  ScanOutPort so ;
  ScanRegister reg_a[3:0] {
    ScanInSource si ;
    CaptureSource reg_a ;
    ResetValue 4'b0000 ;
  }
}

Module tdr_reg_b {
  TCKPort tck ;
  ResetPort reset_n ;
  SelectPort sel ;
  ShiftEnPort se ;
  CaptureEnPort ce ;
  UpdateEnPort ue ;
  ScanInPort si ;
  ScanOutPort so ;
  ScanRegister reg_b[2:0] {
    ScanInSource si ;
    CaptureSource reg_b ;
    ResetValue 3'b000 ;
  }
}

Module wsp_soc {
  TCKPort tck ;
  ResetPort trst_n ;
  SelectPort ijtag_sel ;
  ShiftEnPort ijtag_se ;
  CaptureEnPort ijtag_ce ;
  UpdateEnPort ijtag_ue ;
  ScanInPort ijtag_si ;
  ScanOutPort ijtag_so ;
  Instance u_tdr_reg_a of tdr_reg_a {
    InputPort si = u_sib_s_a.child_si ;
  }
  Instance u_sib_s_a of sib_s_a_sti {
    InputPort si = ijtag_si ;
    InputPort child_so = u_tdr_reg_a.so ;
  }
  Instance u_tdr_reg_b of tdr_reg_b {
    InputPort si = u_sib_s_b.child_si ;
  }
  Instance u_sib_s_b of sib_s_b_sri {
    InputPort si = u_sib_s_a.so ;
    InputPort child_so = u_tdr_reg_b.so ;
  }
  Attribute ijtag_opcode = "5" ;
  Attribute ijtag_tap = "main" ;
  Attribute ir_width = "4" ;
  Attribute scan_out_source = "u_sib_s_b.so" ;
}
