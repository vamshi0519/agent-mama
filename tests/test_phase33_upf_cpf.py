"""Phase 33 / Milestone M041 verification tests.

Verifies the UPF & CPF Power-Aware Constraint Parser:
- IEEE 1801 UPF (``read_upf``) and Si2 CPF (``read_cpf``) parsing of power domains,
  supply nets/ports, PST states, isolation, level shifters, and retention rules.
- Hierarchical propagation of ``power_domain_name`` and ``power_domain_island``
  across instances, nets, and pins/ports (``populate_power_domains``).
- ``V1``, ``V2``, ``V3``, ``V4``, and ``V6`` power-aware DRC and cross-domain
  scan-chain splitting verification (``check_power_domains`` / ``M041``).
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    BitRef,
    DesignAbstraction,
    DesignIR,
    Instance,
    ModuleDef,
    Net,
    PinDirection,
    Port,
    ScanChain,
    ScanMode,
    UpfManager,
    check_power_domains,
    parse_cpf_text,
    parse_upf_text,
    populate_power_domains,
)
from agent_mama.errors import ConstraintError, TessentModeError
from agent_mama.shell import TessentShellRuntime


_CLEAN_UPF = """
upf_version 2.1
set_design_top pwr_top

create_power_domain PD_TOP -include_scope
create_power_domain PD_DSP -elements {u_dsp}

create_supply_net VDD -domain PD_TOP
create_supply_net VDD_DSP -domain PD_DSP
create_supply_net VSS -domain PD_TOP

create_supply_port VDD -domain PD_TOP -direction in
create_supply_port VDD_DSP -domain PD_DSP -direction in
connect_supply_net VDD -ports VDD
connect_supply_net VDD_DSP -ports VDD_DSP

set_domain_supply_net PD_TOP -primary_power_net VDD -primary_ground_net VSS
set_domain_supply_net PD_DSP -primary_power_net VDD_DSP -primary_ground_net VSS

add_port_state VDD -state {HV 1.0}
add_port_state VDD_DSP -state {LV 0.8} -state {OFF off}

create_pst pst_main -supplies {VDD VDD_DSP}
add_pst_state RUN -pst pst_main -state {HV LV}
add_pst_state SLEEP -pst pst_main -state {HV OFF}

set_isolation iso_dsp_out -domain PD_DSP -clamp_value 0 -applies_to outputs
set_isolation_control iso_dsp_out -domain PD_DSP -isolation_signal iso_en -isolation_sense high

set_level_shifter ls_dsp -domain PD_DSP -applies_to both -rule low_to_high -threshold 0.1
set_retention ret_dsp -domain PD_DSP -retention_power_net VDD
set_retention_control ret_dsp -domain PD_DSP -save_signal {save_en high} -restore_signal {rest_en high}
"""

_SAMPLE_CPF = """
set_cpf_version 2.0
set_design pwr_top

create_power_net -name VDD -voltage 1.0
create_power_net -name VDD_DSP -voltage 0.8
create_nominal_condition -name nom_1p0 -voltage 1.0
create_nominal_condition -name nom_0p8 -voltage 0.8
create_nominal_condition -name off_cond -voltage off

create_power_domain -name PD_TOP -default
create_power_domain -name PD_DSP -instances {u_dsp} -shutoff_condition {!pwr_en}
update_power_domain -name PD_TOP -primary_power_net VDD
update_power_domain -name PD_DSP -primary_power_net VDD_DSP

create_power_mode -name pm_run -domain_conditions {PD_TOP@nom_1p0 PD_DSP@nom_0p8}
create_power_mode -name pm_sleep -domain_conditions {PD_TOP@nom_1p0 PD_DSP@off_cond}

