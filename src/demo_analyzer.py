from __future__ import annotations

import bz2
import gzip
import hashlib
import json
import math
import re
import shutil
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import src.config as cfg  # noqa: F401 - sets AWPY_DATA_DIR and MPLCONFIGDIR
from src.callout_atlas import PolygonAtlas, get_atlas_lanes

import awpy
import awpy.data
import awpy.plot
import matplotlib
matplotlib.use("Agg")
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
import polars as pl
import zstandard as zstd


ROUND_TIME_SECONDS = 115.0  # Standard CS2 competitive round timer (1:55)


def format_round_clock(elapsed_s: float) -> str:
    rem = max(0.0, ROUND_TIME_SECONDS - elapsed_s)
    mins = int(rem // 60)
    secs = int(rem % 60)
    return f"{mins}:{secs:02d}"


# ---------------------------------------------------------------------------
# 1. Multi-format Demo Discovery & Decompression (.dem, .zst, .gz, .bz2, .zip)
# ---------------------------------------------------------------------------

SUPPORTED_SUFFIXES = (".dem", ".zst", ".gz", ".bz2", ".zip")


def _clean_stem(p: Path) -> str:
    name = p.name
    for ext in (".dem.zst", ".dem.gz", ".dem.bz2", ".dem.zip", ".bz.gz", ".dem", ".zst", ".gz", ".bz2", ".zip"):
        if name.lower().endswith(ext):
            return name[: -len(ext)]
    return p.stem


def discover_and_unpack_demos(inputs: list[str | Path], max_demos: int | None = None) -> list[Path]:
    raw_files: list[Path] = []
    for inp in inputs:
        p = Path(inp)
        if not p.exists():
            raise FileNotFoundError(f"Demo path not found: {p}")
        if p.is_file():
            raw_files.append(p)
        else:
            for child in sorted(p.rglob("*")):
                if child.is_file() and child.name.lower().endswith(SUPPORTED_SUFFIXES):
                    # Skip non-demo metadata files like .dem.json
                    if child.name.lower().endswith(".json"):
                        continue
                    # Skip our own decompressed cache copies; the source archive maps to them already
                    if "unpacked" in {part.lower() for part in child.relative_to(p).parts[:-1]}:
                        continue
                    raw_files.append(child)

    # Prefer raw .dem over compressed archives when both exist with identical clean stem
    by_stem: dict[str, Path] = {}
    for f in raw_files:
        stem = _clean_stem(f).lower()
        existing = by_stem.get(stem)
        if existing is None:
            by_stem[stem] = f
        elif f.name.lower().endswith(".dem") and not existing.name.lower().endswith(".dem"):
            by_stem[stem] = f

    selected = list(by_stem.values())
    if max_demos is not None:
        selected = selected[:max_demos]

    unpacked: list[Path] = []
    for f in selected:
        try:
            dem_paths = _unpack_single(f)
            unpacked.extend(dem_paths)
        except Exception as exc:
            print(f"[WARN] Skipping {f}: {exc}")
    return unpacked


def _cache_dest_for(src: Path, subname: str = "") -> Path:
    stat = src.stat()
    sig = f"{src.resolve()}|{stat.st_size}|{int(stat.st_mtime)}|{subname}"
    digest = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:10]
    base = re.sub(r"[^a-zA-Z0-9_.-]+", "_", subname or _clean_stem(src))
    if not base.lower().endswith(".dem"):
        base += ".dem"
    return cfg.UNPACKED_DEMOS_DIR / f"{digest}_{base}"


def _unpack_single(src: Path) -> list[Path]:
    low = src.name.lower()
    if low.endswith(".dem"):
        return [src]

    if low.endswith(".zst"):
        dest = _cache_dest_for(src)
        if not (dest.exists() and dest.stat().st_size > 1024):
            dctx = zstd.ZstdDecompressor()
            with src.open("rb") as ifh, dest.open("wb") as ofh:
                dctx.copy_stream(ifh, ofh)
        return [dest]

    if low.endswith(".gz"):
        dest = _cache_dest_for(src)
        if not (dest.exists() and dest.stat().st_size > 1024):
            with gzip.open(src, "rb") as ifh, dest.open("wb") as ofh:
                shutil.copyfileobj(ifh, ofh, length=1024 * 1024)
        return [dest]

    if low.endswith(".bz2"):
        dest = _cache_dest_for(src)
        if not (dest.exists() and dest.stat().st_size > 1024):
            with bz2.open(src, "rb") as ifh, dest.open("wb") as ofh:
                shutil.copyfileobj(ifh, ofh, length=1024 * 1024)
        return [dest]

    if low.endswith(".zip"):
        out: list[Path] = []
        with zipfile.ZipFile(src, "r") as zf:
            for info in zf.infolist():
                if info.is_dir() or not info.filename.lower().endswith(".dem"):
                    continue
                dest = _cache_dest_for(src, Path(info.filename).name)
                if not (dest.exists() and dest.stat().st_size > 1024):
                    with zf.open(info, "r") as ifh, dest.open("wb") as ofh:
                        shutil.copyfileobj(ifh, ofh, length=1024 * 1024)
                out.append(dest)
        return out

    return []


# ---------------------------------------------------------------------------
# 2. Callout & Tactical Macro-Lane Resolver
# ---------------------------------------------------------------------------

