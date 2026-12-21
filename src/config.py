from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = PROJECT_ROOT / "cache"
AWPY_CACHE_DIR = CACHE_DIR / "awpy_data"
MPL_CACHE_DIR = CACHE_DIR / "mpl"
UNPACKED_DEMOS_DIR = CACHE_DIR / "unpacked_demos"
PARSED_CACHE_DIR = CACHE_DIR / "parsed"
DEMOS_DIR = PROJECT_ROOT / "demos"
REPORTS_DIR = PROJECT_ROOT / "reports"

for d in (AWPY_CACHE_DIR, MPL_CACHE_DIR, UNPACKED_DEMOS_DIR, PARSED_CACHE_DIR, DEMOS_DIR, REPORTS_DIR):
    d.mkdir(parents=True, exist_ok=True)

# Must be set before importing awpy or matplotlib so sandboxed runs never touch AppData / ~/.awpy
os.environ.setdefault("AWPY_DATA_DIR", str(AWPY_CACHE_DIR))
os.environ.setdefault("MPLCONFIGDIR", str(MPL_CACHE_DIR))

load_dotenv(PROJECT_ROOT / ".env")

FACEIT_API_KEY = os.environ.get("FACEIT_API_KEY", "").strip()
FACEIT_DOWNLOADS_API_KEY = os.environ.get("FACEIT_DOWNLOADS_API_KEY", FACEIT_API_KEY).strip()

def _split_maps(val: str) -> list[str]:
    return [m.strip() for m in val.split(",") if m.strip()]

# All per-team scouting output (demos, reports, radars) lives under SCOUTING_ROOT/<Team Name>/
_scouting_root_env = os.environ.get("SCOUTING_ROOT", "").strip()
SCOUTING_ROOT = Path(_scouting_root_env).expanduser() if _scouting_root_env else REPORTS_DIR


def team_dir(team_name: str) -> Path:
    """Return (and create) <SCOUTING_ROOT>/<Team Name>/ with demos/ and radars/ subfolders."""
    import re as _re

    safe = _re.sub(r'[<>:"/\\|?*]+', "_", (team_name or "Unknown Team").strip()).strip(" .") or "Unknown Team"
    d = SCOUTING_ROOT / safe
    for sub in (d, d / "demos", d / "radars"):
        sub.mkdir(parents=True, exist_ok=True)
    return d


OUR_CORE_MAPS = _split_maps(os.environ.get("OUR_CORE_MAPS", "de_mirage,de_dust2,de_anubis,de_cache"))
OUR_FLOATER_MAPS = _split_maps(os.environ.get("OUR_FLOATER_MAPS", "de_ancient"))
OUR_PERMABAN_CANDIDATES = _split_maps(os.environ.get("OUR_PERMABAN_CANDIDATES", "de_nuke,de_inferno"))
