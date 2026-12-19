# Agent MAMA v1.0 — Standalone Tessent-Compatible DFT & ATPG Platform

Agent MAMA is a self-contained, zero-external-dependency DFT, Scan Insertion, PODEM/FAN ATPG, Event-Driven Testbench Simulation, and 13-Pane Tessent Visualizer platform.

## Standalone Windows Release (`release/AgentMAMA/`)

The standalone distribution under `release/AgentMAMA/` bundles its own Python runtime, `agent_mama` engine, embedded Knowledge Bases (`commands_kb.json`, `drc_kb.json`), and Visualizer UI assets with **zero external Python or EDA tool dependencies**:

- **`AgentMAMA.exe`** — Launches the interactive **Tessent Visualizer** (all 13 panes: Instance Browser, Library Browser, DRC Browser, Flat/Hierarchical Schematic, HDL Viewer, Wave Generator, Pin Data, Diagnosis Reports, Transcript Console, and Instance/Pin/Gate Search) hosted natively via Microsoft Edge/WebView2 `--app` mode.
  - Smoke check: `AgentMAMA.exe --smoke-test`
  - Headless server: `AgentMAMA.exe --visualizer --no-browser --port 8080`
- **`tessent.exe`** — Drop-in batch CLI compatible with `tessent -shell -dofile ...` flags:
  - Example:
    ```bat
    tessent.exe -shell -dofile flow.do -logfile flow.log -replace
    ```
  - Supports `-shell`, `-dofile`, `-command` / `-c`, `-logfile`, `-replace`, `-tsdb_dir`, `-abort_on_error`, `-no_abort_on_error`, `-version`, and `-help`.

## Building the Standalone Release

```powershell
python build_release.py
```

Outputs `release/AgentMAMA/AgentMAMA.exe`, `release/AgentMAMA/tessent.exe`, `release/AgentMAMA/runtime/`, `release/AgentMAMA/app/`, `release/AgentMAMA/SHA256SUMS.txt`, and `release/AgentMAMA/release_manifest.json`. A PyInstaller spec is also provided in `AgentMAMA.spec`.

## Verification

Run the full regression suite (Phases 01–84, Milestones M001–M108):

```powershell
python -m unittest discover -s tests
```
