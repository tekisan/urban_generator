#!/usr/bin/env python
"""CityDreamer-style simplified random GIS patch sampler.

This script samples simplified CityDreamer-style GIS patches:
- random lower-left patch coordinates;
- fixed square patches, 256m x 256m by default;
- all input layers are clipped by the same patch geometry;
- the current valid-patch rule is buildings_count >= 5;
- building completeness is not checked;
- administrative boundary filtering is not used;
- the structure is ready to extend to multiple layers such as roads, water,
  and parks.
"""

from __future__ import annotations

import argparse
import csv
import random
import shutil
import sys
from pathlib import Path

try:
    import geopandas as gpd
    from shapely.geometry import box
except ImportError as exc:  # pragma: no cover - exercised before runtime use
    raise SystemExit(
        "Missing dependency. Install GeoPandas first, for example: "
        "python -m pip install geopandas"
    ) from exc


EXPECTED_EPSG = 6677
DEFAULT_PATCH_SIZE = 256.0


def parse_layers(layer_args: list[str]) -> dict[str, Path]:
    """Parse layer arguments in name=path format."""
    layer_map: dict[str, Path] = {}

    for item in layer_args:
        if "=" not in item:
            raise ValueError(f"Invalid layer argument '{item}'. Expected name=path.")

        name, raw_path = item.split("=", 1)
        name = name.strip()
        raw_path = raw_path.strip()

        if not name:
            raise ValueError(f"Invalid layer argument '{item}'. Layer name is empty.")
        if not raw_path:
            raise ValueError(f"Invalid layer argument '{item}'. Layer path is empty.")
        if name in layer_map:
            raise ValueError(f"Duplicate layer name: {name}")

        layer_map[name] = Path(raw_path)

    return layer_map


def read_layers(layer_map: dict[str, Path]) -> dict[str, gpd.GeoDataFrame]:
    """Read all layers as GeoDataFrames, checking files and CRS."""
    layers: dict[str, gpd.GeoDataFrame] = {}

    for name, path in layer_map.items():
        if not path.exists():
            raise FileNotFoundError(f"Layer file does not exist for '{name}': {path}")
        if not path.is_file():
            raise FileNotFoundError(f"Layer path is not a file for '{name}': {path}")

        gdf = gpd.read_file(path)
        if gdf.crs is None:
            raise ValueError(f"Layer '{name}' has no CRS. Expected EPSG:{EXPECTED_EPSG}.")
        if gdf.crs.to_epsg() != EXPECTED_EPSG:
            raise ValueError(
                f"Layer '{name}' CRS is {gdf.crs!s}. Expected EPSG:{EXPECTED_EPSG}."
            )
        if name != "buildings" and gdf.empty:
            print(f"Warning: layer '{name}' is empty and will be clipped as empty.", file=sys.stderr)

        layers[name] = gdf

    return layers


def validate_inputs(layers: dict[str, gpd.GeoDataFrame], patch_size: float) -> None:
    """Validate buildings layer, CRS, and sampling bounds."""
    if "buildings" not in layers:
        raise ValueError("Missing required layer: buildings")
    if patch_size <= 0:
        raise ValueError(f"patch_size must be positive, got {patch_size}")

    buildings = layers["buildings"]
    if buildings.empty:
        raise ValueError("Buildings layer is empty.")
    if buildings.crs is None or buildings.crs.to_epsg() != EXPECTED_EPSG:
        raise ValueError(f"Buildings layer CRS must be EPSG:{EXPECTED_EPSG}.")

    minx, miny, maxx, maxy = buildings.total_bounds
    width = maxx - minx
    height = maxy - miny

    if width < patch_size or height < patch_size:
        raise ValueError(
            "Buildings total_bounds are smaller than patch_size: "
            f"width={width:.3f}, height={height:.3f}, patch_size={patch_size:.3f}"
        )


def make_patch(x: float, y: float, patch_size: float):
    """Create a square patch polygon from lower-left coordinate."""
    return box(x, y, x + patch_size, y + patch_size)


