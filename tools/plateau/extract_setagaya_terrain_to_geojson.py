#!/usr/bin/env python
"""Extract PLATEAU relief/terrain boundaries to 2D GeoJSON."""

from __future__ import annotations

import argparse
import json
import sys
import time
import zipfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET

try:
    from pyproj import CRS
    from shapely.geometry import MultiPoint, MultiPolygon, Polygon, mapping
except ImportError as exc:  # pragma: no cover
    raise SystemExit(
        "Missing dependency. Install project requirements first: "
        "python -m pip install -r requirements.txt"
    ) from exc

from extract_setagaya_lod0_to_geojson import (
    GML_ID,
    CityGmlSource,
    dedupe_and_close,
    estimate_area_m2,
    first_srs_name,
    is_citygml_candidate,
    local_name,
    make_coord_transformer,
    normalize_geometry,
    open_source,
    parse_crs_name,
    parse_polygon,
    parse_ring,
    update_bounds,
)


DEFAULT_OUTPUT = Path("data/processed/setagaya_2023_terrain.geojson")
DEFAULT_STATS = Path("data/processed/setagaya_2023_terrain_stats.json")


def is_terrain_candidate(name: str) -> bool:
    lower = name.replace("\\", "/").lower()
    if lower.startswith(("codelists/", "schemas/", "metadata/", "specification/")):
        return False
    if not is_citygml_candidate(lower):
        return False
    return (
        "/udx/dem/" in lower
        or "_dem_" in lower
        or "relief" in lower
        or "terrain" in lower
        or "tin" in lower
    )


def discover_sources(input_path: Path) -> tuple[list[CityGmlSource], int, int]:
    scanned = 0
    citygml_found = 0
    sources: list[CityGmlSource] = []
    if input_path.is_file() and input_path.suffix.lower() == ".zip":
        with zipfile.ZipFile(input_path) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                scanned += 1
                if is_citygml_candidate(info.filename):
                    citygml_found += 1
                if is_terrain_candidate(info.filename):
                    sources.append(CityGmlSource(info.filename, info.filename, None))
        return sources, scanned, citygml_found
    if input_path.is_dir():
        for path in input_path.rglob("*"):
            if not path.is_file():
                continue
            scanned += 1
            rel = path.relative_to(input_path).as_posix()
            if is_citygml_candidate(rel):
                citygml_found += 1
            if is_terrain_candidate(rel):
                sources.append(CityGmlSource(rel, None, path))
        return sources, scanned, citygml_found
    raise FileNotFoundError(f"Input must be a zip file or directory: {input_path}")


def parse_pos_values(text: str, dimension: int = 3):
    vals = [float(part) for part in text.split()]
    if len(vals) % dimension != 0:
        dimension = 3 if len(vals) % 3 == 0 else 2
    coords = []
    for i in range(0, len(vals), dimension):
        chunk = vals[i : i + dimension]
        if len(chunk) >= 2:
            coords.append((chunk[0], chunk[1], chunk[2] if len(chunk) > 2 else None))
    return coords


