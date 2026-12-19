"""Phase 71 / Milestone M091 verification tests.

Verifies the Stage K Modular DFT Plugin SDK & ``DftSpecification`` Dispatch
Infrastructure:
- ``DftPlugin`` lifecycle: ``register_commands``, ``register_drcs``,
  ``config_schemas``, ``create_dft_spec``, ``validate_dft_spec``,
  ``process_dft_spec``, and ``emit_tsdb_instrument``.
- ``DftPluginRegistry`` topological dependency + priority ordering and cycle
  detection.
- **M091:** Test-defined plugins dynamically register brand-new commands/switches,
  custom DRC rules/evaluators, ``DftSpecification`` schemas, and
  ``tsdb_outdir/instruments/`` containers on ``CommandDispatcher`` with zero
  edits to core/dispatcher/DRC source files.
- Full shell workflow: ``create_dft_specification``, ``get_dft_specification``,
  ``set_dft_specification_requirements``, ``validate_dft_specification``,
  ``report_dft_specification``, ``write_dft_specification``,
  ``read_dft_specification``, ``delete_dft_specification``,
  ``process_dft_specification``, and ``get_tsdb_instrument_info``.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, Sequence

from agent_mama.core import (
    ConfigNode,
    DesignIR,
    ModuleDef,
    PropertySchema,
    WrapperSchema,
    load_generic_stdcell_library,
)
from agent_mama.dft.drc_engine import DrcContext, DrcFindingSpec
from agent_mama.dft.plugins import (
    DftPlugin,
    DftPluginRegistry,
    PluginCommandSpec,
    PluginDrcSpec,
    PluginExecutionContext,
    PluginProcessResult,
    PluginSwitchDescriptor,
)
from agent_mama.errors import ConstraintError, TessentContextError
from agent_mama.knowledge import DrcRuleSpec
from agent_mama.shell import TessentShellRuntime


class _SampleSensorPlugin(DftPlugin):
    """Test-only custom plugin attached dynamically without modifying core code."""

    plugin_id = "sample_sensor"
    spec_section = "SampleSensor"
    instrument_type = "sensor_ip"
    priority = 40

    def __init__(self, log: list[str] | None = None) -> None:
        self.log = log if log is not None else []
        self.configured_rate = 100
        self.configured_mode = "fast"

    def register_commands(self) -> Sequence[PluginCommandSpec]:
        return (
            PluginCommandSpec(
                name="configure_sample_sensor",
                handler=self._cmd_configure_sensor,
                category="plugin",
                contexts=("dft", "dft -scan", "dft -ijtag"),
                modes=("setup", "analysis", "insertion"),
                summary="Configures sample sensor plugin thresholds.",
                switches=(
                    PluginSwitchDescriptor("-rate", value_type="int", required=True),
                    PluginSwitchDescriptor("-mode", value_type="enum", enum_values=("fast", "low_power")),
                    PluginSwitchDescriptor("-enable", value_type="flag"),
                ),
            ),
            # Also bind an existing KB command dynamically without touching dispatcher.py
            PluginCommandSpec(
                name="report_ijtag_instruments",
                handler=self._cmd_report_instruments,
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                modes=("setup", "analysis", "insertion"),
            ),
        )

    def _cmd_configure_sensor(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        self.configured_rate = int(parsed.get("-rate"))
        self.configured_mode = str(parsed.get("-mode") or self.configured_mode)
        self.log.append(f"cmd:rate={self.configured_rate},mode={self.configured_mode}")
        return f"// Note: sample_sensor rate={self.configured_rate} mode={self.configured_mode} en={parsed.flag('-enable')}"

    def _cmd_report_instruments(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        return f"plugin_sensor(rate={self.configured_rate}, mode={self.configured_mode})"

    def register_drcs(self) -> Sequence[PluginDrcSpec]:
        rule = DrcRuleSpec(
            rule_id="CS1",
            family="CUST_SENS",
            prefix="CS",
            number=1,
            title="Sample sensor clock missing",
            description="SampleSensor requires 'sensor_ok' design attribute.",
            default_handling="Warning",
            overridable=True,
            allowed_handlings=("Error", "Warning", "Note", "Ignore"),
            contexts=("*",),
            phase="analysis",
            visualizable=True,
            callout_template="CS1 sensor issue on {inst}",
            remediation="Set sensor_ok=True or disable SampleSensor.",
        )

        def _eval_cs(ctx: DrcContext) -> list[DrcFindingSpec]:
            if ctx.design is not None and not ctx.design.attributes.get("sensor_ok", False):
                return [
                    DrcFindingSpec(
                        rule_id="CS1",
                        message="Custom plugin DRC CS1: sensor_ok attribute absent.",
                        hier_instance="u_sensor_0",
                        hier_pin="clk",
                        callout_fields={"inst": "u_sensor_0"},
                    )
                ]
            return []

        return (PluginDrcSpec(family="CUST_SENS", evaluator=_eval_cs, rules=(rule,)),)

    def config_schemas(self) -> Sequence[WrapperSchema]:
        return (
            WrapperSchema(
                wrapper_type="SampleSensor",
                allow_id=True,
                repeatable=False,
                properties=(
                    PropertySchema("sample_rate", "int", min_value=1, default=100),
                    PropertySchema("channel_mode", "enum", enum_values=("fast", "low_power"), default="fast"),
                ),
            ),
        )

    def create_dft_spec(self, ctx: PluginExecutionContext) -> ConfigNode:
        _ = ctx
        node = ConfigNode(wrapper_type="SampleSensor")
        node.set_property("sample_rate", self.configured_rate)
        node.set_property("channel_mode", self.configured_mode)
        return node

    def validate_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> list[str]:
        _ = ctx
        rate = int(node.get_property("sample_rate", 0))
        if rate > 10000:
            return [f"[CONS-004] SampleSensor rate {rate} exceeds limit 10000."]
        return []

    def process_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> PluginProcessResult:
        self.log.append(f"process:{self.plugin_id}")
        rate = int(node.get_property("sample_rate", 100))
        dname = ctx.design.top_module if ctx.design else "design"
        rtl = f"// Generated Sensor IP for {dname}\nmodule sensor_ip_{dname}(input clk, output ok);\n  assign ok = 1'b1;\nendmodule\n"
        return PluginProcessResult(
            plugin_id=self.plugin_id,
            spec_section=self.spec_section,
            instrument_type=self.instrument_type,
            summary=f"Synthesized SampleSensor (rate={rate})",
            created_files={"sensor_ip.v": rtl},
            metadata={"sample_rate": rate},
            modified_design=True,
        )


class _DepOrderedPlugin(DftPlugin):
    """Helper plugin verifying dependency + priority ordering."""

    def __init__(
        self,
        plugin_id: str,
        section: str,
        itype: str,
        priority: int,
        deps: tuple[str, ...],
        trace: list[str],
    ) -> None:
        self.plugin_id = plugin_id
        self.spec_section = section
        self.instrument_type = itype
        self.priority = priority
        self.dependencies = deps
        self._trace = trace

    def process_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> PluginProcessResult:
        _ = (node, ctx)
        self._trace.append(self.plugin_id)
        return PluginProcessResult(
            plugin_id=self.plugin_id,
            spec_section=self.spec_section,
            instrument_type=self.instrument_type,
            summary=f"Processed {self.plugin_id}",
        )


class Phase71PluginSdkTests(unittest.TestCase):
    """Verify M091 dynamic zero-core-edit plugin lifecycle and DftSpecification orchestration."""

    def test_m091_dynamic_plugin_commands_drcs_schemas_and_tsdb_instruments(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dut_v = tmp / "my_soc.v"
            dut_v.write_text(
                """
                module my_soc(clk, a, y);
                  input clk, a;
                  output y;
                  GEN_DFF u_ff (.D(a), .CK(clk), .Q(y));
                endmodule
                """,
                encoding="utf-8",
            )
            spec_file = tmp / "my_soc.dft_spec"
            tsdb_dir = tmp / "tsdb_outdir"
            call_log: list[str] = []
            sensor_plugin = _SampleSensorPlugin(log=call_log)

            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.dispatcher.register_plugin(sensor_plugin)

                rt.eval(
                    f"""
                    set_tsdb_output_directory "{tsdb_dir.as_posix()}"
                    set_context dft -scan
                    read_verilog "{dut_v.as_posix()}"
                    set_current_design my_soc
                    add_clocks 0 clk -period 100
                    """
                )

                # 1. Invoke brand-new plugin command + switch abbreviations + KB command override
                cmd_out = rt.eval("configure_samp -r 250 -m low_power -e")
                self.assertIn("rate=250", cmd_out)
                self.assertIn("mode=low_power", cmd_out)
                self.assertIn("en=True", cmd_out)
                self.assertIn("plugin_sensor(rate=250", rt.eval("report_ijtag_instruments"))

                # 2. Custom plugin DRC family & dynamic DrcRuleSpec executes in check_design_rules
                rt.eval("set_system_mode analysis -ignore_errors")
                rt.eval("check_design_rules -rule CS1 -ignore_errors")
                drc_out = rt.eval("report_drc_violations")
                self.assertIn("CS1-1", drc_out)

                # Setting attribute clears CS1 cleanly on re-check
                rt.dispatcher.session.design.attributes["sensor_ok"] = True
                rt.eval("check_design_rules -rule CS1 -ignore_errors")
                self.assertEqual(
                    [v for v in rt.dispatcher.session.drc_violations if v.rule_id == "CS1"],
                    [],
                )

                # 3. DftSpecification lifecycle: create -> requirements -> edit -> validate -> save -> reload -> process
                handle = rt.eval("create_dft_specification -design my_soc -design_id rev1")
                self.assertEqual(handle, "DftSpecification(my_soc)")
                self.assertEqual(rt.eval("get_dft_specification"), "DftSpecification(my_soc)")

                rt.eval("set_dft_specification_requirements -reuse_existing_scan off -use_default_edt_clock on")
                rt.eval("set_config_value DftSpecification(my_soc)/SampleSensor -name sample_rate -value 500")
                self.assertEqual(rt.eval("validate_dft_specification -strict"), "PASS")

                rep_txt = rt.eval("report_dft_specification")
                self.assertIn("SampleSensor", rep_txt)
                self.assertIn("sample_rate : 500", rep_txt)

                rt.eval(f'write_dft_specification "{spec_file.as_posix()}" -replace')
                self.assertTrue(spec_file.is_file())
                rt.eval("delete_dft_specification")
                self.assertIn("No DftSpecification", rt.eval("report_dft_specification"))
                rt.eval(f'read_dft_specification "{spec_file.as_posix()}" -validate -strict')

                proc_rep = json.loads(rt.eval("process_dft_specification -json"))
                self.assertEqual(proc_rep["design_name"], "my_soc")
                self.assertEqual(proc_rep["design_id"], "rev1")
                self.assertEqual(proc_rep["plugins_executed"], ["sample_sensor"])
                self.assertIn("sensor_ip", proc_rep["instrument_dirs"])

                inst_dir = Path(proc_rep["instrument_dirs"]["sensor_ip"])
                self.assertTrue(inst_dir.is_dir())
                self.assertTrue((inst_dir / "sensor_ip.v").is_file())
                self.assertTrue((inst_dir / "sensor-ip.tcd").is_file())

                # 4. Confirm get_tsdb_instrument_info discovers plugin container natively
                tsdb_info = rt.eval("get_tsdb_instrument_info")
                self.assertIn("my_soc", tsdb_info)
                self.assertIn("sensor-ip", tsdb_info)

    def test_plugin_dependency_priority_ordering_and_cycle_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            trace: list[str] = []
            reg = DftPluginRegistry()
            # p_first has higher numeric priority (50) than p_second (10), yet must execute BEFORE p_second due to dependency!
            p_first = _DepOrderedPlugin("first_ip", "FirstIp", "first", 50, (), trace)
            p_second = _DepOrderedPlugin("second_ip", "SecondIp", "second", 10, ("first_ip",), trace)
            p_third = _DepOrderedPlugin("third_ip", "ThirdIp", "third", 30, ("second_ip",), trace)
            reg.register(p_second)
            reg.register(p_third)
            reg.register(p_first)

            from agent_mama.core.config_engine import ConfigManager
            from agent_mama.core.tsdb import TsdbManager

            cfg = ConfigManager()
            tsdb = TsdbManager(output_dir=Path(td) / "tsdb")
            design = DesignIR(
                modules={"soc": ModuleDef(name="soc")},
                top_module="soc",
            )
            ctx = PluginExecutionContext(design=design, design_id="p1", config=cfg, tsdb=tsdb)
            spec = reg.create_dft_specification(cfg, ctx)
            rep = reg.process_dft_specification(spec, ctx)
            self.assertEqual(trace, ["first_ip", "second_ip", "third_ip"])
            self.assertEqual(list(rep.plugins_executed), ["first_ip", "second_ip", "third_ip"])
            self.assertEqual(len(rep.instrument_dirs), 3)

            # Dependency cycle detection
            cyc_reg = DftPluginRegistry()
            cyc_reg.register(_DepOrderedPlugin("a", "SecA", "ta", 10, ("b",), []))
            cyc_reg.register(_DepOrderedPlugin("b", "SecB", "tb", 20, ("a",), []))
            with self.assertRaises(ConstraintError) as ctx_cyc:
                cyc_reg.resolve_execution_order()
            self.assertEqual(ctx_cyc.exception.code, "CONS-004")

    def test_kb_context_gating_validation_and_registry_crud(self) -> None:
        sensor = _SampleSensorPlugin()
        with TessentShellRuntime() as rt:
            rt.dispatcher.register_plugin(sensor)
            # Inside wrong context (e.g., patterns -scan instead of dft*), KB command gating still applies
            rt.eval("set_context patterns -scan")
            with self.assertRaises(TessentContextError):
                rt.eval("report_ijtag_instruments")

            rt.eval("set_context dft -scan")
            # Duplicate registration rejected unless replace=True
            with self.assertRaises(ConstraintError):
                rt.dispatcher.register_plugin(_SampleSensorPlugin())
            rt.dispatcher.register_plugin(_SampleSensorPlugin(), replace=True)

            # Semantic validator hook catches out-of-range property when strict or plugin rule triggers
            rt.eval("create_dft_specification -design chip_x")
            rt.eval("set_config_value DftSpecification(chip_x)/SampleSensor -name sample_rate -value 50000")
            self.assertIn("FAIL", rt.eval("validate_dft_specification -ignore_errors"))
            self.assertTrue(rt.dispatcher.plugin_registry.unregister("sample_sensor"))
            self.assertIsNone(rt.dispatcher.plugin_registry.get("sample_sensor"))


if __name__ == "__main__":
    unittest.main()