def clip_layer_to_patch(gdf: gpd.GeoDataFrame, patch_geom) -> gpd.GeoDataFrame:
    """Clip one GeoDataFrame to a patch, using spatial index before intersection."""
    if gdf.empty:
        return gdf.iloc[0:0].copy()

    candidate_index = gdf.sindex.query(patch_geom)
    if len(candidate_index) == 0:
        return gdf.iloc[0:0].copy()

    candidates = gdf.iloc[candidate_index].copy()
    candidates = candidates[candidates.geometry.notna()]
    if candidates.empty:
        return candidates

    intersects_mask = candidates.geometry.intersects(patch_geom)
    candidates = candidates[intersects_mask].copy()
    if candidates.empty:
        return candidates

    clipped_geometries = candidates.geometry.intersection(patch_geom)
    non_empty_mask = clipped_geometries.notna() & ~clipped_geometries.is_empty
    clipped = candidates.loc[non_empty_mask].copy()
    clipped.geometry = clipped_geometries.loc[non_empty_mask]

    return clipped.reset_index(drop=True)


def save_patch(
    output_dir: Path,
    patch_id: str,
    patch_geom,
    clipped_layers: dict[str, gpd.GeoDataFrame],
    crs,
) -> None:
    """Save patch boundary and each clipped layer GeoJSON."""
    patch_dir = output_dir / "patches" / patch_id
    patch_dir.mkdir(parents=True, exist_ok=False)

    boundary = gpd.GeoDataFrame({"patch_id": [patch_id]}, geometry=[patch_geom], crs=crs)
    boundary.to_file(patch_dir / "patch_boundary.geojson", driver="GeoJSON", index=False)

    for layer_name, clipped in clipped_layers.items():
        clipped.to_file(patch_dir / f"{layer_name}.geojson", driver="GeoJSON", index=False)


def prepare_output_dir(output_dir: Path, overwrite: bool) -> None:
    """Create output folders and guard against stale patch directories."""
    patches_dir = output_dir / "patches"
    output_dir.mkdir(parents=True, exist_ok=True)
    patches_dir.mkdir(parents=True, exist_ok=True)

    existing_patch_dirs = sorted(path for path in patches_dir.glob("patch_*") if path.is_dir())
    if existing_patch_dirs and not overwrite:
        raise FileExistsError(
            f"Found {len(existing_patch_dirs)} existing patch directories in {patches_dir}. "
            "Remove them first or rerun with --overwrite."
        )

    if overwrite:
        for patch_dir in existing_patch_dirs:
            shutil.rmtree(patch_dir)


