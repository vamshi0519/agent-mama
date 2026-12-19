"""Phase 84 (M106, M107, M108) Standalone Windows Packaging & Clean-PATH Release Tests."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from agent_mama.core import GENERIC_LIBERTY_TEXT
from agent_mama.shell.commands_visualizer import VISUALIZER_WINDOWS

ROOT = Path(__file__).resolve().parents[1]
RELEASE_DIR = ROOT / "release" / "AgentMAMA"
AGENT_MAMA_EXE = RELEASE_DIR / "AgentMAMA.exe"
TESSENT_EXE = RELEASE_DIR / "tessent.exe"


def _clean_windows_env() -> dict[str, str]:
    """Return a clean environment with zero Python or EDA tools on PATH."""
    env: dict[str, str] = {}
    for key in ("SystemRoot", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA"):
        if key in os.environ:
            env[key] = os.environ[key]
    sys32 = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32")
    env["PATH"] = sys32
    return env


class Phase84ReleasePackagingTests(unittest.TestCase):
    def test_m106_standalone_agent_mama_exe_visualizer_13_windows(self) -> None:
        self.assertTrue(AGENT_MAMA_EXE.is_file(), f"Missing standalone binary: {AGENT_MAMA_EXE}")
        res = subprocess.run(
            [str(AGENT_MAMA_EXE), "--smoke-test"],
            env=_clean_windows_env(),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"AgentMAMA.exe --smoke-test failed:\n{res.stdout}\n{res.stderr}")
        payload = json.loads(res.stdout)
        self.assertEqual(payload.get("status"), "ok")
        self.assertEqual(payload.get("windows_count"), 13)
        avail = payload.get("available_windows", [])
        for win_name in VISUALIZER_WINDOWS:
            self.assertIn(win_name, avail)

    def test_m107_standalone_tessent_exe_clean_path_end_to_end_flow(self) -> None:
        self.assertTrue(TESSENT_EXE.is_file(), f"Missing standalone binary: {TESSENT_EXE}")
        env = _clean_windows_env()

        ver_res = subprocess.run(
            [str(TESSENT_EXE), "-version"],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(ver_res.returncode, 0, ver_res.stderr)
        self.assertIn("1.0", ver_res.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            lib_path = tdir / "std.lib"
            lib_path.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            v_path = tdir / "alu_rel.v"
            v_path.write_text(
                "\n".join(
                    [
                        "module alu_rel (clk, a0, a1, b0, b1, sel, y0, y1);",
                        "  input clk, a0, a1, b0, b1, sel;",
                        "  output y0, y1;",
                        "  wire p0, p1, q0, q1, m;",
                        "  GEN_XOR2 u_x0 (.A(a0), .B(b0), .Y(p0));",
                        "  GEN_AND2 u_a0 (.A(a1), .B(b1), .Y(p1));",
                        "  GEN_DFF  u_f0 (.D(p0), .CK(clk), .Q(q0));",
                        "  GEN_DFF  u_f1 (.D(p1), .CK(clk), .Q(q1));",
                        "  GEN_MUX2 u_m0 (.A(q0), .B(q1), .S(sel), .Y(m));",
                        "  GEN_BUF  u_b0 (.A(m), .Y(y0));",
                        "  GEN_XOR2 u_y1 (.A(q0), .B(q1), .Y(y1));",
                        "endmodule",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            atpg_base = (tdir / "alu_atpg").as_posix()
            tb_par = (tdir / "tb_par.v").as_posix()
            tb_ser = (tdir / "tb_ser.v").as_posix()
            do_path = tdir / "flow.do"
            log_path = tdir / "flow.log"
            do_path.write_text(
                "\n".join(
                    [
                        "set_context dft -scan",
                        f"read_liberty {lib_path.as_posix()}",
                        f"read_verilog {v_path.as_posix()}",
                        "set_current_design alu_rel",
                        "add_clocks 0 clk -period 100",
                        "set_system_mode analysis -ignore_errors",
                        "insert_test_logic -scan on",
                        f"write_atpg_setup {atpg_base} -verilog -replace",
                        "set_context patterns -scan -force",
                        f"read_liberty {lib_path.as_posix()}",
                        f"read_verilog {atpg_base}.vg",
                        "set_current_design alu_rel",
                        f"dofile {atpg_base}.dofile",
                        "set_random_patterns on -batch_size 8 -max_passes 1 -seed 3",
                        "set_atpg_limits -abort_limit 50 -x_fill 0",
                        "set_system_mode analysis -ignore_errors",
                        "create_faults",
                        "create_patterns -auto",
                        f"write_patterns {tb_par} -verilog -replace -parallel",
                        f"write_patterns {tb_ser} -verilog -replace -serial",
                        f"run_testbench_simulations {tb_par}",
                        f"run_testbench_simulations {tb_ser}",
                        "exit 0",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            run_res = subprocess.run(
                [
                    str(TESSENT_EXE),
                    "-shell",
                    "-dofile",
                    str(do_path),
                    "-logfile",
                    str(log_path),
                    "-replace",
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(
                run_res.returncode,
                0,
                f"tessent.exe batch flow failed (rc={run_res.returncode}):\n{run_res.stdout}\n{run_res.stderr}",
            )
            self.assertTrue(log_path.is_file())
            log_text = log_path.read_text(encoding="utf-8")
            self.assertIn("mode=parallel", log_text)
            self.assertIn("mode=serial", log_text)
            self.assertEqual(log_text.lower().count("no error between simulated and expected patterns"), 2)

    def test_m108_release_artifacts_checksums_and_docs(self) -> None:
        self.assertTrue((ROOT / "AgentMAMA.spec").is_file())
        self.assertTrue((ROOT / "build_release.py").is_file())
        self.assertTrue((ROOT / "README.md").is_file())

        manifest_path = RELEASE_DIR / "release_manifest.json"
        sums_path = RELEASE_DIR / "SHA256SUMS.txt"
        self.assertTrue(manifest_path.is_file())
        self.assertTrue(sums_path.is_file())

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("product"), "Agent MAMA")
        self.assertEqual(manifest.get("executables"), ["AgentMAMA.exe", "tessent.exe"])

        checksum_map: dict[str, str] = {}
        for line in sums_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            digest, rel = line.split("  ", 1)
            checksum_map[rel] = digest

        for critical in ("AgentMAMA.exe", "tessent.exe", "README.md", "app/agent_mama_main.py"):
            self.assertIn(critical, checksum_map)
            actual = hashlib.sha256((RELEASE_DIR / critical).read_bytes()).hexdigest()
            self.assertEqual(actual, checksum_map[critical], f"Checksum mismatch for {critical}")


if __name__ == "__main__":
    unittest.main()
