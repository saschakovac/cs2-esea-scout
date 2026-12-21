from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

import httpx

from src.config import (
    DEMOS_DIR,
    FACEIT_API_KEY,
    FACEIT_DOWNLOADS_API_KEY,
    OUR_CORE_MAPS,
    OUR_FLOATER_MAPS,
    OUR_PERMABAN_CANDIDATES,
)

DATA_API_BASE = "https://open.faceit.com/data/v4"
DOWNLOADS_API_URL = "https://open.faceit.com/download/v2/demos/download"

UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
MATCH_ID_RE = re.compile(r"1-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


ESEA_COMP_RE = re.compile(
    r"(esea|\bs\d{2}\b.*\b(open|intermediate|im|main|advanced|challenger|masters|impact|regular season|playoffs)\b)",
    re.IGNORECASE,
)
SEASON_NUM_RE = re.compile(r"(?:\bS|\bSeason\s*)(\d{2,3})\b", re.IGNORECASE)


def _extract_season_num(comp_name: str) -> int | None:
    m = SEASON_NUM_RE.search(comp_name or "")
    return int(m.group(1)) if m else None


def normalize_map_name(raw: str) -> str:
    s = raw.strip().lower()
    alias = {
        "mirage": "de_mirage",
        "dust2": "de_dust2",
        "dust ii": "de_dust2",
        "anubis": "de_anubis",
        "cache": "de_cache",
        "ancient": "de_ancient",
        "nuke": "de_nuke",
        "inferno": "de_inferno",
        "vertigo": "de_vertigo",
        "overpass": "de_overpass",
        "train": "de_train",
    }
    if s in alias:
        return alias[s]
    if not s.startswith("de_") and f"de_{s}" in alias.values():
        return f"de_{s}"
    return s


class FaceitScoutClient:
    def __init__(self, api_key: str | None = None, downloads_key: str | None = None) -> None:
        self.api_key = (api_key or FACEIT_API_KEY).strip()
        self.downloads_key = (downloads_key or FACEIT_DOWNLOADS_API_KEY or self.api_key).strip()
        if not self.api_key:
            raise ValueError("Missing FACEIT_API_KEY. Set it in .env or environment.")
        self._headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
        }

    async def _get(self, client: httpx.AsyncClient, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{DATA_API_BASE}{path}"
        for attempt in range(4):
            resp = await client.get(url, headers=self._headers, params=params, timeout=20.0)
            if resp.status_code == 429 or resp.status_code >= 500:
                delay = float(resp.headers.get("Retry-After") or (0.6 * (2 ** attempt)))
                await asyncio.sleep(min(delay, 5.0))
                continue
            resp.raise_for_status()
            return resp.json()
        resp.raise_for_status()
        return resp.json()

    async def search_teams(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        async with httpx.AsyncClient() as client:
            data = await self._get(client, "/search/teams", {"nickname": query, "game": "cs2", "limit": limit})
            return data.get("items", [])

    async def resolve_team_id(self, target: str) -> str:
        target = target.strip()
        if "/teams/" in target:
            after = target.split("/teams/", 1)[1]
            m = UUID_RE.search(after)
            if m:
                return m.group(0)
        if "/room/" in target or MATCH_ID_RE.fullmatch(target):
            m = MATCH_ID_RE.search(target)
            if m:
                async with httpx.AsyncClient() as client:
                    match = await self._get(client, f"/matches/{m.group(0)}")
                teams = match.get("teams", {})
                f1 = teams.get("faction1", {})
                f2 = teams.get("faction2", {})
                raise ValueError(
                    f"Provided a match room URL instead of a team URL. Teams in match:\n"
                    f"  1) {f1.get('name')} -> https://www.faceit.com/en/teams/{f1.get('faction_id')}\n"
                    f"  2) {f2.get('name')} -> https://www.faceit.com/en/teams/{f2.get('faction_id')}"
                )
        m = UUID_RE.fullmatch(target)
        if m:
            return m.group(0)

        items = await self.search_teams(target, limit=5)
        if not items:
            raise ValueError(f"Could not find any CS2 FACEIT team matching '{target}'.")
        # Prefer exact case-insensitive name/tag match if present
        for item in items:
            if item.get("name", "").lower() == target.lower() or item.get("chat_room_id", "").lower() == target.lower():
                return item["team_id"]
        return items[0]["team_id"]

    async def scout_team(
        self,
        target: str,
        *,
        max_matches: int = 50,
        player_history_depth: int = 500,
        include_pugs: bool = False,
        only_esea: bool = False,
        comp_filter: str | None = None,
        latest_started_season: bool = True,
    ) -> dict[str, Any]:
        team_id = await self.resolve_team_id(target)
        sem = asyncio.Semaphore(4)

        async with httpx.AsyncClient() as client:
            team_info = await self._get(client, f"/teams/{team_id}")
            try:
                lifetime_stats = await self._get(client, f"/teams/{team_id}/stats/cs2")
            except httpx.HTTPStatusError:
                lifetime_stats = {}

            members = team_info.get("members", [])
            roster_ids = {m["user_id"] for m in members if "user_id" in m}

            async def fetch_member_history(user_id: str) -> list[dict[str, Any]]:
                items: list[dict[str, Any]] = []
                for offset in range(0, player_history_depth, 100):
                    batch_limit = min(100, player_history_depth - offset)
                    async with sem:
                        try:
                            res = await self._get(
                                client,
                                f"/players/{user_id}/history",
                                {"game": "cs2", "offset": offset, "limit": batch_limit},
                            )
                            page = res.get("items", [])
                            items.extend(page)
                            if len(page) < batch_limit:
                                break
                        except httpx.HTTPStatusError:
                            break
                return items

            histories = await asyncio.gather(*(fetch_member_history(m["user_id"]) for m in members if "user_id" in m))

            candidate_matches: dict[str, dict[str, Any]] = {}
            for hist in histories:
                for item in hist:
                    mid = item.get("match_id")
                    if not mid or mid in candidate_matches:
                        continue
                    comp_type = (item.get("competition_type") or "").lower()
                    comp_name = item.get("competition_name") or ""
                    teams = item.get("teams", {})

                    matched_faction_key = None
                    for fkey in ("faction1", "faction2"):
                        fobj = teams.get(fkey, {})
                        fid = fobj.get("team_id") or fobj.get("faction_id")
                        fplayers = {p.get("player_id") for p in fobj.get("players", [])}
                        if fid == team_id:
                            matched_faction_key = fkey
                            break
                        if comp_type != "matchmaking" and len(fplayers & roster_ids) >= 3:
                            matched_faction_key = fkey
                            break

                    if not matched_faction_key:
                        continue
                    opp_key_check = "faction2" if matched_faction_key == "faction1" else "faction1"
                    opp_obj_check = teams.get(opp_key_check, {})
                    if (opp_obj_check.get("team_id") == "bye") or (opp_obj_check.get("nickname", "").lower() == "bye"):
                        continue
                    if not include_pugs and comp_type == "matchmaking":
                        continue
                    if only_esea and not ESEA_COMP_RE.search(comp_name):
                        continue
                    if comp_filter and not re.search(comp_filter, comp_name, re.IGNORECASE):
                        continue

                    item["_our_faction"] = matched_faction_key
                    candidate_matches[mid] = item

            detected_season: str | None = None
            if latest_started_season and not comp_filter:
                started_seasons: set[int] = set()
                for item in candidate_matches.values():
                    cname = item.get("competition_name") or ""
                    if not ESEA_COMP_RE.search(cname):
                        continue
                    snum = _extract_season_num(cname)
                    if snum is None:
                        continue
                    status = (item.get("status") or "").upper()
                    has_started = bool(item.get("started_at") or item.get("finished_at")) or status in (
                        "FINISHED",
                        "ONGOING",
                        "LIVE",
                    )
                    if has_started:
                        started_seasons.add(snum)
                if started_seasons:
                    target_season = max(started_seasons)
                    detected_season = f"S{target_season}"
                    candidate_matches = {
                        mid: item
                        for mid, item in candidate_matches.items()
                        if _extract_season_num(item.get("competition_name") or "") == target_season
                    }

            sorted_candidates = sorted(
                candidate_matches.values(),
                key=lambda x: x.get("started_at") or x.get("finished_at") or 0,
                reverse=True,
            )[:max_matches]

            async def fetch_full_match(stub: dict[str, Any]) -> dict[str, Any] | None:
                mid = stub["match_id"]
                async with sem:
                    try:
                        details = await self._get(client, f"/matches/{mid}")
                    except httpx.HTTPStatusError:
                        return None
                    try:
                        stats = await self._get(client, f"/matches/{mid}/stats")
                    except httpx.HTTPStatusError:
                        stats = {"rounds": []}
                return self._parse_match_record(team_id, roster_ids, stub, details, stats)

            parsed_matches = [
                m for m in await asyncio.gather(*(fetch_full_match(c) for c in sorted_candidates)) if m is not None
            ]

        summary = self._aggregate_scouting_summary(team_info, lifetime_stats, parsed_matches)
        summary["detected_season"] = detected_season
        return summary

    def _parse_match_record(
        self,
        team_id: str,
        roster_ids: set[str],
        stub: dict[str, Any],
        details: dict[str, Any],
        stats: dict[str, Any],
    ) -> dict[str, Any]:
        teams = details.get("teams", {})
        our_fkey = stub.get("_our_faction", "faction1")
        for fkey in ("faction1", "faction2"):
            fobj = teams.get(fkey, {})
            fid = fobj.get("faction_id") or fobj.get("team_id")
            r_ids = {p.get("player_id") for p in fobj.get("roster", [])}
            if fid == team_id or len(r_ids & roster_ids) >= 3:
                our_fkey = fkey
                break
        opp_fkey = "faction2" if our_fkey == "faction1" else "faction1"

        our_team_obj = teams.get(our_fkey, {})
        opp_team_obj = teams.get(opp_fkey, {})
        our_faction_id = our_team_obj.get("faction_id") or team_id

        started_ts = details.get("started_at") or details.get("configured_at") or stub.get("started_at") or 0
        date_str = (
            dt.datetime.fromtimestamp(started_ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")
            if started_ts
            else "unknown"
        )

        # Parse voting / map pool
        voting = details.get("voting") or {}
        pool_entities: list[str] = []
        picked_maps: list[str] = []
        explicit_bans_by_team: list[str] = []
        explicit_picks_by_team: list[str] = []

        map_voting = voting.get("map", {}) if isinstance(voting, dict) else {}
        if isinstance(map_voting, dict):
            for ent in map_voting.get("entities", []) or []:
                guid = ent.get("guid") or ent.get("class_name") or ent.get("name")
                if guid:
                    pool_entities.append(normalize_map_name(guid))
            for p in map_voting.get("pick", []) or []:
                picked_maps.append(normalize_map_name(p))

        # Parse per-map stats from /matches/{id}/stats
        maps_played: list[dict[str, Any]] = []
        player_perf: list[dict[str, Any]] = []

        for rnd in stats.get("rounds", []) or []:
            rstats = rnd.get("round_stats", {})
            map_name = normalize_map_name(rstats.get("Map", ""))
            winner_fid = rstats.get("Winner")

            our_m_score = None
            opp_m_score = None
            our_first_half = None
            our_second_half = None

            for tstat in rnd.get("teams", []) or []:
                tfid = tstat.get("team_id")
                ts = tstat.get("team_stats", {})
                final_s = int(ts.get("Final Score", 0)) if str(ts.get("Final Score", "")).isdigit() else None
                fh = int(ts.get("First Half Score", 0)) if str(ts.get("First Half Score", "")).isdigit() else None
                sh = int(ts.get("Second Half Score", 0)) if str(ts.get("Second Half Score", "")).isdigit() else None

                is_us = (tfid == our_faction_id) or (
                    {p.get("player_id") for p in tstat.get("players", [])} & roster_ids
                )
                if is_us:
                    our_m_score = final_s
                    our_first_half = fh
                    our_second_half = sh
                    if winner_fid is None and final_s is not None:
                        pass
                    for p in tstat.get("players", []) or []:
                        ps = p.get("player_stats", {})
                        player_perf.append(
                            {
                                "player_id": p.get("player_id"),
                                "nickname": p.get("nickname"),
                                "map": map_name,
                                "kills": _to_float(ps.get("Kills")),
                                "deaths": _to_float(ps.get("Deaths")),
                                "assists": _to_float(ps.get("Assists")),
                                "adr": _to_float(ps.get("ADR")),
                                "kr": _to_float(ps.get("K/R Ratio")),
                                "kd": _to_float(ps.get("K/D Ratio")),
                                "hs_pct": _to_float(ps.get("Headshots %")),
                                "mvps": _to_float(ps.get("MVPs")),
                            }
                        )
                else:
                    opp_m_score = final_s

            won_map = (winner_fid == our_faction_id) if winner_fid else (
                (our_m_score > opp_m_score) if (our_m_score is not None and opp_m_score is not None) else None
            )
            maps_played.append(
                {
                    "map": map_name,
                    "won": won_map,
                    "our_score": our_m_score,
                    "opp_score": opp_m_score,
                    "our_first_half": our_first_half,
                    "our_second_half": our_second_half,
                }
            )

        # Fallback if stats endpoint was empty (e.g. forfeit or stats not indexed) but voting.map.pick exists
        if not maps_played and picked_maps:
            results = details.get("results", {})
            winner_f = results.get("winner")
            for pm in picked_maps:
                maps_played.append(
                    {
                        "map": pm,
                        "won": (winner_f == our_fkey) if winner_f else None,
                        "our_score": results.get("score", {}).get(our_fkey),
                        "opp_score": results.get("score", {}).get(opp_fkey),
                        "our_first_half": None,
                        "our_second_half": None,
                    }
                )

        played_set = {m["map"] for m in maps_played if m["map"]}
        unplayed_in_pool = [m for m in pool_entities if m not in played_set]

        faceit_url = (details.get("faceit_url") or f"https://www.faceit.com/en/cs2/room/{details.get('match_id')}").replace(
            "{lang}", "en"
        )

        return {
            "match_id": details.get("match_id"),
            "date": date_str,
            "timestamp": started_ts,
            "competition_name": details.get("competition_name"),
            "competition_type": details.get("competition_type"),
            "best_of": details.get("best_of"),
            "opponent_name": opp_team_obj.get("name") or opp_team_obj.get("nickname") or "Unknown",
            "opponent_id": opp_team_obj.get("faction_id"),
            "our_roster": [p.get("nickname") for p in our_team_obj.get("roster", [])],
            "maps_played": maps_played,
            "pool_entities": pool_entities,
            "unplayed_in_pool": unplayed_in_pool,
            "explicit_bans": explicit_bans_by_team,
            "explicit_picks": explicit_picks_by_team,
            "demo_urls": details.get("demo_url") or [],
            "faceit_url": faceit_url,
            "status": details.get("status"),
            "player_perf": player_perf,
        }

    def _aggregate_scouting_summary(
        self,
        team_info: dict[str, Any],
        lifetime_stats: dict[str, Any],
        matches: list[dict[str, Any]],
    ) -> dict[str, Any]:
        map_records: dict[str, dict[str, Any]] = {}
        pool_appearances: dict[str, int] = {}

        def ensure_map(m: str) -> dict[str, Any]:
            if m not in map_records:
                map_records[m] = {
                    "map": m,
                    "played": 0,
                    "wins": 0,
                    "losses": 0,
                    "rounds_won": 0,
                    "rounds_lost": 0,
                    "in_pool_count": 0,
                    "vetoed_out_count": 0,
                    "recent_results": [],
                }
            return map_records[m]

        player_totals: dict[str, dict[str, Any]] = {}

        for match in matches:
            for ent in set(match["pool_entities"]):
                rec = ensure_map(ent)
                rec["in_pool_count"] += 1
                pool_appearances[ent] = pool_appearances.get(ent, 0) + 1
            for unp in set(match["unplayed_in_pool"]):
                ensure_map(unp)["vetoed_out_count"] += 1

            for mp in match["maps_played"]:
                mname = mp["map"]
                if not mname:
                    continue
                rec = ensure_map(mname)
                rec["played"] += 1
                if mp["won"] is True:
                    rec["wins"] += 1
                elif mp["won"] is False:
                    rec["losses"] += 1
                if isinstance(mp["our_score"], int) and isinstance(mp["opp_score"], int):
                    rec["rounds_won"] += mp["our_score"]
                    rec["rounds_lost"] += mp["opp_score"]
                    score_tag = f"{'W' if mp['won'] else 'L'} {mp['our_score']}-{mp['opp_score']} vs {match['opponent_name']} ({match['date']})"
                else:
                    score_tag = f"{'W' if mp['won'] else 'L'} vs {match['opponent_name']} ({match['date']})"
                rec["recent_results"].append(score_tag)

            for pp in match["player_perf"]:
                nick = pp["nickname"] or pp["player_id"]
                pt = player_totals.setdefault(
                    nick,
                    {"nickname": nick, "maps": 0, "kills": 0.0, "deaths": 0.0, "adr_sum": 0.0, "adr_n": 0, "hs_sum": 0.0},
                )
                pt["maps"] += 1
                pt["kills"] += pp["kills"]
                pt["deaths"] += pp["deaths"]
                if pp["adr"] > 0:
                    pt["adr_sum"] += pp["adr"]
                    pt["adr_n"] += 1
                pt["hs_sum"] += pp["hs_pct"]

        for rec in map_records.values():
            rec["win_rate"] = round(rec["wins"] / rec["played"] * 100, 1) if rec["played"] else 0.0
            total_r = rec["rounds_won"] + rec["rounds_lost"]
            rec["round_win_rate"] = round(rec["rounds_won"] / total_r * 100, 1) if total_r else 0.0
            rec["avoid_rate"] = (
                round(rec["vetoed_out_count"] / rec["in_pool_count"] * 100, 1) if rec["in_pool_count"] else 0.0
            )

        players_summary = []
        for pt in sorted(player_totals.values(), key=lambda x: (-x["maps"], -x["kills"])):
            kd = round(pt["kills"] / max(pt["deaths"], 1.0), 2)
            adr = round(pt["adr_sum"] / pt["adr_n"], 1) if pt["adr_n"] else 0.0
            hs = round(pt["hs_sum"] / max(pt["maps"], 1), 1)
            players_summary.append(
                {
                    "nickname": pt["nickname"],
                    "maps_played": pt["maps"],
                    "kd_ratio": kd,
                    "avg_adr": adr,
                    "avg_hs_pct": hs,
                }
            )

        veto_advice = self._build_veto_advice(map_records)

        # Build demo targets across ALL maps the opponent actually plays (don't filter out maps by our .env pool)
        demo_targets = []
        for match in matches:
            if not match["demo_urls"]:
                continue
            played_names = [m["map"] for m in match["maps_played"] if m["map"]]
            demo_targets.append(
                {
                    "match_id": match["match_id"],
                    "date": match["date"],
                    "competition": match["competition_name"],
                    "stage": "Playoffs" if "playoff" in (match["competition_name"] or "").lower() else "Regular Season",
                    "opponent": match["opponent_name"],
                    "maps": played_names,
                    "matches_our_pool": any(m in (OUR_CORE_MAPS + OUR_FLOATER_MAPS) for m in played_names),
                    "faceit_room_url": match["faceit_url"],
                    "demo_resource_urls": match["demo_urls"],
                    "priority": True,
                }
            )

        return {
            "team": {
                "team_id": team_info.get("team_id"),
                "name": team_info.get("name"),
                "nickname": team_info.get("nickname"),
                "faceit_url": f"https://www.faceit.com/en/teams/{team_info.get('team_id')}",
                "registered_members": [m.get("nickname") for m in team_info.get("members", [])],
            },
            "matches_analyzed": len(matches),
            "map_pool": sorted(map_records.values(), key=lambda r: (-r["played"], -r["wins"], r["map"])),
            "players": players_summary,
            "veto_advice": veto_advice,
            "demo_targets": demo_targets,
            "matches": matches,
        }

    def _build_veto_advice(self, map_records: dict[str, dict[str, Any]]) -> dict[str, Any]:
        # Focus primarily on the opponent's own map pool, comfort picks, bans, and weaknesses across ALL maps.
        all_recs = list(map_records.values())
        played_recs = [r for r in all_recs if r["played"] > 0]
        avoided_recs = [r for r in all_recs if r["played"] == 0 and r["in_pool_count"] > 0]
        avoided_recs.sort(key=lambda r: (-r["vetoed_out_count"], r["map"]))

        comfort_maps = sorted(
            played_recs,
            key=lambda r: (-(r["wins"] * 2 + r["played"]), -r["win_rate"], -r["round_win_rate"]),
        )
        weak_maps = sorted(
            played_recs,
            key=lambda r: (r["win_rate"], r["round_win_rate"], -r["played"]),
        )

        # Rank all maps by opponent vulnerability (avoided/unplayed or low win rate)
        opp_ranked = []
        for rec in sorted(all_recs, key=lambda r: (r["played"] > 0, r["win_rate"], r["round_win_rate"], -r["played"])):
            if rec["played"] == 0:
                note = f"Unplayed — vetoed out {rec['vetoed_out_count']}/{rec['in_pool_count']} times (likely permaban/avoid)"
            else:
                note = f"{rec['wins']}-{rec['losses']} ({rec['win_rate']}% WR, {rec['round_win_rate']}% RWR, vetoed {rec['vetoed_out_count']}/{rec['in_pool_count']})"
            opp_ranked.append(
                {
                    "map": rec["map"],
                    "note": note,
                    "opponent_played": rec["played"],
                    "opponent_wins": rec["wins"],
                    "opponent_losses": rec["losses"],
                    "win_rate": rec["win_rate"],
                    "round_win_rate": rec["round_win_rate"],
                }
            )

        # Light reference note for .env permaban candidates (decorative/optional)
        ban_comparison = []
        for bmap in OUR_PERMABAN_CANDIDATES:
            rec = map_records.get(bmap, {"map": bmap, "played": 0, "wins": 0, "losses": 0, "win_rate": 0.0, "round_win_rate": 0.0})
            threat = rec["played"] * 15 + rec["wins"] * 25 + rec["round_win_rate"] * 0.5
            ban_comparison.append({"map": bmap, "threat_score": round(threat, 1), **rec})
        ban_comparison.sort(key=lambda x: -x["threat_score"])

        return {
            "opponent_permabans": [r["map"] for r in avoided_recs],
            "opponent_comfort_picks": [
                f"{r['map']} ({r['wins']}-{r['losses']}, {r['win_rate']}% WR, {r['round_win_rate']}% RWR)"
                for r in comfort_maps[:3]
            ],
            "opponent_weakest_played": [
                f"{r['map']} ({r['wins']}-{r['losses']}, {r['win_rate']}% WR, {r['round_win_rate']}% RWR)"
                for r in weak_maps[:3]
            ],
            "opponent_target_ranking": opp_ranked,
            "permaban_candidates_ref": ban_comparison,
        }

    async def try_download_demos(
        self,
        demo_targets: list[dict[str, Any]],
        team_slug: str,
        *,
        only_our_pool: bool = False,
        max_demos: int = 30,
        out_dir: Path | None = None,
    ) -> dict[str, Any]:
        out_dir = out_dir or (DEMOS_DIR / re.sub(r"[^a-zA-Z0-9_-]+", "_", team_slug))
        out_dir.mkdir(parents=True, exist_ok=True)

        downloaded: list[str] = []
        manual_links: list[dict[str, Any]] = []
        downloads_api_status = "untested"

        headers = {
            "Authorization": f"Bearer {self.downloads_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        filtered = [t for t in demo_targets if (t["matches_our_pool"] or not only_our_pool)][:max_demos]

        async with httpx.AsyncClient() as client:
            for item in filtered:
                for idx, res_url in enumerate(item["demo_resource_urls"]):
                    map_label = item["maps"][idx] if idx < len(item["maps"]) else (item["maps"][0] if item["maps"] else "map")
                    ext = ".dem.zst" if res_url.endswith(".zst") else (".dem.gz" if res_url.endswith(".gz") else ".dem")
                    safe_opp = re.sub(r"[^a-zA-Z0-9_-]+", "_", item["opponent"])[:24]
                    dest = out_dir / f"{item['date']}_{map_label}_vs_{safe_opp}_{item['match_id'][:8]}{ext}"
                    if dest.exists() and dest.stat().st_size > 1024:
                        downloaded.append(str(dest))
                        continue

                    if downloads_api_status != "forbidden":
                        resp = await client.post(DOWNLOADS_API_URL, headers=headers, json={"resource_url": res_url}, timeout=20.0)
                        if resp.status_code == 200:
                            downloads_api_status = "authorized"
                            signed_url = (resp.json().get("payload") or {}).get("download_url")
                            if signed_url:
                                async with client.stream("GET", signed_url, timeout=120.0, follow_redirects=True) as dstream:
                                    dstream.raise_for_status()
                                    with dest.open("wb") as fh:
                                        async for chunk in dstream.aiter_bytes(chunk_size=1024 * 256):
                                            fh.write(chunk)
                                downloaded.append(str(dest))
                                continue
                        elif resp.status_code in (401, 403):
                            downloads_api_status = "forbidden"

                    manual_links.append(
                        {
                            "date": item["date"],
                            "map": map_label,
                            "opponent": item["opponent"],
                            "competition": item["competition"],
                            "faceit_room_url": item["faceit_room_url"],
                            "resource_url": res_url,
                        }
                    )

        return {
            "downloads_api_status": downloads_api_status,
            "output_dir": str(out_dir),
            "downloaded_files": downloaded,
            "manual_or_browser_targets": manual_links,
        }


def _to_float(val: Any) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return 0.0
