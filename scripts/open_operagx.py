from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import team_dir

OPERA_GX_PATHS = [
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Opera GX" / "opera.exe",
    Path(os.environ.get("ProgramFiles", "")) / "Opera GX" / "opera.exe",
    Path(os.environ.get("ProgramFiles(x86)", "")) / "Opera GX" / "opera.exe",
]


def find_operagx() -> Path:
    for p in OPERA_GX_PATHS:
        if p.is_file():
            return p
    raise FileNotFoundError("Could not find Opera GX (opera.exe) on this system.")


def collect_from_downloads(faceit_json: Path, downloads_dir: Path | None = None) -> list[Path]:
    data = json.loads(faceit_json.read_text(encoding="utf-8"))
    team_name = data["team"]["name"] or data["team"]["nickname"] or "Unknown Team"
    dest_dir = team_dir(team_name) / "demos"
    dl_dir = downloads_dir or (Path.home() / "Downloads")

    by_mid: dict[str, dict] = {}
    for t in data.get("demo_targets", []):
        mid = t.get("match_id")
        if mid and mid not in by_mid:
            by_mid[mid] = t

    moved: list[Path] = []
    if not dl_dir.is_dir():
        return moved

    for f in sorted(dl_dir.iterdir()):
        if not f.is_file() or not f.name.lower().endswith((".dem.zst", ".dem.gz", ".dem.bz2", ".dem")):
            continue
        matched_target = None
        for mid, t in by_mid.items():
            if mid in f.name:
                matched_target = t
                break
        if matched_target is None:
            continue

        # Determine map index from FACEIT filename pattern <match_id>-<map_idx>-1.dem.zst
        m = re.search(r"-(\d+)-\d+\.dem", f.name)
        idx = (int(m.group(1)) - 1) if m else 0
        maps = matched_target.get("maps") or []
        map_label = maps[idx] if 0 <= idx < len(maps) else (maps[0] if maps else "map")
        opp = re.sub(r"[^a-zA-Z0-9_-]+", "_", matched_target.get("opponent", "opp"))[:24]
        ext = ".dem.zst" if f.name.lower().endswith(".dem.zst") else (".dem.gz" if f.name.lower().endswith(".dem.gz") else ".dem")
        dest = dest_dir / f"{matched_target.get('date', 'unknown')}_{map_label}_vs_{opp}_{matched_target['match_id'][:8]}{ext}"
        shutil.move(str(f), str(dest))
        moved.append(dest)
    return moved


def main() -> None:
    parser = argparse.ArgumentParser(description="Open FACEIT match rooms in Opera GX or collect downloaded demos from Downloads.")
    parser.add_argument("faceit_json", help=r"Path to team's faceit_scout.json")
    parser.add_argument("--max-rooms", type=int, default=6, help="Max unique match room tabs to open in Opera GX (default: 6)")
    parser.add_argument("--collect", action="store_true", help="Move downloaded matching demos from ~/Downloads into <Team>/demos/")
    parser.add_argument("--downloads-dir", help="Custom Downloads folder path (default: ~/Downloads)")
    args = parser.parse_args()

    fpath = Path(args.faceit_json)
    if args.collect:
        moved = collect_from_downloads(fpath, Path(args.downloads_dir) if args.downloads_dir else None)
        print(f"Collected {len(moved)} demo(s):")
        for m in moved:
            print(f"  -> {m}")
        return

    data = json.loads(fpath.read_text(encoding="utf-8"))
    seen_urls: list[str] = []
    for t in data.get("demo_targets", []):
        url = t.get("faceit_room_url")
        if url and url not in seen_urls:
            seen_urls.append(url)
        if len(seen_urls) >= args.max_rooms:
            break

    if not seen_urls:
        print("No match room URLs found in faceit_scout.json.", file=sys.stderr)
        sys.exit(1)

    opera = find_operagx()
    subprocess.Popen([str(opera), *seen_urls], close_fds=True)
    print(f"Opened {len(seen_urls)} match room(s) in Opera GX ({opera}):")
    for u in seen_urls:
        print(f"  - {u}")


if __name__ == "__main__":
    main()