LANE_OVERRIDES: dict[str, dict[str, str]] = {
    "de_mirage": {
        "BombsiteA": "A", "PalaceInterior": "A", "PalaceAlley": "A", "Scaffolding": "A",
        "Stairs": "A", "TRamp": "A", "Jungle": "A", "CTSpawn": "A",
        "Middle": "Mid", "TopofMid": "Mid", "SnipersNest": "Mid", "Connector": "Mid",
        "Catwalk": "Mid", "Underpass": "Mid", "Ladder": "Mid", "SideAlley": "Mid",
        "BombsiteB": "B", "Apartments": "B", "BackAlley": "B", "House": "B",
        "Shop": "B", "Truck": "B",
    },
    "de_dust2": {
        "BombsiteA": "A", "LongA": "A", "LongDoors": "A", "OutsideLong": "A",
        "Pit": "A", "Side": "A", "ARamp": "A", "ExtendedA": "A", "UnderA": "A",
        "Catwalk": "Mid", "ShortStairs": "Mid", "Middle": "Mid", "TopofMid": "Mid",
        "MidDoors": "Mid", "CTSpawn": "Mid", "LowerTunnel": "Mid",
        "BombsiteB": "B", "BDoors": "B", "Hole": "B", "UpperTunnel": "B",
        "TunnelStairs": "B", "OutsideTunnel": "B",
    },
    "de_anubis": {
        "BombsiteA": "A", "Main": "A", "Fountain": "A", "Walkway": "A",
        "Heaven": "A", "TSideUpper": "A", "Street": "A", "TStairs": "A",
        "Middle": "Mid", "Bridge": "Mid", "MidDoors": "Mid", "Water": "Mid",
        "Canal": "Mid", "Connector": "Mid", "PalaceInterior": "Mid", "CTSideUpper": "Mid",
        "SnipersNest": "Mid",
        "BombsiteB": "B", "BackofB": "B", "Ruins": "B", "Alley": "B", "Bricks": "B",
        "OutsideLong": "B", "Tunnel": "B", "LowerTunnel": "B", "TunnelStairs": "B",
    },
    "de_cache": {
        "BombsiteA": "A", "AMain": "A", "AHalls": "A", "ABoost": "A", "ForkLift": "A",
        "Quad": "A", "Squeaky": "A", "NBK": "A", "Rafters": "A", "Highway": "A",
        "LongA": "A", "OutsideA": "A", "AStairs": "A", "Truck": "A", "Fence": "A",
        "Middle": "Mid", "Mid": "Mid", "Garage": "Mid", "Boost": "Mid", "Sandbags": "Mid",
        "Vents": "Mid", "Connector": "Mid", "MidRoof": "Mid", "Useless": "Mid", "Cubby": "Mid",
        "BombsiteB": "B", "BMain": "B", "BHalls": "B", "Checkers": "B", "Heaven": "B",
        "SunRoom": "B", "TreeRoom": "B", "Headshot": "B", "Toxic": "B", "OutsideB": "B",
    },
    "de_ancient": {
        "BombsiteA": "A", "MainHall": "A", "SideEntrance": "A", "Alley": "A",
        "Outside": "A", "CTSpawn": "A",
        "Middle": "Mid", "TopofMid": "Mid", "House": "Mid", "TSideUpper": "Mid",
        "BombsiteB": "B", "Ramp": "B", "Ruins": "B", "SideHall": "B",
        "Tunnel": "B", "Water": "B", "TSideLower": "B",
    },
    "de_nuke": {
        "BombsiteA": "A", "Hut": "A", "HutRoof": "A", "Heaven": "A", "Rafters": "A",
        "Squeaky": "A", "Lobby": "A", "Roof": "A", "Vents": "A",
        "Outside": "Outside", "Garage": "Outside", "Secret": "Outside", "Mini": "Outside",
        "Silo": "Outside", "Admin": "Outside", "Crane": "Outside",
        "Ramp": "Ramp/B", "Trophy": "Ramp/B", "Control": "Ramp/B", "BombsiteB": "Ramp/B",
        "Hell": "Ramp/B", "Decon": "Ramp/B", "Tunnels": "Ramp/B", "Vending": "Ramp/B",
        "Observation": "Ramp/B", "LockerRoom": "Ramp/B",
    },
    "de_inferno": {
        "BombsiteA": "A", "Apartments": "A", "Balcony": "A", "Pit": "A", "Quad": "A",
        "Arch": "A", "Library": "A", "BackAlley": "A",
        "Middle": "Mid", "SecondMid": "Mid", "TopofMid": "Mid", "LowerMid": "Mid",
        "Underpass": "Mid", "Bridge": "Mid", "Kitchen": "Mid", "Upstairs": "Mid", "Deck": "Mid",
        "BombsiteB": "B", "Banana": "B", "Ruins": "B", "CTSpawn": "B",
    },
}


def load_callout_config() -> dict[str, Any]:
    cfg_path = cfg.PROJECT_ROOT / "callout_aliases.json"
    if not cfg_path.is_file():
        return {}
    try:
        return json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


class MapCalloutResolver:
    def __init__(self, map_name: str) -> None:
        self.map_name = map_name
        awpy.data.AWPY_DATA_DIR = cfg.AWPY_CACHE_DIR
        self._callouts: awpy.Callouts | None = None
        self._volumes: list[dict[str, Any]] = []
        cc = load_callout_config()
        self._aliases: dict[str, str] = (cc.get("aliases") or {}).get(map_name, {})
        self._reverse_aliases: dict[str, str] = {v: k for k, v in self._aliases.items()}
        self._custom_lanes: dict[str, str] = (cc.get("lane_overrides") or {}).get(map_name, {})
        self._atlas_lanes: dict[str, str] = get_atlas_lanes(map_name)
        self._poly_atlas = PolygonAtlas(map_name)
        raw_boxes: dict[str, list[list[float]]] = (cc.get("custom_boxes") or {}).get(map_name, {})
        boxes: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = {}
        for name, b in raw_boxes.items():
            if isinstance(b, list) and len(b) == 2:
                boxes[name] = (
                    (float(b[0][0]), float(b[0][1]), float(b[0][2])),
                    (float(b[1][0]), float(b[1][1]), float(b[1][2])),
                )
        self._user_boxes = boxes
        try:
            self._callouts = awpy.Callouts(map_name, boxes=boxes or None)
            all_vols = json.loads(awpy.data.callouts_path().read_text(encoding="utf-8"))
            self._volumes = all_vols.get(map_name, [])
        except Exception:
            self._callouts = None

    def _apply_alias(self, raw_name: str) -> str:
        return self._aliases.get(raw_name, raw_name)

    def place(self, x: float | None, y: float | None, z: float | None) -> str:
        if x is None or y is None or z is None or any(math.isnan(v) for v in (x, y, z)):
            return "Unknown"
        fx, fy, fz = float(x), float(y), float(z)
        # 1. Explicit user custom_boxes from callout_aliases.json take highest priority
        for cname, (low, high) in self._user_boxes.items():
            if low[0] <= fx <= high[0] and low[1] <= fy <= high[1] and low[2] <= fz <= high[2]:
                return self._apply_alias(cname)
        # 2. Polygon-based competitive atlas (with Z-level separation & wall-edge nearest match)
        poly_hit = self._poly_atlas.place(fx, fy, fz)
        if poly_hit:
            return self._apply_alias(poly_hit)
        # 3. Valve callouts.json fallback for unmapped custom maps
        if self._callouts is not None:
            for dz in (0.0, -24.0, 16.0, 48.0):
                res = self._callouts.place_name((fx, fy, float(fz + dz)))
                if res:
                    return self._apply_alias(res)
        # Nearest convex hull fallback via max half-space violation
        if self._volumes:
            best_name = "Unknown"
            best_dist = float("inf")
            fx, fy, fz = float(x), float(y), float(z + 32.0)
            for vol in self._volumes:
                # Plane convention in awpy callouts.json: nx*x + ny*y + nz*z <= d  (i.e. nx*x + ny*y + nz*z - d <= 0)
                max_violation = -float("inf")
                for nx, ny, nz, d in vol["planes"]:
                    val = nx * fx + ny * fy + nz * fz - d
                    if val > max_violation:
                        max_violation = val
                if max_violation < best_dist:
                    best_dist = max_violation
                    best_name = vol["name"]
            if best_dist < 900.0:
                return self._apply_alias(best_name)
        return "Unknown"

    def lane(self, callout: str) -> str:
        if callout in self._custom_lanes:
            return self._custom_lanes[callout]
        if callout in self._atlas_lanes:
            return self._atlas_lanes[callout]
        raw = self._reverse_aliases.get(callout, callout)
        if raw in self._atlas_lanes:
            return self._atlas_lanes[raw]
        if raw in ("TSpawn", "TRamp") and self.map_name != "de_mirage":
            return "Spawn"
        if raw == "TSpawn":
            return "Spawn"
        table = LANE_OVERRIDES.get(self.map_name, {})
        if callout in table:
            return table[callout]
        if raw in table:
            return table[raw]
        low = raw.lower()
        if "bombsitea" in low or "longa" in low or "palace" in low or "amain" in low:
            return "A"
        if "bombsiteb" in low or "banana" in low or "apartments" in low or "bmain" in low:
            return "B"
        if "mid" in low or "catwalk" in low or "connector" in low or "sniper" in low:
            return "Mid"
        return "Other"


