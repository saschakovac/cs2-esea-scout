from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import src.config as cfg
import awpy
import awpy.data
import awpy.plot
import matplotlib
matplotlib.use("Agg")
import matplotlib.patches as mpatches
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np

from src.callout_atlas import get_atlas_lanes, get_atlas_poly_specs
from src.demo_analyzer import LANE_OVERRIDES, MapCalloutResolver, load_callout_config

ACTIVE_MAPS = [
    "de_ancient",
    "de_anubis",
    "de_cache",
    "de_dust2",
    "de_inferno",
    "de_mirage",
    "de_nuke",
]

LANE_COLORS = {
    "A": "#fbbf24",        # Amber
    "Mid": "#38bdf8",      # Sky Blue
    "Outside": "#38bdf8",  # Sky Blue (Nuke)
    "B": "#f472b6",        # Pink
    "Ramp/B": "#f472b6",   # Pink (Nuke)
    "Spawn": "#cbd5e1",    # Slate
    "Other": "#e2e8f0",    # Light Gray
}


def _callout_lane(map_name: str, raw_name: str, display_name: str, custom_lanes: dict[str, str]) -> str:
    if display_name in custom_lanes:
        return custom_lanes[display_name]
    atlas_lanes = get_atlas_lanes(map_name)
    if display_name in atlas_lanes:
        return atlas_lanes[display_name]
    if raw_name in atlas_lanes:
        return atlas_lanes[raw_name]
    if raw_name == "TSpawn" or (raw_name == "TRamp" and map_name != "de_mirage"):
        return "Spawn"
    table = LANE_OVERRIDES.get(map_name, {})
    return table.get(display_name) or table.get(raw_name, "Other")


def _sample_polygon_zones(
    map_name: str, lower: bool = False
) -> tuple[dict[str, tuple[float, float]], list[tuple[str, str, list[tuple[float, float]]]]]:
    """Return (walkable_dot_centers_px, visible_polygons) using NavMesh centroids."""
    awpy.data.AWPY_DATA_DIR = cfg.AWPY_CACHE_DIR
    mdata = awpy.data.map_data()[map_name]
    pos_x = float(mdata["pos_x"])
    pos_y = float(mdata["pos_y"])
    scale = float(mdata["scale"])

    cc = load_callout_config()
    aliases = (cc.get("aliases") or {}).get(map_name, {})
    resolver = MapCalloutResolver(map_name)

    nav_path = cfg.AWPY_CACHE_DIR / "2000952" / "navs" / f"{map_name}.nav"
    if not nav_path.is_file():
        nav_candidates = list(cfg.AWPY_CACHE_DIR.rglob(f"{map_name}.nav"))
        nav_path = nav_candidates[0] if nav_candidates else nav_path

    nav_pts_by_name: dict[str, list[tuple[float, float]]] = defaultdict(list)
    if nav_path.is_file():
        nm = awpy.NavMesh(nav_path)
        df = nm.areas
        for wx, wy, wz in zip(
            df["centroid_x"].to_numpy(),
            df["centroid_y"].to_numpy(),
            df["centroid_z"].to_numpy(),
        ):
            if map_name == "de_nuke":
                if lower and wz >= -495.0:
                    continue
                if (not lower) and wz < -495.0:
                    continue
            name = resolver.place(float(wx), float(wy), float(wz))
            if name and name != "Unknown":
                px = (float(wx) - pos_x) / scale
                py = (pos_y - float(wy)) / scale
                nav_pts_by_name[name].append((px, py))

    visible_polys: list[tuple[str, str, list[tuple[float, float]]]] = []
    for raw_name, lane, zr, poly in get_atlas_poly_specs(map_name):
        if map_name == "de_nuke" and zr is not None:
            if lower and zr[0] >= -495.0:
                continue
            if (not lower) and zr[1] < -495.0:
                continue
        disp = aliases.get(raw_name, raw_name)
        if disp in nav_pts_by_name:
            visible_polys.append((raw_name, disp, poly))

    centers: dict[str, tuple[float, float]] = {}
    for name, pts in nav_pts_by_name.items():
        arr = np.asarray(pts, dtype=np.float64)
        med = np.median(arr, axis=0)
        dists = np.sum((arr - med) ** 2, axis=1)
        best = arr[int(np.argmin(dists))]
        centers[name] = (float(best[0]), float(best[1]))

    return centers, visible_polys


