from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import src.config as cfg
from src.config import team_dir
from src.rich_export import markdown_to_docx
from src.demo_analyzer import (
    MapCalloutResolver,
    detect_target_rosters,
    discover_and_unpack_demos,
    format_round_clock,
    load_demo_bundle,
)

import polars as pl


def _normalize_map(raw: str) -> str:
    s = raw.strip().lower()
    if not s.startswith("de_") and s in {"mirage", "dust2", "anubis", "cache", "ancient", "nuke", "inferno", "overpass", "train", "vertigo"}:
        return f"de_{s}"
    return s


def build_map_antistrat(
    team_label: str,
    target_sids: set[int],
    map_name: str,
    bundles: list[dict[str, Any]],
) -> dict[str, Any]:
    resolver = MapCalloutResolver(map_name)

    ct_pistols: list[dict[str, Any]] = []
    t_pistols: list[dict[str, Any]] = []
    ct_r2_after_loss: list[dict[str, Any]] = []
    ct_r2_after_win: list[dict[str, Any]] = []
    t_r2_after_loss: list[dict[str, Any]] = []
    t_r2_after_win: list[dict[str, Any]] = []

    ct_eco_force_setups: list[dict[str, Any]] = []
    t_eco_force_rounds: list[dict[str, Any]] = []

    ct_gun_lane_counts: Counter[str] = Counter()
    ct_gun_player_spots: dict[str, Counter[str]] = defaultdict(Counter)
    ct_gun_player_lanes: dict[str, Counter[str]] = defaultdict(Counter)
    ct_awp_holders: Counter[str] = Counter()
    ct_gun_rounds = 0
    ct_early_peeks: dict[str, list[str]] = defaultdict(list)

    t_gun_player_spots: dict[str, Counter[str]] = defaultdict(Counter)
    t_gun_player_lanes: dict[str, Counter[str]] = defaultdict(Counter)
    t_gun_plants: Counter[str] = Counter()
    t_gun_smokes: dict[str, Counter[str]] = defaultdict(Counter)
    t_gun_molos: dict[str, Counter[str]] = defaultdict(Counter)
    t_gun_rounds = 0
    t_grouped_early = 0
    t_sync_burst_count = 0
    t_plant_times: list[float] = []

    demos_used = 0
    for b in bundles:
        if b["map_name"] != map_name:
            continue
        d = b["demo"]
        rounds_df = d.rounds.filter(~pl.col("is_knife_round"))
        if rounds_df.is_empty():
            continue
        demo_sids = {int(p["steamid"]) for p in b["players"]}
        active_sids = demo_sids & target_sids
        if len(active_sids) < 2:
            continue

        demos_used += 1
        tick_rate = float(d.tick_rate or 64.0)
        max_tick = int(d.header.get("playback_ticks") or 99999999)
        sid_to_name = {int(p["steamid"]): p["name"] for p in b["players"] if int(p["steamid"]) in active_sids and p.get("name")}

        rounds_list = rounds_df.to_dicts()
        econ_map = {(int(e["round_num"]), e["side"]): e for e in d.round_economy.to_dicts()}

        # Batch snapshot ticks: +8s, +15s, +22s for every valid round
        sample_ticks: list[int] = []
        r_ticks: dict[int, dict[str, int]] = {}
        for r in rounds_list:
            if r.get("freeze_end_tick") is None or r.get("end_tick") is None:
                continue
            rnum = int(r["round_num"])
            ft = int(r["freeze_end_tick"])
            et = int(r["end_tick"])
            t8 = min(ft + int(8 * tick_rate), et, max_tick)
            t15 = min(ft + int(15 * tick_rate), et, max_tick)
            t22 = min(ft + int(22 * tick_rate), et, max_tick)
            r_ticks[rnum] = {"t8": t8, "t15": t15, "t22": t22}
            sample_ticks.extend([t8, t15, t22])

        snaps_df = d.snapshots(ticks=sorted(set(t for t in sample_ticks if t > 0))) if sample_ticks else pl.DataFrame()
        snaps_by_tick: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for row in snaps_df.to_dicts():
            snaps_by_tick[int(row["tick"])].append(row)

        kills_list = d.kills.sort("tick").to_dicts()
        bombs_list = d.bomb.sort("tick").to_dicts()
        smokes_list = d.smokes.sort("start_tick").to_dicts()
        molos_list = (
            d.grenades.filter(pl.col("type") == "molotov")
            .sort("tick")
            .group_by(["entity_id", "entity_serial", "thrower_steamid"], maintain_order=True)
            .last()
            .to_dicts()
        )
        all_throws_list = (
            d.grenades.filter(pl.col("type").is_in(["smoke", "molotov", "flashbang", "he"]))
            .sort("tick")
            .group_by(["entity_id", "entity_serial", "thrower_steamid", "type"], maintain_order=True)
            .first()
            .to_dicts()
        )

        prev_pistol_won: bool | None = None
        prev_pistol_side: str | None = None

        for r in rounds_list:
            rnum = int(r["round_num"])
            if rnum not in r_ticks:
                continue
            ft = int(r["freeze_end_tick"])
            et = int(r["end_tick"])
            st = int(r["start_tick"]) if r.get("start_tick") is not None else max(0, ft - int(15 * tick_rate))
            tk = r_ticks[rnum]

            rows8 = [row for row in snaps_by_tick.get(tk["t8"], []) if int(row["steamid"]) in active_sids and (row.get("health") or 0) > 0]
            rows15 = [row for row in snaps_by_tick.get(tk["t15"], []) if int(row["steamid"]) in active_sids and (row.get("health") or 0) > 0]
            rows22 = [row for row in snaps_by_tick.get(tk["t22"], []) if int(row["steamid"]) in active_sids and (row.get("health") or 0) > 0]
            if not rows8:
                continue

            our_side = Counter(row["side"] for row in rows8 if row["side"]).most_common(1)[0][0]
            won = r["winner_side"] == our_side
            econ = econ_map.get((rnum, our_side), {})
            buy_type = econ.get("buy_type", "full")
            equip_val = int(econ.get("equipment_value") or 0)
            is_pistol = (buy_type == "pistol") or (rnum in (1, 13))

            rkills = [k for k in kills_list if st <= int(k["tick"]) <= et]
            rbombs = [bm for bm in bombs_list if st <= int(bm["tick"]) <= et and bm["event"] == "finish_plant"]
            plant_site = rbombs[0]["bombsite"] if rbombs else "-"

            def _fmt_positions(rows: list[dict[str, Any]]) -> tuple[str, str]:
                lanes: Counter[str] = Counter()
                parts: list[str] = []
                for rw in rows:
                    nm = sid_to_name.get(int(rw["steamid"]), rw["name"] or "Player")
                    cl = resolver.place(rw["x"], rw["y"], rw["z"])
                    lanes[resolver.lane(cl)] += 1
                    parts.append(f"{nm}@{cl}")
                fmt = (
                    f"{lanes['A']}A-{lanes['Outside']}Out-{lanes['Ramp/B']}Ramp"
                    if map_name == "de_nuke"
                    else f"{lanes['A']}A-{lanes['Mid']}Mid-{lanes['B']}B"
                )
                return fmt, ", ".join(parts)

            fmt8, pos8 = _fmt_positions(rows8)
            fmt15, pos15 = _fmt_positions(rows15)
            fmt22, pos22 = _fmt_positions(rows22)

            # ---- PISTOLS ----
            if is_pistol:
                nades_thrown = [
                    gr["type"]
                    for gr in all_throws_list
                    if int(gr["thrower_steamid"] or 0) in active_sids and ft <= int(gr["tick"]) <= min(et, ft + int(30 * tick_rate))
                ]
                entry = {
                    "demo": b["label"],
                    "round": rnum,
                    "result": "WON" if won else "LOST",
                    "plant": plant_site,
                    "fmt_8s": fmt8,
                    "pos_8s": pos8,
                    "fmt_15s": fmt15,
                    "pos_15s": pos15,
                    "fmt_22s": fmt22,
                    "pos_22s": pos22,
                    "early_nades": dict(Counter(nades_thrown)),
                }
                if our_side == "counter-terrorist":
                    ct_pistols.append(entry)
                else:
                    t_pistols.append(entry)
                prev_pistol_won = won
                prev_pistol_side = our_side
                continue

            # ---- ROUND 2 AFTER PISTOL ----
            if rnum in (2, 14) and prev_pistol_side == our_side and prev_pistol_won is not None:
                r2_entry = {
                    "demo": b["label"],
                    "round": rnum,
                    "buy_type": buy_type,
                    "equip_val": equip_val,
                    "result": "WON" if won else "LOST",
                    "fmt_15s": fmt15,
                    "plant": plant_site,
                }
                if our_side == "counter-terrorist":
                    (ct_r2_after_win if prev_pistol_won else ct_r2_after_loss).append(r2_entry)
                else:
                    (t_r2_after_win if prev_pistol_won else t_r2_after_loss).append(r2_entry)

            # ---- CT SIDE ----
            if our_side == "counter-terrorist":
                if buy_type in ("eco", "force"):
                    ct_eco_force_setups.append(
                        {
                            "demo": b["label"],
                            "round": rnum,
                            "buy_type": buy_type,
                            "result": "WON" if won else "LOST",
                            "fmt_15s": fmt15,
                            "pos_15s": pos15,
                        }
                    )
                else:
                    ct_gun_rounds += 1
                    ct_gun_lane_counts[fmt15] += 1
                    for rw in rows8:
                        if (rw.get("primary_weapon") or "").lower() == "awp":
                            ct_awp_holders[sid_to_name.get(int(rw["steamid"]), rw["name"] or "Player")] += 1
                    for rw in rows15:
                        nm = sid_to_name.get(int(rw["steamid"]), rw["name"] or "Player")
                        cl = resolver.place(rw["x"], rw["y"], rw["z"])
                        ct_gun_player_spots[nm][cl] += 1
                        ct_gun_player_lanes[nm][resolver.lane(cl)] += 1

                if rkills:
                    fk = rkills[0]
                    el = max(0.0, (int(fk["tick"]) - ft) / tick_rate)
                    if el <= 22.0:
                        att = int(fk["attacker_steamid"] or 0)
                        vic = int(fk["victim_steamid"] or 0)
                        if att in active_sids:
                            cl = resolver.place(fk["attacker_x"], fk["attacker_y"], fk["attacker_z"])
                            ct_early_peeks[resolver.lane(cl)].append(
                                f"R{rnum} ({b['label'][:12]}): {fk['attacker_name']} KILL w/ `{fk['weapon']}` @ {cl} (`{format_round_clock(el)}`)"
                            )
                        elif vic in active_sids:
                            cl = resolver.place(fk["victim_x"], fk["victim_y"], fk["victim_z"])
                            ct_early_peeks[resolver.lane(cl)].append(
                                f"R{rnum} ({b['label'][:12]}): {fk['victim_name']} DIED w/ `{fk['weapon']}` @ {cl} (`{format_round_clock(el)}`)"
                            )

            # ---- T SIDE ----
            else:
                if buy_type in ("eco", "force"):
                    t_eco_force_rounds.append(
                        {
                            "demo": b["label"],
                            "round": rnum,
                            "buy_type": buy_type,
                            "result": "WON" if won else "LOST",
                            "fmt_15s": fmt15,
                            "plant": plant_site,
                        }
                    )
                else:
                    t_gun_rounds += 1
                    if rbombs:
                        t_plant_times.append(max(0.0, (int(rbombs[0]["tick"]) - ft) / tick_rate))
                    if plant_site != "-":
                        t_gun_plants[plant_site] += 1

                    lane_cnts: Counter[str] = Counter()
                    for rw in rows15:
                        nm = sid_to_name.get(int(rw["steamid"]), rw["name"] or "Player")
                        cl = resolver.place(rw["x"], rw["y"], rw["z"])
                        ln = resolver.lane(cl)
                        t_gun_player_spots[nm][cl] += 1
                        t_gun_player_lanes[nm][ln] += 1
                        if ln not in ("Spawn", "Other"):
                            lane_cnts[ln] += 1
                    if (lane_cnts and max(lane_cnts.values()) >= 4) or (len(lane_cnts) <= 1 and len(rows15) >= 4):
                        t_grouped_early += 1

                    plant_cap = int(rbombs[0]["tick"]) + int(3 * tick_rate) if rbombs else et
                    t_throws = sorted(
                        int(gr["tick"])
                        for gr in all_throws_list
                        if int(gr["thrower_steamid"] or 0) in active_sids and ft <= int(gr["tick"]) <= min(et, plant_cap)
                    )
                    win_t = int(10 * tick_rate)
                    j = 0
                    for i, tk_v in enumerate(t_throws):
                        while tk_v - t_throws[j] > win_t:
                            j += 1
                        if (i - j + 1) >= 3:
                            t_sync_burst_count += 1
                            break

                    for sm in smokes_list:
                        if int(sm["thrower_steamid"] or 0) in active_sids and ft <= int(sm["start_tick"]) <= min(et, ft + int(25 * tick_rate)):
                            cl = resolver.place(sm["x"], sm["y"], sm["z"])
                            t_gun_smokes[resolver.lane(cl)][cl] += 1
                    for ml in molos_list:
                        if int(ml["thrower_steamid"] or 0) in active_sids and ft <= int(ml["tick"]) <= min(et, ft + int(28 * tick_rate)):
                            cl = resolver.place(ml["x"], ml["y"], ml["z"])
                            t_gun_molos[resolver.lane(cl)][cl] += 1

    awper = ct_awp_holders.most_common(1)[0][0] if ct_awp_holders else None
    return {
        "team": team_label,
        "map": map_name,
        "demos_analyzed": demos_used,
        "awper": awper,
        "attacking_their_ct": {
            "ct_gun_rounds": ct_gun_rounds,
            "ct_awp_rounds": ct_awp_holders.get(awper, 0) if awper else 0,
            "ct_pistols": ct_pistols,
            "ct_r2_after_pistol_loss": ct_r2_after_loss,
            "ct_r2_after_pistol_win": ct_r2_after_win,
            "ct_eco_force_setups": ct_eco_force_setups,
            "ct_gun_formations": ct_gun_lane_counts.most_common(5),
            "ct_gun_player_holds": {p: cnt.most_common(2) for p, cnt in ct_gun_player_spots.items()},
            "ct_gun_player_primary_lane": {p: cnt.most_common(1)[0][0] for p, cnt in ct_gun_player_lanes.items() if cnt},
            "ct_early_peeks": {k: v[:6] for k, v in ct_early_peeks.items()},
        },
        "defending_their_t": {
            "t_gun_rounds": t_gun_rounds,
            "t_grouped_early": t_grouped_early,
            "t_sync_burst_count": t_sync_burst_count,
            "t_avg_plant_clock": format_round_clock(sum(t_plant_times) / len(t_plant_times)) if t_plant_times else "N/A",
            "t_pistols": t_pistols,
            "t_r2_after_pistol_loss": t_r2_after_loss,
            "t_r2_after_pistol_win": t_r2_after_win,
            "t_eco_force_rounds": t_eco_force_rounds,
            "t_gun_plants": dict(t_gun_plants),
            "t_gun_player_defaults": {p: cnt.most_common(2) for p, cnt in t_gun_player_spots.items()},
            "t_gun_player_primary_lane": {p: cnt.most_common(1)[0][0] for p, cnt in t_gun_player_lanes.items() if cnt},
            "t_early_smokes": {k: v.most_common(5) for k, v in t_gun_smokes.items()},
            "t_early_molos": {k: v.most_common(5) for k, v in t_gun_molos.items()},
        },
    }