# ---------------------------------------------------------------------------
# 3. Single-Demo Extraction & Target Team Auto-Detection
# ---------------------------------------------------------------------------

def load_demo_bundle(path: Path) -> dict[str, Any]:
    awpy.data.AWPY_DATA_DIR = cfg.AWPY_CACHE_DIR
    d = awpy.Demo(str(path))
    map_name = d.header.get("map_name", "unknown")
    players_df = d.players.filter(pl.col("steamid") > 0)
    players = players_df.to_dicts()
    return {
        "path": path,
        "label": _clean_stem(path),
        "demo": d,
        "map_name": map_name,
        "players": players,
    }


def detect_target_rosters(
    bundles: list[dict[str, Any]],
    *,
    team_hint: str | None = None,
    players_hint: list[str] | None = None,
) -> list[tuple[str, set[int]]]:
    """Return [(team_label, set_of_target_steamids)] to scout.

    - If hints are given, returns 1 target team matching the hint.
    - If >=2 demos are provided with no hint, automatically identifies the recurring team across demos!
    - If 1 demo is provided with no hint, returns BOTH teams in that demo so neither is missed.
    """
    hint_names = {n.strip().lower() for n in (players_hint or []) if n.strip()}
    team_hint_low = team_hint.strip().lower() if team_hint else None

    # Build factions per demo using Round 1 freeze_end snapshot sides
    demo_factions: list[list[dict[str, Any]]] = []
    for b in bundles:
        d: awpy.Demo = b["demo"]
        rounds = d.rounds.filter(~pl.col("is_knife_round"))
        if rounds.is_empty():
            continue
        r1_tick = int(rounds["freeze_end_tick"][0]) + int(2 * d.tick_rate)
        snap = d.snapshots(ticks=[r1_tick]).filter(pl.col("steamid") > 0)
        p_meta = {int(p["steamid"]): p for p in b["players"]}

        by_side: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in snap.to_dicts():
            sid = int(row["steamid"])
            if row["side"] in ("counter-terrorist", "terrorist"):
                clan = (p_meta.get(sid, {}).get("team_clan_name") or "").strip()
                by_side[row["side"]].append({"steamid": sid, "name": row["name"], "clan": clan})

        factions = []
        for side_key, members in by_side.items():
            clans = [m["clan"] for m in members if m["clan"] and m["clan"].upper() not in ("TEAM1", "TEAM2", "CT", "T")]
            clan_name = Counter(clans).most_common(1)[0][0] if clans else (
                f"Team_{members[0]['name']}" if members else side_key
            )
            factions.append(
                {
                    "clan": clan_name,
                    "steamids": {m["steamid"] for m in members},
                    "names": {m["name"].strip().lower(): m["name"] for m in members if m["name"]},
                }
            )
        demo_factions.append(factions)

    if not demo_factions:
        raise ValueError("No valid competitive rounds found in the provided demo(s).")

    # Case 1: Match explicit team_hint or players_hint
    if team_hint_low or hint_names:
        matched_sids: set[int] = set()
        matched_labels: list[str] = []
        for factions in demo_factions:
            best_f = None
            best_score = 0
            for f in factions:
                score = 0
                if team_hint_low:
                    if team_hint_low in f["clan"].lower():
                        score += 10
                    if any(team_hint_low == nm or team_hint_low in nm for nm in f["names"]):
                        score += 8
                if hint_names:
                    overlap = sum(1 for hn in hint_names if any(hn == nm or hn in nm for nm in f["names"]))
                    score += overlap * 4
                if score > best_score:
                    best_score = score
                    best_f = f
            if best_f and best_score > 0:
                matched_sids |= best_f["steamids"]
                matched_labels.append(best_f["clan"])
        if matched_sids:
            # Propagate by SteamID overlap (>=2 shared SteamIDs) so Steam name changes or 1-man subs never drop a demo
            changed = True
            while changed:
                changed = False
                for factions in demo_factions:
                    for f in factions:
                        if not f["steamids"].issubset(matched_sids) and len(f["steamids"] & matched_sids) >= 2:
                            matched_sids |= f["steamids"]
                            matched_labels.append(f["clan"])
                            changed = True
            label = team_hint if (team_hint and not team_hint.startswith("7656")) else Counter(matched_labels).most_common(1)[0][0]
            return [(label, matched_sids)]

    # Case 2: Multi-demo automatic recurring-roster consensus
    if len(demo_factions) >= 2:
        sid_counts: Counter[int] = Counter()
        for factions in demo_factions:
            for f in factions:
                for sid in f["steamids"]:
                    sid_counts[sid] += 1
        # Pick the faction in demo 0 whose players have the highest cross-demo recurrence,
        # unless the user named files after the OPPONENT ( wait: note that if someone puts 3 scrims
        # of THEIR team vs Pulse, BOTH their team and Pulse recur across all 3 Pulse demos!
        # Let's check filename clue too!)
        best_seed = None
        best_total = -1
        stem_tokens = " ".join(b["label"].lower() for b in bundles)
        for factions in demo_factions:
            for f in factions:
                rec_score = sum(sid_counts[s] for s in f["steamids"] if sid_counts[s] >= 2)
                # Slight tie-breaker if clan or player name appears in demo filename
                name_bonus = 2 if (f["clan"].lower() in stem_tokens) else 0
                if rec_score + name_bonus > best_total:
                    best_total = rec_score + name_bonus
                    best_seed = f
        if best_seed and best_total > 5:
            # Expand across all demos where >=2 seed players appear
            all_target_sids = set(best_seed["steamids"])
            labels = [best_seed["clan"]]
            for factions in demo_factions:
                for f in factions:
                    if len(f["steamids"] & all_target_sids) >= 2:
                        all_target_sids |= f["steamids"]
                        labels.append(f["clan"])
            # Check if there is ALSO a second team recurring across ALL demos (e.g. 3 H2H matches between Team A and Team B!)
            other_recurring: set[int] = set()
            other_labels: list[str] = []
            for factions in demo_factions:
                for f in factions:
                    if not (f["steamids"] & all_target_sids):
                        if sum(1 for s in f["steamids"] if sid_counts[s] >= max(2, len(demo_factions) - 1)) >= 3:
                            other_recurring |= f["steamids"]
                            other_labels.append(f["clan"])
            primary_label = Counter(labels).most_common(1)[0][0]
            if other_recurring and len(set(b["label"] for b in bundles)) >= 2:
                sec_label = Counter(other_labels).most_common(1)[0][0]
                return [(primary_label, all_target_sids), (sec_label, other_recurring)]
            return [(primary_label, all_target_sids)]

    # Case 3: Single demo with no hint -> analyze both teams!
    return [(f["clan"], f["steamids"]) for f in demo_factions[0]]


