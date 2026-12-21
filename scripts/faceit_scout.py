from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import team_dir
from src.faceit_client import FaceitScoutClient


def format_markdown_summary(data: dict) -> str:
    team = data["team"]
    va = data["veto_advice"]
    reg_n = sum(1 for m in data.get("matches", []) if "playoff" not in (m.get("competition_name") or "").lower())
    po_n = len(data.get("matches", [])) - reg_n
    lines = [
        f"# FACEIT / ESEA Map Pool & Veto Scout: {team['name']} (`{team['nickname']}`)",
        f"- **FACEIT Team Page:** {team['faceit_url']}",
        f"- **Season Scope:** {data.get('detected_season') or 'Filtered / Multi-Season'} (Regular Season: `{reg_n}` matches | Playoffs: `{po_n}` matches)",
        f"- **Registered Roster:** {', '.join(team['registered_members']) or 'N/A'}",
        f"- **Team Officials Analyzed:** {data['matches_analyzed']}",
        "",
        "## Opponent Veto & Map Preference Summary",
        f"- **Opponent Likely Permaban / Avoided:** {', '.join(f'`{m}`' for m in va.get('opponent_permabans', [])) or 'None'}",
        f"- **Opponent Comfort / Best Maps:** {'; '.join(va.get('opponent_comfort_picks', [])) or 'N/A'}",
        f"- **Opponent Weakest Played Maps:** {'; '.join(va.get('opponent_weakest_played', [])) or 'N/A'}",
        "",
        "### Opponent Maps Ranked by Vulnerability (Opponent-First)",
        "| Rank | Map | Opponent Record | Notes |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for i, pick in enumerate(va.get("opponent_target_ranking", []), 1):
        rec_str = f"{pick['opponent_wins']}-{pick['opponent_losses']} ({pick['opponent_played']} played)"
        lines.append(f"| {i} | `{pick['map']}` | {rec_str} | {pick['note']} |")

    lines.extend(
        [
            "",
            "## Opponent Full Map Pool Breakdown",
            "| Map | Played | W-L | Map WR% | Round W-L | Round WR% | Vetoed Out | Recent Results |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
        ]
    )
    for m in data["map_pool"]:
        recent = "; ".join(m["recent_results"][:3])
        lines.append(
            f"| `{m['map']}` | {m['played']} | {m['wins']}-{m['losses']} | {m['win_rate']}% | "
            f"{m['rounds_won']}-{m['rounds_lost']} | {m['round_win_rate']}% | "
            f"{m['vetoed_out_count']}/{m['in_pool_count']} | {recent} |"
        )

    lines.extend(
        [
            "",
            "## Active Roster Performance (Across Analyzed Officials)",
            "| Player | Maps | K/D | Avg ADR | HS% |",
            "| :--- | :---: | :---: | :---: | :---: |",
        ]
    )
    for p in data["players"]:
        lines.append(f"| **{p['nickname']}** | {p['maps_played']} | {p['kd_ratio']} | {p['avg_adr']} | {p['avg_hs_pct']}% |")

    if data.get("download_Attempt"):
        dl = data["download_Attempt"]
        lines.extend(
            [
                "",
                "## Demo Fetch Status",
                f"- **FACEIT Downloads API Status:** `{dl['downloads_api_status']}`",
                f"- **Downloaded Demos ({len(dl['downloaded_files'])}):** `{dl['output_dir']}`",
            ]
        )
        if dl["manual_or_browser_targets"]:
            lines.extend(
                [
                    "",
                    "### Target Match Rooms for Demo Download",
                    "| Date | Map | Opponent | Competition | Match Room |",
                    "| :--- | :--- | :--- | :--- | :--- |",
                ]
            )
            for t in dl["manual_or_browser_targets"]:
                lines.append(
                    f"| {t['date']} | `{t['map']}` | {t['opponent']} | {t['competition']} | {t['faceit_room_url']} |"
                )

    return "\n".join(lines)


async def async_main(args: argparse.Namespace) -> None:
    client = FaceitScoutClient()
    if args.search_only:
        results = await client.search_teams(args.target, limit=10)
        print(json.dumps(results, indent=2))
        return

    summary = await client.scout_team(
        args.target,
        max_matches=args.max_matches,
        include_pugs=args.include_pugs,
        only_esea=args.only_esea,
        comp_filter=args.comp_filter,
        latest_started_season=not args.all_seasons,
    )

    tdir = team_dir(summary["team"]["name"] or summary["team"]["nickname"] or "Unknown Team")

    if args.download_demos:
        slug = summary["team"]["nickname"] or summary["team"]["name"] or "team"
        dl_res = await client.try_download_demos(
            summary["demo_targets"],
            slug,
            only_our_pool=not args.all_map_demos,
            max_demos=args.max_demos,
            out_dir=tdir / "demos",
        )
        summary["download_Attempt"] = dl_res

    json_out = Path(args.json_out) if args.json_out else (tdir / "faceit_scout.json")
    md_out = Path(args.md_out) if args.md_out else (tdir / "faceit_scout.md")
    json_out.parent.mkdir(parents=True, exist_ok=True)

    json_out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    md_text = format_markdown_summary(summary)
    md_out.write_text(md_text, encoding="utf-8")

    print(md_text)
    print(f"\nSaved JSON -> {json_out}")
    print(f"Saved Markdown -> {md_out}")
    print(f"Team scouting folder -> {tdir}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Scout a FACEIT / ESEA CS2 team's map pool, vetoes, and demo links.")
    parser.add_argument("target", help="FACEIT team URL, team UUID, or team search name")
    parser.add_argument("--search-only", action="store_true", help="Only search for matching FACEIT CS2 teams")
    parser.add_argument("--max-matches", type=int, default=50, help="Max team matches to inspect (default: 50)")
    parser.add_argument("--include-pugs", action="store_true", help="Include 5-stack matchmaking PUGs")
    parser.add_argument("--only-esea", action="store_true", help="Only include ESEA league/playoff matches")
    parser.add_argument("--comp-filter", help="Regex filter on competition_name (e.g. 'S59' for Season 59)")
    parser.add_argument("--all-seasons", action="store_true", help="Include older ESEA seasons instead of auto-selecting the latest started season")
    parser.add_argument("--download-demos", action="store_true", help="Attempt to download demos via FACEIT Downloads API")
    parser.add_argument("--all-map-demos", action="store_true", help="Include demos outside our active map pool")
    parser.add_argument("--max-demos", type=int, default=30, help="Max demos to fetch/target (default: 30)")
    parser.add_argument("--json-out", help="Custom JSON output path")
    parser.add_argument("--md-out", help="Custom Markdown output path")
    args = parser.parse_args()
    asyncio.run(async_main(args))


if __name__ == "__main__":
    main()