def format_antistrat_markdown(data: dict[str, Any]) -> str:
    ct = data["attacking_their_ct"]
    tt = data["defending_their_t"]
    awper = data.get("awper")
    pretty_map = data["map"].replace("de_", "").capitalize()
    lines = [
        f"**{data['team']} - {pretty_map}** *({data['demos_analyzed']} Demo{'s' if data['demos_analyzed'] != 1 else ''})*",
        "",
        "**CT positions**",
    ]
    for player, spots in sorted(ct["ct_gun_player_holds"].items()):
        top_spot = spots[0][0] if spots else "Rotator"
        role_tag = f"AWPer / {top_spot}" if player == awper else top_spot
        lines.append(f"**{role_tag}:** {player}")

    lines.extend(["", "*Overall*", ""])
    if ct["ct_gun_formations"]:
        fmts = ", ".join(f"`{f}` ({c}x)" for f, c in ct["ct_gun_formations"][:4])
        lines.append(f"* Primary CT gun-round formations (`+15s`): {fmts}")
    eco_fmts = Counter(f"{e['buy_type']} `{e['fmt_15s']}`" for e in ct["ct_eco_force_setups"])
    if eco_fmts:
        lines.append("* CT eco/force stacks (`+15s`): " + ", ".join(f"{k} ({v}x)" for k, v in eco_fmts.most_common(5)))
    for r2 in ct["ct_r2_after_pistol_loss"]:
        lines.append(f"* R{r2['round']} after CT pistol loss (`{r2['demo'][:16]}`): `{r2['buy_type']}` (${r2['equip_val']}) in `{r2['fmt_15s']}` — {r2['result']}")
    for r2 in ct["ct_r2_after_pistol_win"]:
        lines.append(f"* R{r2['round']} after CT pistol win (`{r2['demo'][:16]}`): `{r2['buy_type']}` (${r2['equip_val']}) in `{r2['fmt_15s']}` — {r2['result']}")

    lines.extend(["", "*A site*", ""])
    a_players = [
        (p, ct["ct_gun_player_holds"][p])
        for p, ln in sorted(ct["ct_gun_player_primary_lane"].items())
        if ln == "A" and p != awper
    ]
    for p, spots in a_players:
        lines.append(f"* **{p}:** " + ", ".join(f"{s} ({c}x)" for s, c in spots))
    for pk in ct["ct_early_peeks"].get("A", []):
        lines.append(f"* Early aggression (`<=22s`): {pk}")
    if not a_players and not ct["ct_early_peeks"].get("A"):
        lines.append("* No dedicated non-AWP A anchor logged; rotates from Mid.")

    if awper:
        awp_spots = ", ".join(f"{s} ({c}x)" for s, c in ct["ct_gun_player_holds"].get(awper, []))
        lines.extend(["", f"**{awper} (AWPer)**", ""])
        lines.append(f"* Holds AWP in `{ct['ct_awp_rounds']}/{max(ct['ct_gun_rounds'], 1)}` CT gun rounds — primary `+15s` spots: {awp_spots}")
        for pk in ct["ct_early_peeks"].get("Mid", []) + ct["ct_early_peeks"].get("Outside", []):
            if awper.lower() in pk.lower():
                lines.append(f"* Early AWP peek: {pk}")

    lines.extend(["", "*B site*", ""])
    b_players = [
        (p, ct["ct_gun_player_holds"][p])
        for p, ln in sorted(ct["ct_gun_player_primary_lane"].items())
        if ln in ("B", "Ramp/B") and p != awper
    ]
    for p, spots in b_players:
        lines.append(f"* **{p}:** " + ", ".join(f"{s} ({c}x)" for s, c in spots))
    for pk in ct["ct_early_peeks"].get("B", []) + ct["ct_early_peeks"].get("Ramp/B", []):
        lines.append(f"* Early aggression (`<=22s`): {pk}")
    mid_peeks = [pk for pk in ct["ct_early_peeks"].get("Mid", []) if not awper or awper.lower() not in pk.lower()]
    if mid_peeks:
        lines.append("* Early Mid rifle aggression (`<=22s`):")
        for pk in mid_peeks[:4]:
            lines.append(f"  * {pk}")

    lines.extend(["", "*Pistol Rounds (CT)*", ""])
    if ct["ct_pistols"]:
        for p in ct["ct_pistols"]:
            lines.append(f"* **R{p['round']} (`{p['demo'][:18]}`)** — **{p['result']}** | `+8s` `{p['fmt_8s']}` -> `+15s` `{p['fmt_15s']}` ({p['pos_15s']})")
    else:
        lines.append("* No CT pistol rounds recorded.")

    lines.extend(["", "*Ideas/Game Plan (OUR T SIDE)*", ""])
    if eco_fmts:
        lines.append("* Exploit their CT eco/force stacks (`" + ", ".join(k for k, _ in eco_fmts.most_common(2)) + "`) by defaulting/clearing the stacked lane before committing.")
    if mid_peeks or ct["ct_early_peeks"].get("A") or ct["ct_early_peeks"].get("B"):
        lines.append("* Set early anti-aggression traps/trade setups (`1:44–1:35`) for their frequent `<=22s` CT peeks.")
    lines.append("* Target solo-anchored lanes away from their primary CT formation and deny the AWPer's opening angle with early smoke/flash.")

    # ---------------- T SIDE ----------------
    lines.extend(["", "---", "", "**T positions**"])
    for player, spots in sorted(tt["t_gun_player_defaults"].items()):
        top_spot = spots[0][0] if spots else "Default"
        role_tag = f"AWPer / {top_spot}" if player == awper else top_spot
        lines.append(f"**{role_tag}:** {player}")

    n_tg = max(tt["t_gun_rounds"], 1)
    spread_pct = round((tt["t_gun_rounds"] - tt["t_grouped_early"]) / n_tg * 100, 1) if tt["t_gun_rounds"] else 0.0
    sync_pct = round(tt["t_sync_burst_count"] / n_tg * 100, 1) if tt["t_gun_rounds"] else 0.0
    lines.extend(["", "*Overall*", ""])
    lines.append(f"* **Style:** Spread Default at `+15s` `{spread_pct}%` | Sync `>=3`-Nade Execute Burst `{sync_pct}%` | Avg Bomb Plant `{tt['t_avg_plant_clock']}`")
    for r2 in tt["t_r2_after_pistol_loss"]:
        lines.append(f"* R{r2['round']} after T pistol loss (`{r2['demo'][:16]}`): `{r2['buy_type']}` (${r2['equip_val']}) in `{r2['fmt_15s']}` (Plant: `{r2['plant']}`) — {r2['result']}")
    for r2 in tt["t_r2_after_pistol_win"]:
        lines.append(f"* R{r2['round']} after T pistol win (`{r2['demo'][:16]}`): `{r2['buy_type']}` (${r2['equip_val']}) in `{r2['fmt_15s']}` (Plant: `{r2['plant']}`) — {r2['result']}")
    t_eco_fmts = Counter(f"{e['buy_type']} `{e['fmt_15s']}`" for e in tt["t_eco_force_rounds"])
    t_eco_plants = Counter(e["plant"] for e in tt["t_eco_force_rounds"] if e["plant"] != "-")
    if t_eco_fmts:
        lines.append("* T eco/force tendencies: " + ", ".join(f"{k} ({v}x)" for k, v in t_eco_fmts.most_common(4)) + (f" — Eco/force plants: {dict(t_eco_plants)}" if t_eco_plants else ""))

    lines.extend(["", "*A site*", ""])
    lines.append(f"* Full-buy A plants: `{tt['t_gun_plants'].get('A', 0)}` (vs. B: `{tt['t_gun_plants'].get('B', 0)}`)")
    for p, spots in sorted(tt["t_gun_player_defaults"].items()):
        if tt["t_gun_player_primary_lane"].get(p) == "A":
            lines.append(f"* **{p}** defaults: " + ", ".join(f"{s} ({c}x)" for s, c in spots))
    a_sm = tt["t_early_smokes"].get("A", []) + tt["t_early_smokes"].get("Mid", [])
    a_ml = tt["t_early_molos"].get("A", []) + tt["t_early_molos"].get("Mid", [])
    if a_sm:
        lines.append("* Early A/Mid smokes (`<=25s`): " + ", ".join(f"{s} ({c}x)" for s, c in a_sm[:4]))
    if a_ml:
        lines.append("* Early A/Mid mollies (`<=25s`): " + ", ".join(f"{s} ({c}x)" for s, c in a_ml[:4]))

    lines.extend(["", "*B site*", ""])
    lines.append(f"* Full-buy B plants: `{tt['t_gun_plants'].get('B', 0)}` (vs. A: `{tt['t_gun_plants'].get('A', 0)}`)")
    for p, spots in sorted(tt["t_gun_player_defaults"].items()):
        if tt["t_gun_player_primary_lane"].get(p) in ("B", "Ramp/B"):
            lines.append(f"* **{p}** defaults: " + ", ".join(f"{s} ({c}x)" for s, c in spots))
    b_sm = tt["t_early_smokes"].get("B", []) + tt["t_early_smokes"].get("Ramp/B", [])
    b_ml = tt["t_early_molos"].get("B", []) + tt["t_early_molos"].get("Ramp/B", [])
    if b_sm:
        lines.append("* Early B smokes (`<=25s`): " + ", ".join(f"{s} ({c}x)" for s, c in b_sm[:4]))
    if b_ml:
        lines.append("* Early B mollies (`<=25s`): " + ", ".join(f"{s} ({c}x)" for s, c in b_ml[:4]))

    lines.extend(["", "*Pistol Rounds (T)*", ""])
    if tt["t_pistols"]:
        for p in tt["t_pistols"]:
            nades = ", ".join(f"{k}:{v}" for k, v in p["early_nades"].items()) or "none"
            lines.append(f"* **R{p['round']} (`{p['demo'][:18]}`)** — **{p['result']}** (Plant: `{p['plant']}` | Nades: `{nades}`)")
            lines.append(f"  * `+8s`: `{p['fmt_8s']}` ({p['pos_8s']})")
            lines.append(f"  * `+15s`: `{p['fmt_15s']}` ({p['pos_15s']})")
            lines.append(f"  * `+22s`: `{p['fmt_22s']}` ({p['pos_22s']})")
    else:
        lines.append("* No T pistol rounds recorded.")

    lines.extend(["", "*Ideas/Game Plan (OUR CT SIDE)*", ""])
    if tt["t_pistols"]:
        top_p_fmt = Counter(p["fmt_15s"] for p in tt["t_pistols"]).most_common(1)[0][0]
        lines.append(f"* **Pistol counter:** Their T pistol starts `{top_p_fmt}` — weight your CT pistol setup toward that lane.")
    if sync_pct >= 65.0:
        lines.append(f"* **Save counter-utility for the execute:** They throw a synchronized `>=3`-nade burst in `{sync_pct}%` of gun rounds (avg plant `{tt['t_avg_plant_clock']}`). Don't burn smokes/mollies early.")
    if t_eco_plants:
        top_eco_site = t_eco_plants.most_common(1)[0][0]
        lines.append(f"* **Anti-eco / anti-force:** Their low-buy bomb plants favored **{top_eco_site}** (`{dict(t_eco_plants)}`) — keep anti-rush utility ready there.")

    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="On-request per-map CS2 anti-strat generator (CT & T pistols, R2/force, gun rounds).")
    parser.add_argument("--map", required=True, help="Target map (e.g. cache, de_cache, mirage)")
    parser.add_argument("--faceit-json", help="Path to team's faceit_scout.json")
    parser.add_argument("--team", help="Team name or player nickname (if no --faceit-json)")
    parser.add_argument("--team-dir", help="Team folder (default: <SCOUTING_ROOT>/<team>)")
    parser.add_argument("inputs", nargs="*", help="Optional demo files/folders")
    args = parser.parse_args()

    target_map = _normalize_map(args.map)
    players_hint: list[str] = []
    team_hint = args.team
    team_folder: Path | None = Path(args.team_dir) if args.team_dir else None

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
        cfg.UNPACKED_DEMOS_DIR = team_folder / "demos" / "unpacked"
        cfg.UNPACKED_DEMOS_DIR.mkdir(parents=True, exist_ok=True)

    inputs = args.inputs or ([str(team_folder / "demos")] if team_folder else [])
    dem_paths = discover_and_unpack_demos(inputs)
    if not dem_paths:
        print("No valid demo files found.", file=sys.stderr)
        sys.exit(1)

    bundles = []
    for dp in dem_paths:
        try:
            b = load_demo_bundle(dp)
            if b["map_name"].lower() == target_map:
                bundles.append(b)
        except Exception as exc:
            print(f"[WARN] Failed to parse {dp}: {exc}")

    if not bundles:
        print(f"No demos found for map {target_map}.", file=sys.stderr)
        sys.exit(1)

    rosters = detect_target_rosters(bundles, team_hint=team_hint, players_hint=players_hint)
    t_label, sids = rosters[0]
    data = build_map_antistrat(t_label, sids, target_map, bundles)
    md_text = format_antistrat_markdown(data)

    out_base = team_folder if team_folder is not None else cfg.REPORTS_DIR
    out_base.mkdir(parents=True, exist_ok=True)
    md_path = out_base / f"antistrat_{target_map}.md"
    json_path = out_base / f"antistrat_{target_map}.json"
    md_path.write_text(md_text, encoding="utf-8")
    json_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    radars_dir = out_base / "radars"
    map_radars = sorted(radars_dir.glob(f"*{target_map}_radar.png")) if radars_dir.is_dir() else []
    docx_path = markdown_to_docx(md_path, embed_radars=map_radars)

    print(md_text)
    print(f"\nSaved Anti-Strat -> {md_path}")
    print(f"Saved Rich Doc   -> {docx_path}")


if __name__ == "__main__":
    main()
