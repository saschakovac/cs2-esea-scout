---
name: cs2-esea-scout
description: >-
  Counter-Strike 2 (CS2) opponent scouting and demo analysis for FACEIT and ESEA League teams.
  Use whenever the user shares a FACEIT team URL, FACEIT match room URL, ESEA opponent name, or local CS2 demo files
  (.dem, .zst, .dem.zst, .gz, .bz2, .zip) and wants map pool/veto analysis, player positions, CT setups, T tendencies,
  pistol strats, or 2D radar scouting boards.
---

# CS2 ESEA & FACEIT Opponent Scouting Skill

Run opponent scouting using the Python scripts in `<SKILL_DIR>` (the folder containing this `SKILL.md`).

Run commands from `<SKILL_DIR>` or pass full paths to it:
- Windows Python: `<SKILL_DIR>\.venv\Scripts\python.exe`
- macOS/Linux Python: `<SKILL_DIR>/.venv/bin/python`
- Or: `uv run --project "<SKILL_DIR>" python ...`

---

## First-Time Setup Check (Required Before Any Scouting Run)

Before running a scouting script on a machine for the first time, check `<SKILL_DIR>`:

1. **Check `.env` and `SCOUTING_ROOT` (prompt the user if missing):**
   Check if `<SKILL_DIR>/.env` exists and has a non-empty `SCOUTING_ROOT` (plus `FACEIT_API_KEY` if scouting FACEIT/ESEA URLs).
   - If `.env` is missing or `SCOUTING_ROOT` is blank:
     Stop and ask the user for:
     1. The folder path where all scouting reports, downloaded demos, and 2D radar boards should be saved (for example, `E:\demos\scouting` on Windows or `~/cs2-scouting-reports` on macOS/Linux).
     2. Their FACEIT Data API v4 key, if `FACEIT_API_KEY` is blank and they want FACEIT/ESEA lookups (they can paste it or put it in `<SKILL_DIR>/.env` themselves).
   - Copy `.env.example` to `.env` if needed, then write `SCOUTING_ROOT=<user_provided_path>` into `<SKILL_DIR>/.env`. Never print or log `FACEIT_API_KEY`.

2. **Check Python environment and cached assets:**
   - If `<SKILL_DIR>/.venv` does not exist, run `uv sync` in `<SKILL_DIR>` (or `python -m venv .venv` and `pip install demoparser2 awpy zstandard httpx python-dotenv polars pyarrow matplotlib numpy python-docx`).
   - If `<SKILL_DIR>/cache/awpy_data` is empty or missing nav/radar files, run `<PYTHON> scripts/bootstrap_assets.py` once to download `awpy` nav meshes and radar images.

---

## Map Pool Rules
- Focus on the opponent team's map preferences, bans, comfort picks, and weak maps across all 7 maps.
- `.env` map lists (`OUR_CORE_MAPS`, `OUR_FLOATER_MAPS`, `OUR_PERMABAN_CANDIDATES`) are reference-only since rosters and map pools change. Do not filter out opponent maps or over-weight old pool tags when recommending bans, picks, or demo downloads.
- `<SKILL_DIR>/callout_aliases.json` stores custom callout renames (`aliases`), `lane_overrides`, and `custom_boxes`. If the user sends an annotated minimap image with renamed or circled callouts, update `callout_aliases.json` or `src/callout_atlas.py` and re-run `scripts/export_callout_maps.py`.

## Output Layout
Everything for a scouted team goes in one folder under `SCOUTING_ROOT` (`<SCOUTING_ROOT>/<Team Name>/`):
```text
<SCOUTING_ROOT>/<Team Name>/
  faceit_scout.md / .json      <- map pool, veto, roster (faceit_scout.py)
  demo_analysis.md / .json     <- positions & tendencies (analyze_demos.py)
  scouting_report.md           <- final written report for the user
  demos/                       <- downloaded .dem.zst / .dem.gz files
  demos/unpacked/              <- auto-decompressed .dem copies
  radars/                      <- *_radar.png boards
```
The scripts create these folders from `SCOUTING_ROOT` in `.env`. Move any demos downloaded by the browser subagent into `<SCOUTING_ROOT>/<Team Name>/demos/`. Do not leave scouting output in `<SKILL_DIR>/reports/`.

---

## Workflow

### Step 1: Scout FACEIT / ESEA Team Map Pool, Vetoes & Match Rooms
When given a FACEIT team URL (`https://www.faceit.com/en/teams/<uuid>`), team UUID, or team name, run `faceit_scout.py` (needs network access). By default, it detects and scouts only the most recent ESEA season that has started:

```powershell
<PYTHON> <SKILL_DIR>/scripts/faceit_scout.py "<TEAM_URL_OR_NAME>" --only-esea --max-matches 50 --download-demos --max-demos 30
```

*(Pass `--all-seasons` or `--comp-filter` only if the user asks for an older or specific season; add `--include-pugs` only if the team has zero league officials.)*

