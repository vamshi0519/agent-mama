# Phase 84 Implementation Plan: Standalone Windows Packaging & Final Release Verification

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage L — Tessent Visualizer (13 Panes), Multi-Agent Brain, QA & Standalone Release
> **Phase:** Phase 84 — Standalone Windows Packaging & Final Release Verification
> **Milestones Covered:** `M106`, `M107`, `M108`
> **Status:** Completed
> **Primary Modules:** `agent_mama/ui/desktop.py` (new), `agent_mama/cli.py`, `agent_mama_main.py`, `AgentMAMA.spec` (new), `build_release.py` (new), `README.md` (new), `release/AgentMAMA/`, `tests/test_phase84_release_packaging.py` (new)

---

## 1. Goal & Scope

Package Agent MAMA into a self-contained, zero-dependency Windows v1.0 release under `release/AgentMAMA/` containing **`AgentMAMA.exe`** (GUI Visualizer + Shell desktop host) and **`tessent.exe`** (Headless Batch CLI), verify both executables on a clean environment with **zero Python or EDA tools on `PATH`**, and publish release checksums and documentation (**Milestones M106, M107, M108**):

1. **Native Desktop Visualizer Host (`agent_mama/ui/desktop.py` + `agent_mama/cli.py` + `agent_mama_main.py`):**
   - Implement `launch_visualizer_desktop(...)` in `agent_mama/ui/desktop.py`:
     - Boots `VisualizerServer` bound to `127.0.0.1:0` (ephemeral port) with bundled static UI (`agent_mama/ui/static/`).
     - Resolves bundled static/KB assets cleanly in both source mode and frozen/portable release mode (`sys._MEIPASS` / `AGENT_MAMA_HOME` / executable-relative paths).
     - Launches a native app-mode desktop window via Windows Edge/WebView2 (`msedge.exe --app=http://127.0.0.1:<port>/ --new-window`), with graceful fallback to `webbrowser.open(...)` and `--no-browser` / `--smoke-test` headless verification flags.
   - Wire `--visualizer` / `-visualizer` in `agent_mama/cli.py` (`run_cli`) and add `tessent_main()` / `gui_main()` support in `agent_mama_main.py`.

2. **PyInstaller Spec & Portable Standalone Windows Builder (`AgentMAMA.spec` + `build_release.py`):**
   - Author `AgentMAMA.spec` bundling `agent_mama_main.py`, `agent_mama` subpackages, `agent_mama/knowledge/commands_kb.json`, `agent_mama/knowledge/drc_kb.json`, and `agent_mama/ui/static/`.
   - Author `build_release.py` to assemble `release/AgentMAMA/`:
     - Uses PyInstaller when installed, or builds a **zero-external-dependency portable Windows distribution** (`release/AgentMAMA/runtime/` self-contained Python runtime + `agent_mama` + bundled KBs + static UI) and compiles native Windows PE executables **`AgentMAMA.exe`** (GUI Visualizer launcher) and **`tessent.exe`** (console batch CLI launcher) via Windows' built-in `.NET` C# compiler (`csc.exe`).
     - Generates `release/AgentMAMA/SHA256SUMS.txt` covering all release binaries and bundle artifacts.
     - Supports `--verify` / `--clean` flags and outputs a structured release manifest (`release/AgentMAMA/release_manifest.json`).

3. **Clean-Environment Verification (`M106` & `M107`) & Final v1.0 Sign-Off (`M108`):**
   - **Clean `PATH` Execution Test:** Launch `tessent.exe -shell -dofile ...` with `PATH` stripped of Python/EDA directories (`PATH=C:\Windows\System32`) to prove zero external dependencies.
   - Verify full end-to-end **RTL → Scan Insertion → ATPG → Parallel & Serial Testbench Simulation** batch flow via `tessent.exe -shell -dofile ... -logfile ... -replace` (**M107**).
   - Verify `AgentMAMA.exe --smoke-test` (or headless Visualizer boot) serves all **13 Visualizer windows**, static assets, and JSON-RPC endpoints cleanly (**M106**).
   - Write comprehensive `README.md` with v1.0 architecture, quickstart, `AgentMAMA.exe` Visualizer guide, `tessent.exe` CLI reference, and release verification instructions (**M108**).

---

## 2. Step-by-Step Implementation Plan

### Step 1: Desktop Host & Entrypoint Wiring (`agent_mama/ui/desktop.py`, `agent_mama/cli.py`, `agent_mama_main.py`)
1. Create `agent_mama/ui/desktop.py` (Layer 5) with frozen/portable asset path resolution, `VisualizerServer` startup, Edge/WebView2 `--app` window launch, and `--smoke-test` health verification.
2. Update `agent_mama/cli.py` to support `--visualizer` / `-visualizer` launch and `tessent` vs `agent-mama` entrypoint dispatch.

### Step 2: Release Packaging Infrastructure (`AgentMAMA.spec`, `build_release.py`, `README.md`)
1. Create `AgentMAMA.spec` for PyInstaller single-dir / dual-executable packaging.
2. Create `build_release.py` to populate `release/AgentMAMA/` (portable Python runtime + `agent_mama` + KBs + static UI + native `AgentMAMA.exe` & `tessent.exe` PE binaries + `SHA256SUMS.txt` + `release_manifest.json`).
3. Create `README.md` documenting v1.0 standalone usage, 13 Visualizer panes, `tessent.exe -shell` CLI, and verification.

### Step 3: Build Standalone Release & Run Clean-Environment Verification (`tests/test_phase84_release_packaging.py`)
1. Run `python build_release.py` to produce `release/AgentMAMA/AgentMAMA.exe`, `release/AgentMAMA/tessent.exe`, and `release/AgentMAMA/SHA256SUMS.txt`.
2. Write `tests/test_phase84_release_packaging.py` verifying:
   - `M106`: `AgentMAMA.exe` launches cleanly, binds `VisualizerServer`, serves static HTML/JS/CSS, and reports all 13 Visualizer windows operational via HTTP/snapshot.
   - `M107`: `tessent.exe -shell -dofile ...` executes full RTL → Scan Insertion → ATPG → Parallel & Serial simulation with a stripped `PATH` (zero Python/EDA tools on `PATH`) and exits `0`.
   - `M108`: `SHA256SUMS.txt` checksums match all release artifacts, `README.md` and `AgentMAMA.spec` are present and valid, and all Phase 01–84 tests pass.
3. Run `test_phase84_release_packaging.py`, `test_phase01_architecture.py`, and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/ui/desktop.py` (new — Layer-5 native Windows Edge/WebView2 Visualizer host & smoke-test entrypoint)
- `agent_mama/cli.py` (update — `--visualizer` wiring & portable entrypoint hardening)
- `agent_mama_main.py` (update — unified GUI / `tessent` entrypoint flags)
- `AgentMAMA.spec` (new — PyInstaller specification for `AgentMAMA.exe` & `tessent.exe`)
- `build_release.py` (new — standalone Windows release builder & SHA-256 manifest generator)
- `README.md` (new — v1.0 standalone release documentation)
- `release/AgentMAMA/` (generated — `AgentMAMA.exe`, `tessent.exe`, `runtime/`, `SHA256SUMS.txt`, `release_manifest.json`)
- `tests/test_phase84_release_packaging.py` (new — verification suite for `M106`, `M107`, `M108`)