def envelope_feature(
    input_path: Path,
    source: CityGmlSource,
    target_crs: CRS,
):
    raw_crs = None
    lower = None
    upper = None
    gml_id = None
    with open_source(input_path, source) as fh:
        for event, elem in ET.iterparse(fh, events=("start", "end")):
            name = local_name(elem.tag)
            if event == "start":
                if raw_crs is None and elem.attrib.get("srsName"):
                    raw_crs = elem.attrib.get("srsName")
                if gml_id is None and name == "ReliefFeature":
                    gml_id = elem.attrib.get(GML_ID) or elem.attrib.get("id")
            elif name == "lowerCorner" and elem.text:
                lower = parse_pos_values(elem.text, int(elem.attrib.get("srsDimension") or 3))[0]
            elif name == "upperCorner" and elem.text:
                upper = parse_pos_values(elem.text, int(elem.attrib.get("srsDimension") or 3))[0]
            if raw_crs and lower and upper and gml_id:
                break
    file_crs = parse_crs_name(raw_crs) if raw_crs else None
    convert, state = make_coord_transformer(file_crs, target_crs)
    if lower is None or upper is None:
        return None, raw_crs, "no_envelope", state
    p1 = convert(lower)
    p2 = convert(upper)
    minx, maxx = sorted([p1[0], p2[0]])
    miny, maxy = sorted([p1[1], p2[1]])
    geom = Polygon([(minx, miny), (maxx, miny), (maxx, maxy), (minx, maxy), (minx, miny)])
    props = {
        "gml_id": gml_id,
        "source_file": source.display_name,
        "geometry_source": "boundedBy.Envelope",
        "area_m2": estimate_area_m2(geom),
        "centroid_lon": geom.centroid.x,
        "centroid_lat": geom.centroid.y,
    }
    return {"type": "Feature", "geometry": mapping(geom), "properties": props}, raw_crs, None, state


def detect_file_crs(path: Path, source: CityGmlSource) -> str | None:
    with open_source(path, source) as fh:
        for _event, elem in ET.iterparse(fh, events=("start",)):
            srs = elem.attrib.get("srsName")
            if srs:
                return srs
            if local_name(elem.tag) == "ReliefFeature":
                return None
    return None


def relief_to_hull(relief: ET.Element, file_crs: CRS | None, target_crs: CRS):
    geom_crs = parse_crs_name(first_srs_name(relief)) or file_crs
    convert, state = make_coord_transformer(geom_crs, target_crs)
    points = []
    polygons = []
    for node in relief.iter():
        name = local_name(node.tag)
        if name in {"Triangle", "PolygonPatch", "Polygon"}:
            poly = parse_polygon(node, convert)
            if poly is not None:
                polygons.append(poly)
                points.extend(list(poly.exterior.coords))
        elif name == "posList" and node.text:
            dimension = int(node.attrib.get("srsDimension") or 3)
            points.extend(convert(coord) for coord in parse_pos_values(node.text, dimension))
    if not points and polygons:
        geom = normalize_geometry(polygons[0] if len(polygons) == 1 else MultiPolygon(polygons))
    elif points:
        geom = MultiPoint(points).convex_hull
    else:
        return None, state
    if geom is None or geom.is_empty or geom.geom_type not in {"Polygon", "MultiPolygon"}:
        return None, state
    return normalize_geometry(geom), state


def iter_relief_features(fh):
    for _event, elem in ET.iterparse(fh, events=("end",)):
        if local_name(elem.tag) == "ReliefFeature":
            yield elem
            elem.clear()