def _place_labels_cleanly(
    items: list[tuple[str, float, float, str]],
    xlim: tuple[float, float],
    ylim: tuple[float, float],
) -> list[tuple[str, float, float, float, float, str]]:
    """Greedy spiral nudge so labels never collide, keeping each label close to its dot."""
    placed_boxes: list[tuple[float, float, float, float]] = []
    results: list[tuple[str, float, float, float, float, str]] = []

    min_x, max_x = min(xlim), max(xlim)
    min_y, max_y = min(ylim), max(ylim)

    offsets: list[tuple[float, float]] = [(0.0, -7.0), (0.0, 9.0)]
    for r in (16.0, 26.0, 38.0, 52.0, 68.0):
        for ang in np.linspace(0, 2 * np.pi, 12, endpoint=False):
            offsets.append((float(r * np.cos(ang)), float(r * np.sin(ang) * 0.65)))

    for name, cx, cy, col in items:
        half_w = max(20.0, len(name) * 3.35)
        half_h = 8.5
        chosen_x, chosen_y = cx, cy - 7.0
        for dx, dy in offsets:
            tx = min(max(cx + dx, min_x + half_w + 4), max_x - half_w - 4)
            ty = min(max(cy + dy, min_y + half_h + 4), max_y - half_h - 4)
            cand = (tx - half_w, ty - half_h, tx + half_w, ty + half_h)
            if not any(
                not (cand[2] < b[0] or cand[0] > b[2] or cand[3] < b[1] or cand[1] > b[3])
                for b in placed_boxes
            ):
                chosen_x, chosen_y = tx, ty
                placed_boxes.append(cand)
                break
        else:
            placed_boxes.append(
                (chosen_x - half_w, chosen_y - half_h, chosen_x + half_w, chosen_y + half_h)
            )
        results.append((name, cx, cy, chosen_x, chosen_y, col))
    return results


def render_callout_map(map_name: str, out_dir: Path, *, lower: bool = False) -> Path:
    centers, visible_polys = _sample_polygon_zones(map_name, lower=lower)
    fig, ax = plt.subplots(figsize=(11.5, 11.5), dpi=200)
    fig.patch.set_facecolor("#0f1419")
    awpy.plot.radar(map_name, lower=lower, ax=ax)

    if map_name == "de_nuke":
        if lower:
            xlim, ylim = (465.0, 795.0), (805.0, 255.0)
        else:
            xlim, ylim = (40.0, 980.0), (815.0, 245.0)
        ax.set_xlim(*xlim)
        ax.set_ylim(*ylim)
    else:
        xlim, ylim = (0.0, 1024.0), (1024.0, 0.0)

    pretty = map_name.replace("de_", "").capitalize() + (" (Lower)" if lower else "")
    ax.set_title(
        f"CS2 Scouting Callouts — {pretty} ({len(centers)} NA competitive zones)\n"
        f"Amber = A Lane | Blue = Mid/Outside | Pink = B/Ramp | Gray = Spawn",
        color="white",
        fontsize=13,
        fontweight="bold",
        pad=10,
    )

    cc = load_callout_config()
    aliases = (cc.get("aliases") or {}).get(map_name, {})
    custom_lanes = (cc.get("lane_overrides") or {}).get(map_name, {})

    for raw_name, disp, poly in visible_polys:
        lane = _callout_lane(map_name, raw_name, disp, custom_lanes)
        col = LANE_COLORS.get(lane, "#e2e8f0")
        patch_fill = mpatches.Polygon(
            poly,
            closed=True,
            facecolor=col,
            edgecolor="none",
            alpha=0.11,
            zorder=2,
        )
        patch_edge = mpatches.Polygon(
            poly,
            closed=True,
            facecolor="none",
            edgecolor=col,
            alpha=0.58,
            linewidth=1.0,
            zorder=3,
        )
        ax.add_patch(patch_fill)
        ax.add_patch(patch_edge)

    items: list[tuple[str, float, float, str]] = []
    for raw_name, (cx, cy) in sorted(centers.items(), key=lambda kv: (kv[1][1], kv[1][0])):
        disp = aliases.get(raw_name, raw_name)
        lane = _callout_lane(map_name, raw_name, disp, custom_lanes)
        col = LANE_COLORS.get(lane, "#e2e8f0")
        items.append((disp, cx, cy, col))

    placed = _place_labels_cleanly(items, xlim, ylim)
    outline = [pe.withStroke(linewidth=2.8, foreground="black")]
    font_sz = 7.6 if map_name != "de_nuke" or not lower else 8.8

    for name, cx, cy, tx, ty, col in placed:
        ax.scatter([cx], [cy], s=14, color=col, edgecolors="black", linewidths=0.7, zorder=5)
        dist = float(np.hypot(tx - cx, ty - cy))
        if dist > 11.0:
            ax.plot([cx, tx], [cy, ty], color=col, linewidth=0.75, alpha=0.75, zorder=4)
        ax.text(
            tx,
            ty,
            name,
            color=col,
            fontsize=font_sz,
            fontweight="bold",
            ha="center",
            va="center",
            path_effects=outline,
            zorder=6,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = "_lower" if lower else ""
    dest = out_dir / f"{map_name}{suffix}_callouts.png"
    fig.savefig(dest, facecolor=fig.get_facecolor(), bbox_inches="tight")
    plt.close(fig)
    return dest


def main() -> None:
    out_dir = cfg.SCOUTING_ROOT / "_callout_maps"
    for m in ACTIVE_MAPS:
        p = render_callout_map(m, out_dir, lower=False)
        print(f"Exported -> {p}")
        if m == "de_nuke":
            p_low = render_callout_map(m, out_dir, lower=True)
            print(f"Exported -> {p_low}")


if __name__ == "__main__":
    main()
