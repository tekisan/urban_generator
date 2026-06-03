#!/usr/bin/env python
"""Run all Setagaya morphology layer extractors."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
TOOLS = Path(__file__).resolve().parent
DEFAULT_BUILDINGS = Path("data/processed/setagaya_2023_lod0_buildings.geojson")
DEFAULT_ROADS = Path("data/processed/setagaya_2023_roads.geojson")
DEFAULT_TERRAIN = Path("data/processed/setagaya_2023_terrain.geojson")
DEFAULT_STATS = Path("data/processed/setagaya_2023_morphology_layers_stats.json")


def run_command(cmd: list[str], cwd: Path) -> None:
    subprocess.run(cmd, cwd=str(cwd), check=True)


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract building, road, and terrain layers.")
    parser.add_argument("--input", required=True, help="Path to PLATEAU zip or extracted directory.")
    parser.add_argument("--target-crs", default="EPSG:4326")
    parser.add_argument("--limit", type=int, help="Debug limit passed to each extractor.")
    parser.add_argument("--terrain-mode", choices=("envelope", "hull"), default="envelope")
    parser.add_argument("--skip-existing-buildings", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--stats-output", default=str(DEFAULT_STATS))
    args = parser.parse_args(argv)

    started = time.perf_counter()
    processed = ROOT / "data" / "processed"
    processed.mkdir(parents=True, exist_ok=True)

    outputs = {
        "buildings": ROOT / DEFAULT_BUILDINGS,
        "roads": ROOT / DEFAULT_ROADS,
        "terrain": ROOT / DEFAULT_TERRAIN,
    }
    stats_outputs = {
        "buildings": ROOT / "data/processed/setagaya_2023_lod0_buildings_stats.json",
        "roads": ROOT / "data/processed/setagaya_2023_roads_stats.json",
        "terrain": ROOT / "data/processed/setagaya_2023_terrain_stats.json",
    }

    common = ["--input", args.input, "--target-crs", args.target_crs]
    if args.limit is not None:
        common.extend(["--limit", str(args.limit)])
    if args.verbose:
        common.append("--verbose")

    if not (args.skip_existing_buildings and outputs["buildings"].exists()):
        run_command(
            [
                sys.executable,
                str(TOOLS / "extract_setagaya_lod0_to_geojson.py"),
                *common,
                "--output",
                str(outputs["buildings"]),
                "--stats-output",
                str(stats_outputs["buildings"]),
            ],
            ROOT,
        )

    run_command(
        [
            sys.executable,
            str(TOOLS / "extract_setagaya_roads_to_geojson.py"),
            *common,
            "--output",
            str(outputs["roads"]),
            "--stats-output",
            str(stats_outputs["roads"]),
        ],
        ROOT,
    )
    terrain_common = common.copy()
    run_command(
        [
            sys.executable,
            str(TOOLS / "extract_setagaya_terrain_to_geojson.py"),
            *terrain_common,
            "--mode",
            args.terrain_mode,
            "--output",
            str(outputs["terrain"]),
            "--stats-output",
            str(stats_outputs["terrain"]),
        ],
        ROOT,
    )

    summary = {
        "runtime_seconds": round(time.perf_counter() - started, 3),
        "target_crs": args.target_crs,
        "terrain_mode": args.terrain_mode,
        "outputs": {k: str(v) for k, v in outputs.items()},
        "stats_outputs": {k: str(v) for k, v in stats_outputs.items()},
        "layer_stats": {k: read_json(v) for k, v in stats_outputs.items()},
    }
    stats_path = ROOT / args.stats_output
    stats_path.parent.mkdir(parents=True, exist_ok=True)
    stats_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
