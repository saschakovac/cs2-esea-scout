from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import src.config  # noqa: F401 - sets AWPY_DATA_DIR and MPLCONFIGDIR

import awpy.data


def main() -> None:
    awpy.data.AWPY_DATA_DIR = src.config.AWPY_CACHE_DIR
    tag = awpy.data.latest_version()
    print(f"Downloading awpy-data release {tag} to {src.config.AWPY_CACHE_DIR}...")
    awpy.data.manifest(int(tag) if tag.isdigit() else None)
    awpy.data.map_data(int(tag) if tag.isdigit() else None)
    awpy.data.callouts_path(int(tag) if tag.isdigit() else None)
    # Download radar images and nav meshes (skip heavy 3D collision geometry archives)
    awpy.data._ensure_zip(tag, "radar")
    awpy.data._ensure_zip(tag, "nav")
    maps = awpy.data.available_maps()
    print(f"Cached assets for maps: {maps}")


if __name__ == "__main__":
    main()
