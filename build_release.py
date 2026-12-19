"""Standalone Windows v1.0 Release Builder for Agent MAMA (Phase 84, M106-M108).

Builds a self-contained, zero-external-dependency Windows distribution in
``release/AgentMAMA/`` containing:
  - ``AgentMAMA.exe`` (GUI Visualizer + Shell desktop host)
  - ``tessent.exe``   (Headless Batch CLI entrypoint)
  - ``runtime/``      (self-contained Python runtime)
  - ``app/``          (``agent_mama`` package, KBs, static UI assets)
  - ``SHA256SUMS.txt`` & ``release_manifest.json``
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
RELEASE_DIR = ROOT / "release" / "AgentMAMA"

_CS_LAUNCHER_TEMPLATE = r"""
using System;
using System.Diagnostics;
using System.IO;
using System.Text;

internal static class Launcher
{
    private static string QuoteArg(string arg)
    {
        if (arg == null) return "\"\"";
        if (arg.Length == 0) return "\"\"";
        bool needsQuotes = false;
        foreach (char c in arg)
        {
            if (char.IsWhiteSpace(c) || c == '"')
            {
                needsQuotes = true;
                break;
            }
        }
        if (!needsQuotes) return arg;
        var sb = new StringBuilder("\"");
        int backslashes = 0;
        foreach (char c in arg)
        {
            if (c == '\\')
            {
                backslashes++;
            }
            else if (c == '"')
            {
                sb.Append('\\', backslashes * 2 + 1);
                sb.Append('"');
                backslashes = 0;
            }
            else
            {
                if (backslashes > 0) sb.Append('\\', backslashes);
                backslashes = 0;
                sb.Append(c);
            }
        }
        if (backslashes > 0) sb.Append('\\', backslashes * 2);
        sb.Append('"');
        return sb.ToString();
    }