# ---------------------------------------------------------------------------
# 4. Core Tactical Tendency & Position Analyzer
# ---------------------------------------------------------------------------

def analyze_team_on_map(
    team_label: str,
    target_sids: set[int],
    map_name: str,
    bundles: list[dict[str, Any]],
    out_dir: Path,
) -> dict[str, Any]:
    resolver = MapCalloutResolver(map_name)

    demos_used = 0
    matches_won = 0
    matches_lost = 0
    ct_rounds_won = 0
    ct_rounds_total = 0
    t_rounds_won = 0
    t_rounds_total = 0
    ct_pistols_won = 0
    ct_pistols_total = 0
    t_pistols_won = 0
    t_pistols_total = 0
    r2_force_after_pistol_loss = 0
    r2_after_pistol_loss_total = 0

    player_stats_acc: dict[int, dict[str, Any]] = {}
    sid_to_name: dict[int, str] = {}

    ct_formations: Counter[str] = Counter()
    ct_eco_formations: Counter[str] = Counter()
    ct_player_zones: dict[str, Counter[str]] = defaultdict(Counter)
    ct_player_lanes: dict[str, Counter[str]] = defaultdict(Counter)
    ct_awp_holders: Counter[str] = Counter()
    ct_gun_rounds_count = 0
    ct_aggro_events: list[dict[str, Any]] = []

    t_player_zones: dict[str, Counter[str]] = defaultdict(Counter)
    t_gun_rounds_count = 0
    t_lanes_occupied: list[int] = []
    t_grouped_early_count = 0
    t_sync_burst_count = 0
    t_util_total_gun = 0
    t_style_counts: Counter[str] = Counter()
    t_plants_by_buy: dict[str, Counter[str]] = defaultdict(Counter)
    t_postplant_wins: Counter[str] = Counter()
    t_postplant_total: Counter[str] = Counter()
    t_first_contact_times: list[float] = []
    t_plant_times: list[float] = []
    t_early_smokes: Counter[str] = Counter()
    t_early_molotovs: Counter[str] = Counter()

    pistol_log: list[dict[str, Any]] = []

    # Coordinates for 2D radar visuals
    radar_ct_points: list[tuple[str, float, float]] = []
    radar_t_points: list[tuple[str, float, float]] = []
    radar_plants: list[tuple[str, float, float]] = []
    radar_openings: list[tuple[bool, str, float, float]] = []  # (we_got_kill, label, x, y)

    for b in bundles:
        if b["map_name"] != map_name:
            continue
        d: awpy.Demo = b["demo"]
        rounds_df = d.rounds.filter(~pl.col("is_knife_round"))
        if rounds_df.is_empty():
            continue

        # Verify target team is actually in this demo
        demo_sids = {int(p["steamid"]) for p in b["players"]}
        active_sids = demo_sids & target_sids
        if len(active_sids) < 2:
            continue

        demos_used += 1
        tick_rate = float(d.tick_rate or 64.0)

        for p in b["players"]:
            sid = int(p["steamid"])
            if sid in active_sids and p.get("name") and sid not in sid_to_name:
                sid_to_name[sid] = p["name"]

        # Aggregate built-in awpy player stats
        for srow in d.stats.to_dicts():
            sid = int(srow["steamid"])
            if sid not in active_sids:
                continue
            pname = sid_to_name.setdefault(sid, srow["name"] or str(sid))
            acc = player_stats_acc.setdefault(
                sid,
                {
                    "name": pname,
                    "demos": 0,
                    "rounds": 0,
                    "kills": 0,
                    "deaths": 0,
                    "assists": 0,
                    "opening_kills": 0,
                    "opening_deaths": 0,
                    "traded_deaths": 0,
                    "adr_weighted": 0.0,
                    "kast_weighted": 0.0,
                    "util_dmg": 0.0,
                    "flash_assists": 0,
                    "enemies_flashed": 0,
                },
            )
            rp = int(srow["rounds_played"] or 0)
            acc["demos"] += 1
            acc["rounds"] += rp
            acc["kills"] += int(srow["kills"] or 0)
            acc["deaths"] += int(srow["deaths"] or 0)
            acc["assists"] += int(srow["assists"] or 0)
            acc["opening_kills"] += int(srow["opening_kills"] or 0)
            acc["opening_deaths"] += int(srow["opening_deaths"] or 0)
            acc["traded_deaths"] += int(srow["traded_deaths"] or 0)
            acc["adr_weighted"] += float(srow["adr"] or 0.0) * rp
            acc["kast_weighted"] += float(srow["kast"] or 0.0) * rp
            acc["util_dmg"] += float(srow["utility_damage"] or 0.0)
            acc["flash_assists"] += int(srow["flash_assists"] or 0)
            acc["enemies_flashed"] += int(srow["enemies_flashed"] or 0)

        # Build round metadata & sample batch snapshot ticks across all rounds in ONE Rust call!
        rounds_list = rounds_df.to_dicts()
        econ_map: dict[tuple[int, str], dict[str, Any]] = {}
        for erow in d.round_economy.to_dicts():
            econ_map[(int(erow["round_num"]), erow["side"])] = erow

        sample_ticks: list[int] = []
        round_tick_keys: dict[int, dict[str, int]] = {}
        max_demo_tick = int(d.header.get("playback_ticks") or 99999999)

        for r in rounds_list:
            if r.get("freeze_end_tick") is None or r.get("end_tick") is None:
                continue
            rnum = int(r["round_num"])
            ft = int(r["freeze_end_tick"])
            et = int(r["end_tick"])
            t_early = min(ft + int(4 * tick_rate), et)
            t_10 = min(ft + int(10 * tick_rate), et)
            t_15 = min(ft + int(15 * tick_rate), et)
            t_early = min(t_early, max_demo_tick)
            t_10 = min(t_10, max_demo_tick)
            t_15 = min(t_15, max_demo_tick)
            round_tick_keys[rnum] = {"early": t_early, "t10": t_10, "t15": t_15}
            sample_ticks.extend([t_early, t_10, t_15])

        unique_sample_ticks = sorted(set(t for t in sample_ticks if t > 0))
        snaps_df = d.snapshots(ticks=unique_sample_ticks) if unique_sample_ticks else pl.DataFrame()
        snaps_by_tick: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for srow in snaps_df.to_dicts():
            snaps_by_tick[int(srow["tick"])].append(srow)

        kills_list = d.kills.sort("tick").to_dicts()
        bombs_list = d.bomb.sort("tick").to_dicts()
        smokes_list = d.smokes.sort("start_tick").to_dicts()
        # d.grenades has one row per trajectory tick; group by projectile entity to get 1 throw row per grenade & 1 landing row per molotov
        all_throws_df = (
            d.grenades.filter(pl.col("type").is_in(["smoke", "molotov", "flashbang", "he"]))
            .sort("tick")
            .group_by(["entity_id", "entity_serial", "thrower_steamid", "type"], maintain_order=True)
            .first()
        )
        all_throws_list = all_throws_df.to_dicts()
        molo_df = (
            d.grenades.filter(pl.col("type") == "molotov")
            .sort("tick")
            .group_by(["entity_id", "entity_serial", "thrower_steamid"], maintain_order=True)
            .last()
        )
        molos_list = molo_df.to_dicts()

        our_match_rounds_won = 0
        opp_match_rounds_won = 0
        prev_pistol_lost = False

        for r in rounds_list:
            if r.get("freeze_end_tick") is None or r.get("end_tick") is None:
                continue
            rnum = int(r["round_num"])
            ft = int(r["freeze_end_tick"])
            et = int(r["end_tick"])
            st = int(r["start_tick"]) if r.get("start_tick") is not None else max(0, ft - int(15 * tick_rate))
            tks = round_tick_keys[rnum]

            early_rows = [row for row in snaps_by_tick.get(tks["early"], []) if int(row["steamid"]) in active_sids]
            if not early_rows:
                continue
            our_side = Counter(row["side"] for row in early_rows if row["side"]).most_common(1)[0][0]
            won_round = (r["winner_side"] == our_side)
            if won_round:
                our_match_rounds_won += 1
            else:
                opp_match_rounds_won += 1

            econ = econ_map.get((rnum, our_side), {})
            buy_type = econ.get("buy_type", "full")  # pistol, eco, force, full

            is_pistol = (buy_type == "pistol") or (rnum in (1, 13))

            # Track round-2 force buy tendency after losing pistol
            if rnum in (2, 14) and prev_pistol_lost:
                r2_after_pistol_loss_total += 1
                if buy_type in ("force", "full"):
                    r2_force_after_pistol_loss += 1
            if is_pistol:
                prev_pistol_lost = not won_round

            # Slice round events
            rkills = [k for k in kills_list if st <= int(k["tick"]) <= et]
            rbombs = [bm for bm in bombs_list if st <= int(bm["tick"]) <= et and bm["event"] == "finish_plant"]
            rsmokes = [sm for sm in smokes_list if ft <= int(sm["start_tick"]) <= min(et, ft + int(25 * tick_rate))]
            rmolos = [
                gr for gr in molos_list
                if ft <= int(gr["tick"]) <= min(et, ft + int(28 * tick_rate))
            ]

            t10_rows = [
                row for row in snaps_by_tick.get(tks["t10"], [])
                if int(row["steamid"]) in active_sids and (row.get("health") or 0) > 0
            ]
            t15_rows = [
                row for row in snaps_by_tick.get(tks["t15"], [])
                if int(row["steamid"]) in active_sids and (row.get("health") or 0) > 0
            ]

            # Opening duel of the round
            if rkills:
                fk = rkills[0]
                fk_elapsed = max(0.0, (int(fk["tick"]) - ft) / tick_rate)
                att_sid = int(fk["attacker_steamid"] or 0)
                vic_sid = int(fk["victim_steamid"] or 0)
                we_killed = att_sid in active_sids
                we_died = vic_sid in active_sids
                if we_killed and fk["attacker_x"] is not None:
                    radar_openings.append((True, fk["attacker_name"] or "", float(fk["attacker_x"]), float(fk["attacker_y"])))
                elif we_died and fk["victim_x"] is not None:
                    radar_openings.append((False, fk["victim_name"] or "", float(fk["victim_x"]), float(fk["victim_y"])))
            else:
                fk = None
                fk_elapsed = None

            # ---------------- CT SIDE ----------------
            if our_side == "counter-terrorist":
                ct_rounds_total += 1
                if won_round:
                    ct_rounds_won += 1
                if is_pistol:
                    ct_pistols_total += 1
                    if won_round:
                        ct_pistols_won += 1

                # AWP holder check at freeze_end + 4s
                for er in early_rows:
                    if (er.get("primary_weapon") or "").lower() == "awp":
                        ct_awp_holders[sid_to_name.get(int(er["steamid"]), er["name"] or "Player")] += 1

                # Formation & Individual Hold Zones at +15s
                lane_counts: Counter[str] = Counter()
                pos_summary_parts: list[str] = []
                for row in t15_rows:
                    pname = sid_to_name.get(int(row["steamid"]), row["name"] or "Player")
                    call = resolver.place(row["x"], row["y"], row["z"])
                    ln = resolver.lane(call)
                    lane_counts[ln] += 1
                    pos_summary_parts.append(f"{pname}@{call}")
                    if buy_type in ("full", "force") and not is_pistol:
                        ct_player_zones[pname][call] += 1
                        ct_player_lanes[pname][ln] += 1
                        if row["x"] is not None and row["y"] is not None:
                            radar_ct_points.append((pname, float(row["x"]), float(row["y"])))

                if len(t15_rows) >= 4:
                    if map_name == "de_nuke":
                        fmt = f"{lane_counts['A']}A - {lane_counts['Outside']}Out - {lane_counts['Ramp/B']}Ramp"
                    else:
                        fmt = f"{lane_counts['A']}A - {lane_counts['Mid']}Mid - {lane_counts['B']}B"
                    if buy_type in ("full", "force") and not is_pistol:
                        ct_formations[fmt] += 1
                    elif buy_type == "eco":
                        ct_eco_formations[fmt] += 1

                if buy_type in ("full", "force") and not is_pistol:
                    ct_gun_rounds_count += 1

                # Early CT aggression / peeks (opening engagement <= 22s involving our CT player)
                if fk is not None and fk_elapsed is not None and fk_elapsed <= 22.0:
                    att_sid = int(fk["attacker_steamid"] or 0)
                    vic_sid = int(fk["victim_steamid"] or 0)
                    if att_sid in active_sids:
                        spot = resolver.place(fk["attacker_x"], fk["attacker_y"], fk["attacker_z"])
                        vic_spot = resolver.place(fk["victim_x"], fk["victim_y"], fk["victim_z"])
                        ct_aggro_events.append(
                            {
                                "demo": b["label"],
                                "round": rnum,
                                "player": fk["attacker_name"],
                                "outcome": "KILL",
                                "weapon": fk["weapon"],
                                "from_callout": spot,
                                "target_callout": vic_spot,
                                "clock": format_round_clock(fk_elapsed),
                            }
                        )
                    elif vic_sid in active_sids:
                        spot = resolver.place(fk["victim_x"], fk["victim_y"], fk["victim_z"])
                        ct_aggro_events.append(
                            {
                                "demo": b["label"],
                                "round": rnum,
                                "player": fk["victim_name"],
                                "outcome": "DIED",
                                "weapon": fk["weapon"],
                                "from_callout": spot,
                                "target_callout": spot,
                                "clock": format_round_clock(fk_elapsed),
                            }
                        )

                if is_pistol:
                    p10_zones = [f"{row['name']}@{resolver.place(row['x'], row['y'], row['z'])}" for row in t10_rows]
                    pistol_log.append(
                        {
                            "demo": b["label"],
                            "round": rnum,
                            "side": "CT",
                            "result": "WON" if won_round else "LOST",
                            "setup_10s": ", ".join(p10_zones),
                            "plant_site": rbombs[0]["bombsite"] if rbombs else "-",
                        }
                    )

            # ---------------- T SIDE ----------------
            elif our_side == "terrorist":
                t_rounds_total += 1
                if won_round:
                    t_rounds_won += 1
                if is_pistol:
                    t_pistols_total += 1
                    if won_round:
                        t_pistols_won += 1

                if fk_elapsed is not None:
                    t_first_contact_times.append(fk_elapsed)

                # Bombsite hits & plant timings
                plant_site = "-"
                if rbombs:
                    bm = rbombs[0]
                    plant_site = bm["bombsite"] or "?"
                    plant_elapsed = max(0.0, (int(bm["tick"]) - ft) / tick_rate)
                    t_plant_times.append(plant_elapsed)
                    bcat = "pistol" if is_pistol else ("full" if buy_type == "full" else "force_eco")
                    t_plants_by_buy[bcat][plant_site] += 1
                    t_postplant_total[plant_site] += 1
                    if won_round:
                        t_postplant_wins[plant_site] += 1
                    if bm["x"] is not None and bm["y"] is not None:
                        radar_plants.append((plant_site, float(bm["x"]), float(bm["y"])))

                # T Default Spread & Set-Piece / Execute Detection on gun rounds
                if buy_type in ("full", "force") and not is_pistol:
                    t_gun_rounds_count += 1
                    t_lane_set: set[str] = set()
                    t_lane_counts: Counter[str] = Counter()
                    for row in t15_rows:
                        pname = sid_to_name.get(int(row["steamid"]), row["name"] or "Player")
                        call = resolver.place(row["x"], row["y"], row["z"])
                        t_player_zones[pname][call] += 1
                        ln = resolver.lane(call)
                        if ln not in ("Spawn", "Other"):
                            t_lane_set.add(ln)
                            t_lane_counts[ln] += 1
                        if row["x"] is not None and row["y"] is not None:
                            radar_t_points.append((pname, float(row["x"]), float(row["y"])))

                    n_lanes = len(t_lane_set)
                    if t15_rows:
                        t_lanes_occupied.append(max(n_lanes, 1))
                    max_in_one_lane = max(t_lane_counts.values()) if t_lane_counts else 0
                    grouped_early = (max_in_one_lane >= 4) or (n_lanes <= 1 and len(t15_rows) >= 4)
                    if grouped_early:
                        t_grouped_early_count += 1

                    # All T utility throws in this round (pre-plant if planted, else full round)
                    plant_tick_cap = int(rbombs[0]["tick"]) + int(3 * tick_rate) if rbombs else et
                    t_round_throws = sorted(
                        int(gr["tick"])
                        for gr in all_throws_list
                        if int(gr["thrower_steamid"] or 0) in active_sids
                        and ft <= int(gr["tick"]) <= min(et, plant_tick_cap)
                    )
                    t_util_total_gun += len(t_round_throws)

                    # Sliding 10-second window for synchronized set-piece utility burst (>=3 nades within 10s)
                    win_ticks = int(10 * tick_rate)
                    has_sync_burst = False
                    j = 0
                    for i, tk in enumerate(t_round_throws):
                        while tk - t_round_throws[j] > win_ticks:
                            j += 1
                        if (i - j + 1) >= 3:
                            has_sync_burst = True
                            break
                    if has_sync_burst:
                        t_sync_burst_count += 1

                    fast_hit = bool(rbombs) and ((int(rbombs[0]["tick"]) - ft) / tick_rate < 38.0) and len(t_round_throws) >= 2
                    if grouped_early or fast_hit:
                        t_style_counts["Early Group / Fast Set-Piece"] += 1
                    elif has_sync_burst:
                        t_style_counts["Default -> Execute (Set-Piece)"] += 1
                    else:
                        t_style_counts["Loose Default / Contact"] += 1

                    for sm in rsmokes:
                        if int(sm["thrower_steamid"] or 0) in active_sids:
                            t_early_smokes[resolver.place(sm["x"], sm["y"], sm["z"])] += 1
                    for ml in rmolos:
                        if int(ml["thrower_steamid"] or 0) in active_sids and ml["x"] is not None:
                            t_early_molotovs[resolver.place(ml["x"], ml["y"], ml["z"])] += 1

                if is_pistol:
                    p10_zones = [f"{row['name']}@{resolver.place(row['x'], row['y'], row['z'])}" for row in t10_rows]
                    pistol_log.append(
                        {
                            "demo": b["label"],
                            "round": rnum,
                            "side": "T",
                            "result": "WON" if won_round else "LOST",
                            "setup_10s": ", ".join(p10_zones),
                            "plant_site": plant_site,
                        }
                    )

        if our_match_rounds_won > opp_match_rounds_won:
            matches_won += 1
        elif opp_match_rounds_won > our_match_rounds_won:
            matches_lost += 1

    # Compile player profiles
    players_report = []
    for sid, acc in sorted(player_stats_acc.items(), key=lambda kv: -kv[1]["adr_weighted"] / max(kv[1]["rounds"], 1)):
        rp = max(acc["rounds"], 1)
        pname = acc["name"]
        top_ct = ct_player_zones[pname].most_common(2)
        top_ct_str = ", ".join(f"{z} ({round(c / max(sum(ct_player_zones[pname].values()), 1) * 100)}%)" for z, c in top_ct)
        top_t = t_player_zones[pname].most_common(2)
        top_t_str = ", ".join(f"{z} ({round(c / max(sum(t_player_zones[pname].values()), 1) * 100)}%)" for z, c in top_t)
        awp_rounds = ct_awp_holders.get(pname, 0)
        awp_pct = round(awp_rounds / max(ct_gun_rounds_count, 1) * 100, 1)
        players_report.append(
            {
                "name": pname,
                "demos": acc["demos"],
                "rounds": acc["rounds"],
                "kd": f"{acc['kills']}-{acc['deaths']} ({round(acc['kills'] / max(acc['deaths'], 1), 2)})",
                "adr": round(acc["adr_weighted"] / rp, 1),
                "kast_pct": round(acc["kast_weighted"] / rp, 1),
                "openings": f"{acc['opening_kills']}-{acc['opening_deaths']}",
                "util_dmg_per_rnd": round(acc["util_dmg"] / rp, 1),
                "ct_awp_rate_pct": awp_pct,
                "primary_ct_hold": top_ct_str or "N/A",
                "primary_t_default": top_t_str or "N/A",
            }
        )

    # Render 3-panel 2D scouting radar PNG
    safe_team = re.sub(r"[^a-zA-Z0-9_-]+", "_", team_label)
    radar_png = out_dir / f"{safe_team}_{map_name}_radar.png"
    rendered_radar = _render_scouting_radar(
        map_name=map_name,
        team_label=team_label,
        ct_points=radar_ct_points,
        t_points=radar_t_points,
        plants=radar_plants,
        openings=radar_openings,
        dest=radar_png,
    )

    total_ct_fmt = max(sum(ct_formations.values()), 1)
    total_ct_eco_fmt = max(sum(ct_eco_formations.values()), 1)

    # T pace buckets
    fast_plants = sum(1 for t in t_plant_times if t < 35.0)
    mid_plants = sum(1 for t in t_plant_times if 35.0 <= t <= 70.0)
    late_plants = sum(1 for t in t_plant_times if t > 70.0)
    n_plants = max(len(t_plant_times), 1)

    avg_fc = float(np.mean(t_first_contact_times)) if t_first_contact_times else 0.0
    avg_pt = float(np.mean(t_plant_times)) if t_plant_times else 0.0
    n_t_gun = max(t_gun_rounds_count, 1)
    default_spread_pct = round((t_gun_rounds_count - t_grouped_early_count) / n_t_gun * 100, 1) if t_gun_rounds_count else 0.0
    sync_burst_pct = round(t_sync_burst_count / n_t_gun * 100, 1) if t_gun_rounds_count else 0.0
    avg_lanes = round(float(np.mean(t_lanes_occupied)), 2) if t_lanes_occupied else 0.0
    avg_t_util = round(t_util_total_gun / n_t_gun, 1) if t_gun_rounds_count else 0.0

    early_set_n = t_style_counts.get("Early Group / Fast Set-Piece", 0)
    def_exec_n = t_style_counts.get("Default -> Execute (Set-Piece)", 0)
    loose_def_n = t_style_counts.get("Loose Default / Contact", 0)
    if default_spread_pct >= 65.0 and sync_burst_pct < 40.0:
        t_style_verdict = "Default-Heavy (Loose / Contact-Based)"
    elif default_spread_pct >= 60.0 and sync_burst_pct >= 40.0:
        t_style_verdict = "Default-into-Execute (Structured Late Set-Pieces)"
    elif sync_burst_pct >= 55.0 or (early_set_n / n_t_gun) >= 0.45:
        t_style_verdict = "Set-Piece / Execute-Heavy"
    else:
        t_style_verdict = "Balanced / Hybrid"

    return {
        "team": team_label,
        "map": map_name,
        "demos_analyzed": demos_used,
        "match_record": f"{matches_won}-{matches_lost}",
        "rounds_record": f"{ct_rounds_won + t_rounds_won}-{ct_rounds_total + t_rounds_total - ct_rounds_won - t_rounds_won}",
        "ct_round_wr": f"{ct_rounds_won}/{ct_rounds_total} ({round(ct_rounds_won / max(ct_rounds_total, 1) * 100, 1)}%)",
        "t_round_wr": f"{t_rounds_won}/{t_rounds_total} ({round(t_rounds_won / max(t_rounds_total, 1) * 100, 1)}%)",
        "ct_pistol_wr": f"{ct_pistols_won}/{ct_pistols_total}",
        "t_pistol_wr": f"{t_pistols_won}/{t_pistols_total}",
        "r2_force_after_pistol_loss": (
            f"{r2_force_after_pistol_loss}/{r2_after_pistol_loss_total} "
            f"({round(r2_force_after_pistol_loss / max(r2_after_pistol_loss_total, 1) * 100)}%)"
            if r2_after_pistol_loss_total
            else "N/A"
        ),
        "players": players_report,
        "ct_tendencies": {
            "formations_gun_rounds": [
                {"formation": f, "count": c, "pct": round(c / total_ct_fmt * 100, 1)}
                for f, c in ct_formations.most_common(5)
            ],
            "formations_eco_rounds": [
                {"formation": f, "count": c, "pct": round(c / total_ct_eco_fmt * 100, 1)}
                for f, c in ct_eco_formations.most_common(4)
            ],
            "awp_holders": [{"player": p, "rounds": c} for p, c in ct_awp_holders.most_common(3)],
            "early_aggression_peeks": ct_aggro_events[:15],
        },
        "t_tendencies": {
            "bombsite_plants": {
                k: dict(v) for k, v in t_plants_by_buy.items()
            },
            "postplant_win_rates": {
                site: f"{t_postplant_wins[site]}/{tot} ({round(t_postplant_wins[site] / tot * 100, 1)}%)"
                for site, tot in t_postplant_total.items()
            },
            "pace": {
                "avg_first_contact": f"{round(avg_fc, 1)}s elapsed ({format_round_clock(avg_fc)} clock)" if t_first_contact_times else "N/A",
                "avg_bomb_plant": f"{round(avg_pt, 1)}s elapsed ({format_round_clock(avg_pt)} clock)" if t_plant_times else "N/A",
                "fast_exec_lt_35s_pct": round(fast_plants / n_plants * 100, 1) if t_plant_times else 0.0,
                "default_mid_35_70s_pct": round(mid_plants / n_plants * 100, 1) if t_plant_times else 0.0,
                "late_clock_gt_70s_pct": round(late_plants / n_plants * 100, 1) if t_plant_times else 0.0,
            },
            "style_profile": {
                "verdict": t_style_verdict,
                "t_gun_rounds": t_gun_rounds_count,
                "spread_default_at_15s_pct": default_spread_pct,
                "avg_lanes_occupied_15s": avg_lanes,
                "sync_execute_burst_pct": sync_burst_pct,
                "avg_preplant_util_per_gun_rnd": avg_t_util,
                "breakdown": {
                    "Early Group / Fast Set-Piece": f"{early_set_n}/{t_gun_rounds_count} ({round(early_set_n / n_t_gun * 100, 1)}%)" if t_gun_rounds_count else "0/0",
                    "Default -> Execute (Set-Piece)": f"{def_exec_n}/{t_gun_rounds_count} ({round(def_exec_n / n_t_gun * 100, 1)}%)" if t_gun_rounds_count else "0/0",
                    "Loose Default / Contact": f"{loose_def_n}/{t_gun_rounds_count} ({round(loose_def_n / n_t_gun * 100, 1)}%)" if t_gun_rounds_count else "0/0",
                },
            },
            "early_smokes_top": [{"callout": z, "count": c} for z, c in t_early_smokes.most_common(6)],
            "early_molotovs_top": [{"callout": z, "count": c} for z, c in t_early_molotovs.most_common(5)],
        },
        "pistol_playbook": pistol_log,
        "radar_image": str(rendered_radar) if rendered_radar else None,
    }


