from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import src.config as cfg
from src.config import REPORTS_DIR, team_dir
from src.rich_export import markdown_to_docx
from src.demo_analyzer import (
    analyze_team_on_map,
    detect_target_rosters,
    discover_and_unpack_demos,
    load_demo_bundle,
)


def format_scouting_markdown(reports: list[dict]) -> str:
    lines: list[str] = ["# CS2 Opponent Demo Scouting Report", ""]
    for rep in reports:
        lines.extend(
            [
                f"## {rep['team']} on `{rep['map']}` ({rep['demos_analyzed']} Demo{'s' if rep['demos_analyzed'] != 1 else ''})",
                f"- **Match Record:** {rep['match_record']} | **Total Rounds:** {rep['rounds_record']}",
                f"- **Side Win Rates:** CT `{rep['ct_round_wr']}` | T `{rep['t_round_wr']}`",
                f"- **Pistols:** CT `{rep['ct_pistol_wr']}` | T `{rep['t_pistol_wr']}` | **R2 Force After Pistol Loss:** `{rep['r2_force_after_pistol_loss']}`",
            ]
        )
        if rep.get("radar_image"):
            rpath = Path(rep["radar_image"]).as_posix()
            lines.append(f"- **2D Tactical Radar Board:** [{Path(rep['radar_image']).name}](file:///{rpath})")

        lines.extend(
            [
                "",
                "### Player Roles, Positions & Output",
                "| Player | Rnds | K-D (Ratio) | ADR | KAST% | OK-OD | Util/Rnd | CT AWP% | Primary CT Hold (+15s) | Primary T Default (+15s) |",
                "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- | :--- |",
            ]
        )
        for p in rep["players"]:
            lines.append(
                f"| **{p['name']}** | {p['rounds']} | {p['kd']} | {p['adr']} | {p['kast_pct']}% | "
                f"{p['openings']} | {p['util_dmg_per_rnd']} | {p['ct_awp_rate_pct']}% | "
                f"{p['primary_ct_hold']} | {p['primary_t_default']} |"
            )

        ct = rep["ct_tendencies"]
        lines.extend(["", "### CT-Side Setups & Tendencies"])
        if ct["formations_gun_rounds"]:
            fmts = ", ".join(f"`{x['formation']}` ({x['pct']}%, {x['count']} rnds)" for x in ct["formations_gun_rounds"])
            lines.append(f"- **Gun-Round Formations (+15s):** {fmts}")
        if ct["formations_eco_rounds"]:
            efmts = ", ".join(f"`{x['formation']}` ({x['pct']}%, {x['count']} rnds)" for x in ct["formations_eco_rounds"])
            lines.append(f"- **Eco-Round Stacks/Formations:** {efmts}")
        if ct["awp_holders"]:
            awps = ", ".join(f"**{x['player']}** ({x['rounds']} CT rnds)" for x in ct["awp_holders"])
            lines.append(f"- **CT AWP Usage:** {awps}")
        if ct["early_aggression_peeks"]:
            lines.append("- **Early CT Opening Peeks / Aggression (<= 22s into round):**")
            for ev in ct["early_aggression_peeks"][:10]:
                lines.append(
                    f"  - `{ev['clock']}` R{ev['round']} ({ev['demo']}): **{ev['player']}** [{ev['outcome']} w/ `{ev['weapon']}`] at **{ev['from_callout']}**"
                )

        tt = rep["t_tendencies"]
        pace = tt["pace"]
        sp = tt.get("style_profile", {})
        lines.extend(
            [
                "",
                "### T-Side Pace, Executes & Utility",
                f"- **T-Side Style Verdict:** **{sp.get('verdict', 'N/A')}** (Spread Default at +15s: `{sp.get('spread_default_at_15s_pct', 0)}%`, Avg Lanes: `{sp.get('avg_lanes_occupied_15s', 0)}/3`, Sync >=3-Nade Execute Burst: `{sp.get('sync_execute_burst_pct', 0)}%`, Avg Pre-Plant Util: `{sp.get('avg_preplant_util_per_gun_rnd', 0)}/rnd`)",
                f"- **Round Style Split ({sp.get('t_gun_rounds', 0)} Gun Rnds):** Early Group/Fast `{sp.get('breakdown', {}).get('Early Group / Fast Set-Piece', '0/0')}` | Default -> Set-Piece `{sp.get('breakdown', {}).get('Default -> Execute (Set-Piece)', '0/0')}` | Loose Default/Contact `{sp.get('breakdown', {}).get('Loose Default / Contact', '0/0')}`",
                f"- **Tempo:** Avg First Contact `{pace['avg_first_contact']}` | Avg Bomb Plant `{pace['avg_bomb_plant']}`",
                f"- **Execute Timing Split:** Fast (<35s / >1:20) `{pace['fast_exec_lt_35s_pct']}%` | Mid-Round (1:20–0:45) `{pace['default_mid_35_70s_pct']}%` | Late (<0:45) `{pace['late_clock_gt_70s_pct']}%`",
            ]
        )
        for buy_cat, counts in tt["bombsite_plants"].items():
            tot = sum(counts.values())
            breakdown = ", ".join(f"**{site}**: {cnt}/{tot} ({round(cnt / max(tot, 1) * 100)}%)" for site, cnt in sorted(counts.items()))
            lines.append(f"- **Plants on `{buy_cat}` rounds:** {breakdown}")
        if tt["postplant_win_rates"]:
            pp = ", ".join(f"**{site}**: `{wr}`" for site, wr in sorted(tt["postplant_win_rates"].items()))
            lines.append(f"- **Post-Plant Conversion Rate:** {pp}")
        if tt["early_smokes_top"]:
            sm = ", ".join(f"{x['callout']} ({x['count']}x)" for x in tt["early_smokes_top"])
            lines.append(f"- **Standard Early T Smokes (first 25s):** {sm}")
        if tt["early_molotovs_top"]:
            ml = ", ".join(f"{x['callout']} ({x['count']}x)" for x in tt["early_molotovs_top"])
            lines.append(f"- **Standard Early T Molotovs (first 25s):** {ml}")

        if rep["pistol_playbook"]:
            lines.extend(
                [
                    "",
                    "### Pistol Round Playbook",
                    "| Demo | Rnd | Side | Result | Plant | Positions at +10s (1:45 Clock) |",
                    "| :--- | :---: | :---: | :---: | :---: | :--- |",
                ]
            )
            for plog in rep["pistol_playbook"]:
                lines.append(
                    f"| `{plog['demo']}` | R{plog['round']} | **{plog['side']}** | {plog['result']} | "
                    f"{plog['plant_site']} | {plog['setup_10s']} |"
                )

        lines.extend(["", "---", ""])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze CS2 demos (.dem, .zst, .gz, .bz2, .zip) for positions & team tendencies.")
    parser.add_argument("inputs", nargs="*", help="Demo files or folders (default: <team folder>\\demos)")
    parser.add_argument("--team-dir", help="Team scouting folder (default: <SCOUTING_ROOT>/<team>)")
    parser.add_argument("--team", help="Target team clan name or a player's nickname on that team")
    parser.add_argument("--players", help="Comma-separated list of target player nicknames")
    parser.add_argument("--faceit-json", help="Path to faceit_scout.py JSON output to auto-match roster")
    parser.add_argument("--map", dest="map_filter", help="Only analyze demos on a specific map (e.g. de_mirage)")
    parser.add_argument("--max-demos", type=int, default=20, help="Maximum demos to unpack/analyze")
    parser.add_argument("--slug", default="demo_analysis", help="Output filename prefix")
    parser.add_argument("--cleanup-demos", action="store_true", help="Delete downloaded and unpacked demo files in <team_folder>\\demos after analysis")
    args = parser.parse_args()

    players_hint: list[str] = []
    team_hint = args.team
    if args.players:
        players_hint.extend([x.strip() for x in args.players.split(",") if x.strip()])
    team_folder: Path | None = None
    if args.team_dir:
        team_folder = Path(args.team_dir)
    if args.faceit_json:
        fpath = Path(args.faceit_json)
        fdata = json.loads(fpath.read_text(encoding="utf-8"))
        players_hint.extend(fdata.get("team", {}).get("registered_members", []))
        players_hint.extend([p["nickname"] for p in fdata.get("players", []) if p.get("nickname")])
        if not team_hint:
            team_hint = fdata.get("team", {}).get("name")
        if team_folder is None:
            team_folder = fpath.parent
    if team_folder is None and team_hint:
        team_folder = team_dir(team_hint)

    if team_folder is not None:
        team_folder.mkdir(parents=True, exist_ok=True)
        # Unpacked .dem files live alongside the team's archives, not in the toolkit cache
        cfg.UNPACKED_DEMOS_DIR = team_folder / "demos" / "unpacked"
        cfg.UNPACKED_DEMOS_DIR.mkdir(parents=True, exist_ok=True)

    inputs = args.inputs or ([str(team_folder / "demos")] if team_folder else [])
    dem_paths = discover_and_unpack_demos(inputs, max_demos=args.max_demos)
    if not dem_paths:
        print("No valid demo files found.", file=sys.stderr)
        sys.exit(1)

    print(f"Loading {len(dem_paths)} demo(s)...")
    bundles = []
    for dp in dem_paths:
        try:
            b = load_demo_bundle(dp)
            if args.map_filter and b["map_name"].lower() != args.map_filter.lower():
                continue
            bundles.append(b)
        except Exception as exc:
            print(f"[WARN] Failed to parse {dp}: {exc}")

    if not bundles:
        print("No demos matched map filter or parsed cleanly.", file=sys.stderr)
        sys.exit(1)

    rosters = detect_target_rosters(bundles, team_hint=team_hint, players_hint=players_hint)
    maps_present = sorted({b["map_name"] for b in bundles})

    safe_slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", args.slug)
    if team_folder is not None:
        out_dir = team_folder
        radar_dir = team_folder / "radars"
        radar_dir.mkdir(parents=True, exist_ok=True)
    else:
        out_dir = REPORTS_DIR / safe_slug
        out_dir.mkdir(parents=True, exist_ok=True)
        radar_dir = out_dir

    all_reports = []
    for t_label, sids in rosters:
        for mname in maps_present:
            rep = analyze_team_on_map(t_label, sids, mname, bundles, radar_dir)
            if rep["demos_analyzed"] > 0:
                all_reports.append(rep)

    json_path = out_dir / f"{safe_slug}.json"
    md_path = out_dir / f"{safe_slug}.md"
    json_path.write_text(json.dumps(all_reports, indent=2), encoding="utf-8")
    md_text = format_scouting_markdown(all_reports)
    md_path.write_text(md_text, encoding="utf-8")
    docx_path = markdown_to_docx(md_path)

    print(md_text)
    print(f"\nSaved JSON -> {json_path}")
    print(f"Saved Markdown -> {md_path}")
    print(f"Saved Rich Doc -> {docx_path}")

    if args.cleanup_demos and team_folder is not None:
        demos_root = team_folder / "demos"
        removed = 0
        if demos_root.is_dir():
            for f in demos_root.rglob("*"):
                if f.is_file() and f.name.lower().endswith((".dem", ".zst", ".gz", ".bz2", ".zip", ".rar", ".7z")):
                    f.unlink(missing_ok=True)
                    removed += 1
            unpacked_dir = demos_root / "unpacked"
            if unpacked_dir.is_dir() and not any(unpacked_dir.iterdir()):
                unpacked_dir.rmdir()
        print(f"Cleaned up {removed} demo/archive file(s) from {demos_root}")


if __name__ == "__main__":
    main()
