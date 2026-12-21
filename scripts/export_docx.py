from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.rich_export import markdown_to_docx


def main() -> None:
    parser = argparse.ArgumentParser(description="Convert CS2 scouting & anti-strat Markdown files into styled .docx rich-text documents.")
    parser.add_argument("target", help="A .md file or a team scouting folder (converts all .md reports inside)")
    args = parser.parse_args()

    target = Path(args.target)
    if target.is_file():
        out = markdown_to_docx(target)
        print(f"Created -> {out}")
        return

    if not target.is_dir():
        print(f"Not found: {target}", file=sys.stderr)
        sys.exit(1)

    radars_dir = target / "radars"
    all_radars = sorted(radars_dir.glob("*_radar.png")) if radars_dir.is_dir() else []

    for md_file in sorted(target.glob("*.md")):
        embed = None
        if md_file.name.startswith("antistrat_de_"):
            map_key = md_file.stem.replace("antistrat_", "")
            embed = [r for r in all_radars if map_key in r.name]
        elif md_file.name in ("scouting_report.md", "demo_analysis.md"):
            embed = all_radars
        out = markdown_to_docx(md_file, embed_radars=embed)
        print(f"Created -> {out}")


if __name__ == "__main__":
    main()
