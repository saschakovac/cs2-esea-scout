# CS2 ESEA Scouting Workspace Guidelines

- Environment: run scripts with `.venv\Scripts\python.exe` (64-bit Python 3.12 managed by `uv`).
- Primary scripts:
  - `scripts/faceit_scout.py "<team_url_or_name>" --only-esea --download-demos`: fetches FACEIT/ESEA match history, map records, active lineup stats, and match room demo links.
  - `scripts/analyze_demos.py <demo_files_or_folders> [--team NAME] [--faceit-json PATH]`: unpacks `.dem`, `.zst`, `.gz`, `.bz2`, `.zip` demos, maps CS2 callouts, computes CT formations/anchors, T defaults/executes/utility, pistol playbooks, and renders 2D radar PNGs.
- Output folder: configured via `SCOUTING_ROOT` in `.env` (defaults to `reports/` if unset). Keep per-team outputs under `<SCOUTING_ROOT>/<Team Name>/` (`faceit_scout.*`, `demo_analysis.*`, `scouting_report.md`, `demos/`, `demos/unpacked/`, `radars/`).