def write_metadata(output_dir: Path, rows: list[dict[str, object]], layer_names: list[str]) -> None:
    """Write metadata.csv with stable base fields plus per-layer counts."""
    base_fields = [
        "patch_id",
        "minx",
        "miny",
        "maxx",
        "maxy",
        "center_x",
        "center_y",
        "patch_size",
        "attempt_index",
        "total_feature_count",
        "buildings_count",
    ]
    layer_count_fields = [
        f"{layer_name}_count" for layer_name in layer_names if layer_name != "buildings"
    ]
    fieldnames = base_fields + layer_count_fields

    with (output_dir / "metadata.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def sample_random_patches(
    layers: dict[str, gpd.GeoDataFrame],
    output_dir: Path,
    patch_size: float,
    max_patches: int,
    min_buildings: int,
    seed: int | None,
    max_attempts: int,
    overwrite: bool = False,
) -> list[dict[str, object]]:
    """Main random sampling loop."""
    validate_inputs(layers, patch_size)

    if max_patches <= 0:
        raise ValueError(f"max_patches must be positive, got {max_patches}")
    if min_buildings < 0:
        raise ValueError(f"min_buildings must be non-negative, got {min_buildings}")
    if max_attempts <= 0:
        raise ValueError(f"max_attempts must be positive, got {max_attempts}")

    prepare_output_dir(output_dir, overwrite)

    rng = random.Random(seed)
    buildings = layers["buildings"]
    crs = buildings.crs
    minx, miny, maxx, maxy = buildings.total_bounds
    layer_names = list(layers.keys())
    metadata_rows: list[dict[str, object]] = []

    for attempt_index in range(max_attempts):
        if len(metadata_rows) >= max_patches:
            break

        x = rng.uniform(minx, maxx - patch_size)
        y = rng.uniform(miny, maxy - patch_size)
        patch_geom = make_patch(x, y, patch_size)

        clipped_layers = {
            layer_name: clip_layer_to_patch(gdf, patch_geom) for layer_name, gdf in layers.items()
        }
        layer_counts = {
            layer_name: int(len(clipped)) for layer_name, clipped in clipped_layers.items()
        }
        buildings_count = layer_counts.get("buildings", 0)
        if buildings_count < min_buildings:
            continue

        patch_id = f"patch_{len(metadata_rows):06d}"
        save_patch(output_dir, patch_id, patch_geom, clipped_layers, crs)

        patch_minx, patch_miny, patch_maxx, patch_maxy = patch_geom.bounds
        total_feature_count = sum(layer_counts.values())
        row: dict[str, object] = {
            "patch_id": patch_id,
            "minx": patch_minx,
            "miny": patch_miny,
            "maxx": patch_maxx,
            "maxy": patch_maxy,
            "center_x": (patch_minx + patch_maxx) / 2,
            "center_y": (patch_miny + patch_maxy) / 2,
            "patch_size": patch_size,
            "attempt_index": attempt_index,
            "total_feature_count": total_feature_count,
            "buildings_count": buildings_count,
        }
        for layer_name in layer_names:
            if layer_name != "buildings":
                row[f"{layer_name}_count"] = layer_counts[layer_name]
        metadata_rows.append(row)

    write_metadata(output_dir, metadata_rows, layer_names)

    if len(metadata_rows) < max_patches:
        print(
            "Warning: reached max_attempts before collecting requested patches: "
            f"saved={len(metadata_rows)}, requested={max_patches}, attempts={max_attempts}",
            file=sys.stderr,
        )

    print(
        f"Saved {len(metadata_rows)} valid patches to {output_dir} "
        f"after up to {max_attempts} attempts."
    )
    return metadata_rows


def positive_int(value: str) -> int:
    """Argparse converter for positive integers."""
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("value must be positive")
    return parsed


def non_negative_int(value: str) -> int:
    """Argparse converter for non-negative integers."""
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("value must be non-negative")
    return parsed


def positive_float(value: str) -> float:
    """Argparse converter for positive floats."""
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("value must be positive")
    return parsed


def main() -> None:
    """Parse arguments and run random patch sampling."""
    parser = argparse.ArgumentParser(
        description="Randomly sample fixed-size GIS patches from EPSG:6677 layers."
    )
    parser.add_argument(
        "--layers",
        nargs="+",
        required=True,
        help="Input layers in name=path format, e.g. buildings=data/buildings.geojson",
    )
    parser.add_argument(
        "--output-dir",
        required=True,
        type=Path,
        help="Output patch dataset directory.",
    )
    parser.add_argument(
        "--patch-size",
        type=positive_float,
        default=DEFAULT_PATCH_SIZE,
        help="Square patch side length in meters. Default: 256.",
    )
    parser.add_argument(
        "--max-patches",
        type=positive_int,
        required=True,
        help="Maximum number of valid patches to save.",
    )
    parser.add_argument(
        "--min-buildings",
        type=non_negative_int,
        default=5,
        help="Minimum clipped building feature count for a valid patch. Default: 5.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Random seed for reproducible sampling.",
    )
    parser.add_argument(
        "--max-attempts",
        type=positive_int,
        required=True,
        help="Maximum random sampling attempts.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Remove existing patch_* directories under output-dir/patches before sampling.",
    )
    args = parser.parse_args()

    try:
        layer_map = parse_layers(args.layers)
        layers = read_layers(layer_map)
        sample_random_patches(
            layers=layers,
            output_dir=args.output_dir,
            patch_size=args.patch_size,
            max_patches=args.max_patches,
            min_buildings=args.min_buildings,
            seed=args.seed,
            max_attempts=args.max_attempts,
            overwrite=args.overwrite,
        )
    except Exception as exc:
        raise SystemExit(f"Error: {exc}") from exc


if __name__ == "__main__":
    main()