def run(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    input_path = Path(args.input)
    output_path = Path(args.output)
    stats_path = Path(args.stats_output)
    target_crs = CRS.from_user_input(args.target_crs)
    sources, scanned_files, citygml_files_found = discover_sources(input_path)

    features = []
    skips = Counter()
    geom_sources = Counter()
    geom_types = Counter()
    stats = {
        "scanned_files": scanned_files,
        "citygml_files_found": citygml_files_found,
        "terrain_files_used": 0,
        "relief_features_seen": 0,
        "features_written": 0,
        "terrain_mode": args.mode,
        "skipped_no_geometry": 0,
        "skipped_invalid_geometry": 0,
        "output_crs": target_crs.to_string(),
        "bounds": None,
        "geometry_source_counts": {},
        "geometry_type_counts": {},
        "runtime_seconds": 0.0,
        "detected_crs": {},
        "coordinate_transform_applied": False,
        "coordinate_order_adjusted": False,
    }

    for source in sources:
        if args.limit is not None and stats["features_written"] >= args.limit:
            break
        if args.verbose:
            print(f"Processing {source.display_name}", file=sys.stderr)
        used_file = False
        if args.mode == "envelope":
            feature, raw_crs, skip_reason, state = envelope_feature(input_path, source, target_crs)
            stats["detected_crs"][source.display_name] = raw_crs or None
            stats["relief_features_seen"] += 1
            stats["coordinate_transform_applied"] = (
                stats["coordinate_transform_applied"] or state["projected_transform"]
            )
            stats["coordinate_order_adjusted"] = (
                stats["coordinate_order_adjusted"] or state["axis_order_adjusted"]
            )
            if feature is None:
                skips[skip_reason or "no_geometry"] += 1
                continue
            features.append(feature)
            used_file = True
            stats["features_written"] += 1
            geom_sources[feature["properties"]["geometry_source"]] += 1
            geom_types[feature["geometry"]["type"]] += 1
            stats["bounds"] = update_bounds(stats["bounds"], feature["geometry"])
        else:
            raw_crs = detect_file_crs(input_path, source)
            stats["detected_crs"][source.display_name] = raw_crs or None
            file_crs = parse_crs_name(raw_crs) if raw_crs else None
            with open_source(input_path, source) as fh:
                for relief in iter_relief_features(fh):
                    stats["relief_features_seen"] += 1
                    geom, state = relief_to_hull(relief, file_crs, target_crs)
                    stats["coordinate_transform_applied"] = (
                        stats["coordinate_transform_applied"] or state["projected_transform"]
                    )
                    stats["coordinate_order_adjusted"] = (
                        stats["coordinate_order_adjusted"] or state["axis_order_adjusted"]
                    )
                    if geom is None:
                        skips["invalid_geometry"] += 1
                        continue
                    props = {
                        "gml_id": relief.attrib.get(GML_ID) or relief.attrib.get("id"),
                        "source_file": source.display_name,
                        "geometry_source": "TINRelief.convex_hull",
                        "area_m2": estimate_area_m2(geom),
                        "centroid_lon": geom.centroid.x,
                        "centroid_lat": geom.centroid.y,
                    }
                    feature = {"type": "Feature", "geometry": mapping(geom), "properties": props}
                    features.append(feature)
                    used_file = True
                    stats["features_written"] += 1
                    geom_sources[props["geometry_source"]] += 1
                    geom_types[feature["geometry"]["type"]] += 1
                    stats["bounds"] = update_bounds(stats["bounds"], feature["geometry"])
                    if args.limit is not None and stats["features_written"] >= args.limit:
                        break
        if used_file:
            stats["terrain_files_used"] += 1

    stats["skipped_no_geometry"] = skips["no_geometry"] + skips["no_envelope"]
    stats["skipped_invalid_geometry"] = skips["invalid_geometry"]
    stats["geometry_source_counts"] = dict(geom_sources)
    stats["geometry_type_counts"] = dict(geom_types)
    stats["runtime_seconds"] = round(time.perf_counter() - started, 3)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    stats_path.parent.mkdir(parents=True, exist_ok=True)
    output = {
        "type": "FeatureCollection",
        "name": output_path.stem,
        "crs": {"type": "name", "properties": {"name": target_crs.to_string()}},
        "features": features,
    }
    output_path.write_text(json.dumps(output, ensure_ascii=False), encoding="utf-8")
    stats_path.write_text(json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.verbose:
        print(json.dumps(stats, indent=2, ensure_ascii=False), file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Extract PLATEAU DEM/relief to 2D GeoJSON.")
    parser.add_argument("--input", required=True, help="Path to PLATEAU zip or extracted directory.")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="Output GeoJSON path.")
    parser.add_argument("--stats-output", default=str(DEFAULT_STATS), help="Output stats JSON path.")
    parser.add_argument("--target-crs", default="EPSG:4326", help="Output CRS. Default: EPSG:4326.")
    parser.add_argument("--limit", type=int, help="Stop after writing N features.")
    parser.add_argument(
        "--mode",
        choices=("envelope", "hull"),
        default="envelope",
        help="Terrain output mode. envelope is lightweight and default; hull parses ReliefFeature TIN vertices.",
    )
    parser.add_argument("--verbose", action="store_true", help="Print progress and stats.")
    return parser


def main(argv: list[str] | None = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