    [STAThread]
    private static int Main(string[] args)
    {
        string baseDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
        string runtimeDir = Path.Combine(baseDir, "runtime");
        string appDir = Path.Combine(baseDir, "app");
        string pythonExe = Path.Combine(runtimeDir, "python.exe");
        if (!File.Exists(pythonExe))
        {
            Console.Error.WriteLine("// Error: Bundled runtime not found at " + pythonExe);
            return 1;
        }

        var psi = new ProcessStartInfo();
        psi.FileName = pythonExe;
        psi.UseShellExecute = false;
        psi.WorkingDirectory = Environment.CurrentDirectory;
        psi.EnvironmentVariables["AGENT_MAMA_HOME"] = appDir;
        psi.EnvironmentVariables["PYTHONPATH"] = appDir;
        psi.EnvironmentVariables["PYTHONHOME"] = runtimeDir;
        psi.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
        psi.EnvironmentVariables["PYTHONUTF8"] = "1";

        var pyArgs = new StringBuilder();
        pyArgs.Append("-I -E -c ");
        pyArgs.Append(QuoteArg(__ENTRYPOINT_CODE__));
        foreach (string a in args)
        {
            pyArgs.Append(' ');
            pyArgs.Append(QuoteArg(a));
        }
        psi.Arguments = pyArgs.ToString();

        using (var proc = Process.Start(psi))
        {
            proc.WaitForExit();
            return proc.ExitCode;
        }
    }
}
"""


def _find_csc_exe() -> Path:
    fw_root = Path(r"C:\Windows\Microsoft.NET\Framework64")
    cands = sorted(fw_root.glob("v4*/csc.exe"), reverse=True)
    if not cands:
        fw32 = Path(r"C:\Windows\Microsoft.NET\Framework")
        cands = sorted(fw32.glob("v4*/csc.exe"), reverse=True)
    if not cands:
        raise FileNotFoundError("Windows .NET csc.exe compiler not found.")
    return cands[0]


def _copy_portable_runtime(dst_runtime: Path) -> None:
    base = Path(sys.base_prefix).resolve()
    dst_runtime.mkdir(parents=True, exist_ok=True)

    for fname in ("python.exe", "pythonw.exe", "python3.dll", "python312.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        src = base / fname
        if src.is_file():
            shutil.copy2(src, dst_runtime / fname)
    for dll in base.glob("python3*.dll"):
        if not (dst_runtime / dll.name).exists():
            shutil.copy2(dll, dst_runtime / dll.name)

    src_dlls = base / "DLLs"
    if src_dlls.is_dir():
        shutil.copytree(
            src_dlls,
            dst_runtime / "DLLs",
            ignore=shutil.ignore_patterns("__pycache__", "*.pdb", "_tkinter*", "tcl*", "tk*"),
            dirs_exist_ok=True,
        )

    src_lib = base / "Lib"
    if src_lib.is_dir():
        shutil.copytree(
            src_lib,
            dst_runtime / "Lib",
            ignore=shutil.ignore_patterns(
                "__pycache__",
                "*.pyc",
                "site-packages",
                "test",
                "tests",
                "tkinter",
                "idlelib",
                "ensurepip",
                "venv",
                "turtledemo",
            ),
            dirs_exist_ok=True,
        )


def _copy_app_bundle(dst_app: Path) -> None:
    dst_app.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "agent_mama_main.py", dst_app / "agent_mama_main.py")
    shutil.copytree(
        ROOT / "agent_mama",
        dst_app / "agent_mama",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        dirs_exist_ok=True,
    )


def _compile_launcher(csc_exe: Path, out_exe: Path, entrypoint_py: str, *, work_dir: Path) -> None:
    cs_path = work_dir / f"{out_exe.stem}_launcher.cs"
    cs_code = _CS_LAUNCHER_TEMPLATE.replace("__ENTRYPOINT_CODE__", json.dumps(entrypoint_py))
    cs_path.write_text(cs_code, encoding="utf-8")
    cmd = [
        str(csc_exe),
        "/nologo",
        "/optimize+",
        "/target:exe",
        f"/out:{out_exe}",
        str(cs_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"csc.exe failed for {out_exe.name}:\n{res.stdout}\n{res.stderr}")
    cs_path.unlink(missing_ok=True)


def _write_checksums(release_dir: Path) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    lines: list[str] = []
    for p in sorted(release_dir.rglob("*")):
        if not p.is_file() or p.name in ("SHA256SUMS.txt", "release_manifest.json"):
            continue
        rel = p.relative_to(release_dir).as_posix()
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        lines.append(f"{digest}  {rel}")
        entries.append({"path": rel, "sha256": digest, "bytes": p.stat().st_size})
    (release_dir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return entries


def build_release(*, release_dir: Path = RELEASE_DIR, clean: bool = True) -> Path:
    if clean and release_dir.exists():
        shutil.rmtree(release_dir)
    release_dir.mkdir(parents=True, exist_ok=True)

    _copy_portable_runtime(release_dir / "runtime")
    _copy_app_bundle(release_dir / "app")

    csc_exe = _find_csc_exe()
    _compile_launcher(
        csc_exe,
        release_dir / "AgentMAMA.exe",
        "import sys; from pathlib import Path; sys.path.insert(0, str(Path(sys.executable).resolve().parent.parent / 'app')); from agent_mama_main import main; sys.exit(main())",
        work_dir=release_dir,
    )
    _compile_launcher(
        csc_exe,
        release_dir / "tessent.exe",
        "import sys; from pathlib import Path; sys.path.insert(0, str(Path(sys.executable).resolve().parent.parent / 'app')); from agent_mama_main import tessent_main; sys.exit(tessent_main())",
        work_dir=release_dir,
    )
    shutil.copy2(ROOT / "README.md", release_dir / "README.md")

    checksums = _write_checksums(release_dir)
    manifest = {
        "product": "Agent MAMA",
        "version": "1.0.0",
        "executables": ["AgentMAMA.exe", "tessent.exe"],
        "file_count": len(checksums),
        "total_bytes": sum(int(e["bytes"]) for e in checksums),
    }
    (release_dir / "release_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return release_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="Build standalone Windows release in release/AgentMAMA/.")
    parser.add_argument("--no-clean", action="store_true", help="Do not wipe existing release directory first.")
    args = parser.parse_args()
    out = build_release(clean=not args.no_clean)
    print(f"Built standalone Windows release at: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