def _render_scouting_radar(
    *,
    map_name: str,
    team_label: str,
    ct_points: list[tuple[str, float, float]],
    t_points: list[tuple[str, float, float]],
    plants: list[tuple[str, float, float]],
    openings: list[tuple[bool, str, float, float]],
    dest: Path,
) -> Path | None:
    try:
        fig, axes = plt.subplots(1, 3, figsize=(18, 6.4), dpi=180)
        fig.patch.set_facecolor("#0f1419")
        palette = ["#38bdf8", "#f472b6", "#a3e635", "#fbbf24", "#c084fc", "#fb7185", "#2dd4bf"]
        outline = [pe.withStroke(linewidth=2.5, foreground="black")]

        def place_non_overlapping_label(ax_obj, lx: float, ly: float, text: str, color: str, placed: list[tuple[float, float]]) -> None:
            ty = ly - 15.0
            for px, py in placed:
                if abs(lx - px) < 55.0 and abs(ty - py) < 18.0:
                    ty = py + 19.0
            placed.append((lx, ty))
            ax_obj.text(lx, ty, text[:12], color=color, fontsize=8.5, fontweight="bold", ha="center", path_effects=outline, zorder=6)

        # Panel 1: CT Gun-Round Setups (+15s)
        awpy.plot.radar(map_name, ax=axes[0])
        axes[0].set_title(f"{team_label} — CT Setups (+15s Gun Rnds)", color="white", fontsize=12, fontweight="bold", pad=8)
        by_p_ct: dict[str, list[tuple[float, float]]] = defaultdict(list)
        for pname, wx, wy in ct_points:
            px, py = awpy.plot.world_to_pixel(map_name, (wx, wy))
            by_p_ct[pname].append((px, py))
        placed_ct: list[tuple[float, float]] = []
        for idx, (pname, pts) in enumerate(sorted(by_p_ct.items(), key=lambda kv: -len(kv[1]))[:7]):
            col = palette[idx % len(palette)]
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            axes[0].scatter(xs, ys, s=36, color=col, alpha=0.78, edgecolors="black", linewidths=0.6, label=pname, zorder=4)
            place_non_overlapping_label(axes[0], float(np.median(xs)), float(np.median(ys)), pname, col, placed_ct)

        # Panel 2: T Defaults (+15s) & Bomb Plants
        awpy.plot.radar(map_name, ax=axes[1])
        axes[1].set_title(f"{team_label} — T Defaults (+15s) & Plants", color="white", fontsize=12, fontweight="bold", pad=8)
        by_p_t: dict[str, list[tuple[float, float]]] = defaultdict(list)
        for pname, wx, wy in t_points:
            px, py = awpy.plot.world_to_pixel(map_name, (wx, wy))
            by_p_t[pname].append((px, py))
        placed_t: list[tuple[float, float]] = []
        for idx, (pname, pts) in enumerate(sorted(by_p_t.items(), key=lambda kv: -len(kv[1]))[:7]):
            col = palette[idx % len(palette)]
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            axes[1].scatter(xs, ys, s=30, color=col, alpha=0.68, edgecolors="black", linewidths=0.5, zorder=4)
            place_non_overlapping_label(axes[1], float(np.median(xs)), float(np.median(ys)), pname, col, placed_t)
        if plants:
            pxs, pys = zip(*(awpy.plot.world_to_pixel(map_name, (wx, wy)) for _, wx, wy in plants))
            axes[1].scatter(pxs, pys, marker="*", s=150, color="#facc15", edgecolors="black", linewidths=0.9, zorder=7, label="Bomb Plant")

        # Panel 3: Opening Duels
        awpy.plot.radar(map_name, ax=axes[2])
        axes[2].set_title(f"{team_label} — Opening Duels (▲ Kill / ✕ Death)", color="white", fontsize=12, fontweight="bold", pad=8)
        ok_pts = [awpy.plot.world_to_pixel(map_name, (wx, wy)) for won, _, wx, wy in openings if won]
        od_pts = [awpy.plot.world_to_pixel(map_name, (wx, wy)) for won, _, wx, wy in openings if not won]
        if ok_pts:
            axes[2].scatter([p[0] for p in ok_pts], [p[1] for p in ok_pts], marker="^", s=58, color="#4ade80", edgecolors="black", linewidths=0.7, alpha=0.88, zorder=5)
        if od_pts:
            axes[2].scatter([p[0] for p in od_pts], [p[1] for p in od_pts], marker="X", s=58, color="#f87171", edgecolors="black", linewidths=0.7, alpha=0.88, zorder=5)

        plt.tight_layout(pad=0.8)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(dest, facecolor=fig.get_facecolor(), bbox_inches="tight")
        plt.close(fig)
        return dest
    except Exception as exc:
        print(f"[WARN] Could not render radar plot for {map_name}: {exc}")
        return None