create_isolation_rule -name iso_cpf -from PD_DSP -to PD_TOP -isolation_condition iso_en -isolation_output 0
create_level_shifter_rule -name ls_cpf -from PD_DSP -to PD_TOP
create_state_retention_rule -name ret_cpf -domain PD_DSP -save_edge save_en -restore_edge rest_en
"""


def _build_multi_domain_design() -> DesignIR:
    dsp_mod = ModuleDef(
        name="dsp_block",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port(name="clk", direction=PinDirection.INPUT),
            "in_d": Port(name="in_d", direction=PinDirection.INPUT),
            "out_d": Port(name="out_d", direction=PinDirection.OUTPUT),
        },
        nets={"clk": Net(name="clk"), "in_d": Net(name="in_d"), "out_d": Net(name="out_d")},
        instances={
            "u_ff_dsp": Instance(
                name="u_ff_dsp",
                cell_or_module="GEN_SDFF",
                connections={"CK": (BitRef("clk"),), "D": (BitRef("in_d"),), "Q": (BitRef("out_d"),)},
                attributes={"chain_name": "ch_dsp"},
            )
        },
    )
    top_mod = ModuleDef(
        name="pwr_top",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port(name="clk", direction=PinDirection.INPUT),
            "iso_en": Port(name="iso_en", direction=PinDirection.INPUT),
            "data_in": Port(name="data_in", direction=PinDirection.INPUT),
            "data_out": Port(name="data_out", direction=PinDirection.OUTPUT),
        },
        nets={
            "clk": Net(name="clk"),
            "iso_en": Net(name="iso_en"),
            "data_in": Net(name="data_in"),
            "w_dsp_to_top": Net(name="w_dsp_to_top"),
            "data_out": Net(name="data_out"),
        },
        instances={
            "u_dsp": Instance(
                name="u_dsp",
                cell_or_module="dsp_block",
                is_leaf_cell=False,
                connections={"clk": (BitRef("clk"),), "in_d": (BitRef("data_in"),), "out_d": (BitRef("w_dsp_to_top"),)},
            ),
            "u_top_ff": Instance(
                name="u_top_ff",
                cell_or_module="GEN_SDFF",
                connections={"CK": (BitRef("clk"),), "D": (BitRef("w_dsp_to_top"),), "Q": (BitRef("data_out"),)},
                attributes={"chain_name": "ch_top"},
            ),
        },
    )
    return DesignIR(top_module="pwr_top", modules={"pwr_top": top_mod, "dsp_block": dsp_mod})


class Phase33UpfCpfTests(unittest.TestCase):
    """Verify Phase 33 UPF/CPF parsing, domain tagging, and M041 V-rule DRC."""

    def test_parse_upf_and_cpf_power_intent_models(self) -> None:
        upf = parse_upf_text(_CLEAN_UPF, filename="pwr_top.upf")
        self.assertEqual(upf.format_kind, "upf")
        self.assertEqual(set(upf.domains.keys()), {"PD_TOP", "PD_DSP"})
        self.assertFalse(upf.domains["PD_TOP"].is_switchable)
        self.assertTrue(upf.domains["PD_DSP"].is_switchable)
        self.assertEqual(upf.domains["PD_DSP"].nominal_voltage, 0.8)
        self.assertEqual(upf.domains["PD_TOP"].island_name, "island_VDD_1V")
        self.assertEqual(upf.domains["PD_DSP"].island_name, "island_VDD_DSP_0.8V")
        self.assertEqual(upf.isolation_rules["iso_dsp_out"].isolation_signal, "iso_en")
        self.assertEqual(upf.retention_rules["ret_dsp"].restore_signal, "rest_en")

        cpf = parse_cpf_text(_SAMPLE_CPF, filename="pwr_top.cpf")
        self.assertEqual(cpf.format_kind, "cpf")
        self.assertTrue(cpf.domains["PD_DSP"].is_switchable)
        self.assertEqual(cpf.domains["PD_DSP"].nominal_voltage, 0.8)
        self.assertIn("iso_cpf", cpf.isolation_rules)
        self.assertIn("ls_cpf", cpf.level_shifters)
        self.assertEqual(cpf.retention_rules["ret_cpf"].save_signal, "save_en")

    def test_m041_hierarchical_domain_tags_instances_nets_and_pins(self) -> None:
        design = _build_multi_domain_design()
        upf = parse_upf_text(_CLEAN_UPF)
        populate_power_domains(upf, design)

        top = design.get_top_module()
        u_dsp = top.instances["u_dsp"]
        u_top_ff = top.instances["u_top_ff"]
        u_ff_dsp = design.modules["dsp_block"].instances["u_ff_dsp"]

        # Hierarchical & leaf instances tagged with power_domain_name + power_domain_island
        self.assertEqual(u_dsp.attributes["power_domain_name"], "PD_DSP")
        self.assertEqual(u_dsp.attributes["power_domain_island"], "island_VDD_DSP_0.8V")
        self.assertEqual(u_ff_dsp.attributes["power_domain_name"], "PD_DSP")
        self.assertEqual(u_ff_dsp.attributes["power_domain_island"], "island_VDD_DSP_0.8V")
        self.assertEqual(u_top_ff.attributes["power_domain_name"], "PD_TOP")
        self.assertEqual(u_top_ff.attributes["power_domain_island"], "island_VDD_1V")

        # Cross-domain net tagged with both domains and both islands
        w_cross = top.nets["w_dsp_to_top"]
        self.assertIn("power_domain_name", w_cross.attributes)
        self.assertEqual(set(w_cross.attributes["cross_domain_names"]), {"PD_DSP", "PD_TOP"})
        self.assertEqual(
            set(w_cross.attributes["cross_domain_islands"]),
            {"island_VDD_DSP_0.8V", "island_VDD_1V"},
        )

        # Ports and pin map carry domain tags
        self.assertEqual(dict(top.ports["data_out"].attributes)["power_domain_name"], "PD_TOP")
        pin_map = design.attributes["pin_power_domains"]
        self.assertEqual(pin_map["u_dsp/u_ff_dsp/Q"]["power_domain_name"], "PD_DSP")
        self.assertEqual(pin_map["u_top_ff/D"]["power_domain_island"], "island_VDD_1V")

    def test_m041_v_rules_and_scan_chain_splitting_drc(self) -> None:
        design = _build_multi_domain_design()
        upf_clean = parse_upf_text(_CLEAN_UPF)
        split_modes = {
            "scan_m0": ScanMode(
                name="scan_m0",
                chains=[
                    ScanChain(name="ch_top", scan_in="si0", scan_out="so0"),
                    ScanChain(name="ch_dsp", scan_in="si1", scan_out="so1"),
                ],
            )
        }
        # Clean UPF + split chains => zero findings
        self.assertEqual(check_power_domains(upf_clean, design, scan_modes=split_modes, raise_on_error=True), [])

        # Missing isolation, missing level shifter, missing signals, and unsplit cross-domain scan chain
        bad_upf = parse_upf_text(
            """
            create_power_domain PD_TOP -include_scope
            create_power_domain PD_DSP -elements {u_dsp}
            create_supply_net VDD -domain PD_TOP
            create_supply_net VDD_DSP -domain PD_DSP
            set_domain_supply_net PD_TOP -primary_power_net VDD
            set_domain_supply_net PD_DSP -primary_power_net VDD_DSP
            add_port_state VDD -state {HV 1.0}
            add_port_state VDD_DSP -state {LV 0.8} -state {OFF off}
            set_isolation iso_no_sig -domain PD_DSP -clamp_value 0
            set_retention ret_no_restore -domain PD_DSP
            set_retention_control ret_no_restore -domain PD_DSP -save_signal {sv high}
            """
        )
        # Drop isolation rule cleanly to trigger V1 + keep iso_no_sig for V3
        # Add an unsplit mixed scan chain linking both u_top_ff (PD_TOP) and u_dsp/u_ff_dsp (PD_DSP)
        design.modules["pwr_top"].instances["u_top_ff"].attributes["chain_name"] = "ch_mixed"
        design.modules["dsp_block"].instances["u_ff_dsp"].attributes["chain_name"] = "ch_mixed"
        mixed_modes = {
            "scan_m0": ScanMode(name="scan_m0", chains=[ScanChain(name="ch_mixed", scan_in="si", scan_out="so")])
        }
        findings = check_power_domains(bad_upf, design, scan_modes=mixed_modes, raise_on_error=False)
        rule_ids = {f.rule_id for f in findings}
        self.assertTrue({"V2", "V3", "V4", "V6"}.issubset(rule_ids), msg=f"Got rules: {rule_ids}")

        # Removing iso_no_sig also fires V1 for unisolated cross-domain net
        bad_upf.isolation_rules.clear()
        findings_v1 = check_power_domains(bad_upf, design, scan_modes=split_modes, raise_on_error=False)
        self.assertIn("V1", {f.rule_id for f in findings_v1})

        with self.assertRaises(ConstraintError) as err_v:
            check_power_domains(bad_upf, design, scan_modes=mixed_modes, raise_on_error=True)
        self.assertEqual(err_v.exception.code, "CONS-003")

        # Tcl shell end-to-end check with read_upf, read_cpf, check_power_domains & write_upf_summary
        with tempfile.TemporaryDirectory() as tmpdir:
            summary_path = Path(tmpdir) / "power_summary.txt"
            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)
                sh.session.design = _build_multi_domain_design()
                sh.session.scan_modes = split_modes
                sh.eval("set_context dft -scan")

                doms = sh.eval("read_upf {" + _CLEAN_UPF + "} -inline")
                self.assertIn("PD_DSP", doms)
                self.assertEqual(sh.eval("check_power_domains"), "PASS")
                self.assertIn("PD_DSP", sh.eval("report_power_domains"))
                self.assertIn("iso_dsp_out", sh.eval("report_isolation_cells"))
                self.assertIn("ls_dsp", sh.eval("report_level_shifters"))
                self.assertIn("ret_dsp", sh.eval("report_retention_cells"))

                # AttributeRegistry lookup reflects tagged instance domain
                self.assertEqual(
                    sh.attributes.lookup_value("instance", "u_dsp/u_ff_dsp", "power_domain_name"),
                    (True, "PD_DSP"),
                )
                sh.eval(f'write_upf_summary "{summary_path.as_posix()}" -replace')
                self.assertTrue(summary_path.exists())

                # Verify read_cpf works in SETUP>, and both are rejected outside SETUP>
                cpf_doms = sh.eval("read_cpf {" + _SAMPLE_CPF + "} -inline")
                self.assertIn("PD_TOP", cpf_doms)
                sh.eval("set_system_mode analysis")
                with self.assertRaises(TessentModeError):
                    sh.eval("read_upf {" + _CLEAN_UPF + "} -inline")


if __name__ == "__main__":
    unittest.main()
