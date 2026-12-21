# CS2 ESEA / FACEIT Opponent Scouting Skill

Scout Counter-Strike 2 opponents on FACEIT and ESEA League using `awpy`, `demoparser2`, `zstandard`, and the FACEIT Data API v4.

## Install as an Agent Skill

```bash
npx skills add saschakovac/cs2-esea-scout
```

The first time you use the skill, your agent will:
1. Install Python dependencies (`uv sync` or `.venv` + `pip`) and download `awpy` nav and radar files (`scripts/bootstrap_assets.py`).
2. Ask you for the folder path where scouting reports should be saved (`SCOUTING_ROOT` in `.env`) and your `FACEIT_API_KEY`.

## What It Does
1. **FACEIT / ESEA Team & Veto Scout (`scripts/faceit_scout.py`)**
   - Takes a FACEIT team URL (`https://www.faceit.com/en/teams/<uuid>`), UUID, or team name.
   - Pulls recent ESEA regular-season and playoff officials from the current active season.
   - Summarizes opponent map preferences, permabans, comfort picks, weakest maps, and active 5-man roster stats.
   - Downloads `.dem.zst` files when a FACEIT Downloads API v2 key is configured, or lists prioritized FACEIT match room links.

2. **Multi-Demo Position & Tendency Analyzer (`scripts/analyze_demos.py`)**
   - Reads `.dem`, `.zst` / `.dem.zst`, `.gz` / `.dem.gz`, `.bz2`, and `.zip` demo archives.
   - Maps player coordinates to NA ESEA callouts (with Z-elevation splits for multi-level areas) and macro lanes (`A`, `Mid`, `B`).
   - Extracts CT/T formations (`+15s`), AWP rates, early CT aggression (`<= 22s`), early T utility (`<= 25s`), bomb plants by buy type, and pistol setups.
   - Generates 2D radar boards (`*_radar.png`) and `.docx` reports (`scripts/export_docx.py`).

## Manual Setup & CLI Usage
Requires Python `3.11` or `3.12` (64-bit), `uv` (recommended) or `pip`, and a free FACEIT Data API v4 key.

```powershell
# 1. Copy .env.example -> .env and set SCOUTING_ROOT and FACEIT_API_KEY
cp .env.example .env

# 2. Install dependencies and fetch awpy nav/radar files
uv sync
uv run python scripts/bootstrap_assets.py

# 3. Scout an ESEA team from their FACEIT URL
uv run python scripts/faceit_scout.py "https://www.faceit.com/en/teams/<TEAM_UUID>" --only-esea --download-demos

# 4. Analyze downloaded or local demos
uv run python scripts/analyze_demos.py --faceit-json "<SCOUTING_ROOT>/<Team Name>/faceit_scout.json"
```