Outputs go to `<SCOUTING_ROOT>/<Team Name>/faceit_scout.json` and `.md`:
1. Opponent permabans, avoided maps, comfort picks, and weakest played maps across all 7 maps.
2. Active 5-man starting roster (detected across officials, including stand-ins not on the static team page) with ADR, K/D, and HS%.
3. Demo fetch status:
   - If `FACEIT_DOWNLOADS_API_KEY` has FACEIT Downloads API v2 access (`authorized`), `.dem.zst` files download automatically to `<SCOUTING_ROOT>/<Team Name>/demos/`.
   - If `downloads_api_status` is `forbidden`, `faceit_scout.py` writes a prioritized table of `faceit_room_url` match rooms.

### Step 2: Acquire `.dem.zst` Demos via Browser Subagent (When Not Local)
If `downloads_api_status` is `forbidden`:
1. Check if matching demos already exist in `<SCOUTING_ROOT>/<Team Name>/demos/`.
2. Otherwise, send the `browser` subagent to the target `faceit_room_url` links covering both Regular Season and Playoffs of the current season.
   - Download one demo at a time:
     1. Click **"Watch Demo"** for the current map.
     2. Wait until that exact `.dem.zst` file finishes downloading (present with non-zero size).
     3. If the CDN redirect shows `canceled`, retry that demo up to 3 times.
     4. Only after the current demo finishes, move on to the next one.
   - If the browser hits a FACEIT login prompt or Cloudflare check, pause and ask the user to sign in or complete it in the browser pane, then resume the same browser subagent.
   - Move finished `.dem.zst` files from `browser_sandbox/downloads` into `<SCOUTING_ROOT>/<Team Name>/demos/` named `<date>_<map>_vs_<opponent>.dem.zst`.

### Step 3: Run Multi-Demo Position & Tendency Analysis
Run `analyze_demos.py` against the team's FACEIT JSON; with no demo paths given, it reads `<SCOUTING_ROOT>/<Team Name>/demos/` and writes outputs back to the team folder:

```powershell
<PYTHON> <SKILL_DIR>/scripts/analyze_demos.py --faceit-json "<SCOUTING_ROOT>/<Team Name>/faceit_scout.json"
```

Useful flags for `analyze_demos.py`:
- `--team "<TeamOrPlayerName>"`: Scout a specific team without `--faceit-json` (matches clan name or any player nickname on that side).
- `--players "nick1,nick2,..."`: Match specific player nicknames.
- `--map de_mirage`: Filter to one map.
- With no `--team` flag: across 2+ demos, it detects the recurring team; on 1 demo, it outputs both teams.

### Step 4: Inspect 2D Radar Boards & Write the Report
1. Inspect each `radars/<team>_<map>_radar.png` with `read_file` (CT `+15s` anchor clusters, T `+15s` defaults + gold star bomb plants, and green/red opening duel spots).
2. Write the IGL report to `<SCOUTING_ROOT>/<Team Name>/scouting_report.md`, then export the `.md` files in the team folder to `.docx` (with embedded radar boards):
   ```powershell
   <PYTHON> <SKILL_DIR>/scripts/export_docx.py "<SCOUTING_ROOT>/<Team Name>"
   ```
   If presenting as an artifact, copy the radar PNGs into `<Artifact Directory Path>` before embedding.
3. Cover these IGL takeaways:
   - **Veto Plan:** What to ban, what to pick, and what decider to steer toward.
   - **Per-Map Rifler Positions:** Do not lump riflers into generic cross-map roles (like "mid rotator"). List positions map-by-map for every map analyzed: name the primary AWPer once, then list each rifler's CT hold (`+15s`) and T default (`+15s`) with percentages on that map.
   - **Weak CT Anchors & Rotations:** Solo low-ADR anchors, primary CT formation (`2-1-2` vs `1-3-1`), who holds the AWP, and timestamps/zones of early CT aggression (`<= 22s`).
   - **T-Side Tells:** Default-heavy vs. execute-heavy read (from `+15s` lane spread, pre-plant util/rnd, and `>=3`-nade 10s bursts), early utility in the first 25s, lurker habits, and bombsite preference on full buys vs. force/eco buys.
   - **Pistol Round Anti-Strats:** Round 1 and Round 13 setups/rushes seen across the demos.

### Step 5: Clean Up Demo Files After Scouting
Once all reports (`faceit_scout.*`, `demo_analysis.*`, `scouting_report.*`, any requested `antistrat_*.*`, and `.docx` files) and `radars/*.png` are saved, delete the downloaded demos, archives, and unpacked `.dem` files inside `<SCOUTING_ROOT>/<Team Name>/demos/` (pass `--cleanup-demos` to `analyze_demos.py`, or remove `<SCOUTING_ROOT>/<Team Name>/demos/*` after any `antistrat_map.py` runs).

### Step 6: Per-Map Anti-Strat Plan (Only When Requested)
Only run this if the user asks for an anti-strat plan on a specific map (for example, *"give me an anti-strat plan for Cache"* or *"how do we counter their Mirage"*):

```powershell
<PYTHON> <SKILL_DIR>/scripts/antistrat_map.py --map <MAP_NAME> --faceit-json "<SCOUTING_ROOT>/<Team Name>/faceit_scout.json"
```

This writes `<SCOUTING_ROOT>/<Team Name>/antistrat_<map>.md` and `.json` with CT/T pistol trajectories (`+8s -> +15s -> +22s`), Round 2 after-pistol buys and setups, eco/force stack tendencies, and gun-round counters. Summarize the CT and T gameplan for the user.
