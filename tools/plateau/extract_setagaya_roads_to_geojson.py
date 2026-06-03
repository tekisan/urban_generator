#!/usr/bin/env python
"""Extract PLATEAU transportation road geometries to 2D GeoJSON."""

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
    from pyproj import CRS, Geod
    from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon, mapping, shape
    from shapely.validation import make_valid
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
    text_of_first,
    update_bounds,
)


DEFAULT_OUTPUT = Path("data/processed/setagaya_2023_roads.geojson")
DEFAULT_STATS = Path("data/processed/setagaya_2023_roads_stats.json")
TARGET_NAMES = {"Road", "TrafficArea", "AuxiliaryTrafficArea"}


def is_road_candidate(name: str) -> bool:
    lower = name.replace("\\", "/").lower()
    if lower.startswith(("codelists/", "schemas/", "metadata/", "specification/")):
        return False
    if not is_citygml_candidate(lower):
        return False
    return (
        "/udx/tran/" in lower
        or "_tran_" in lower
        or "transportation" in lower
        or "/road/" in lower
        or lower.endswith("_road.gml")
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
                if is_road_candidate(info.filename):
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
            if is_road_candidate(rel):
                sources.append(CityGmlSource(rel, None, path))
        return sources, scanned, citygml_found
    raise FileNotFoundError(f"Input must be a zip file or directory: {input_path}")


def detect_file_crs(path: Path, source: CityGmlSource) -> str | None:
    with open_source(path, source) as fh:
        for _event, elem in ET.iterparse(fh, events=("start",)):
            srs = elem.attrib.get("srsName")
            if srs:
                return srs
            if local_name(elem.tag) in TARGET_NAMES:
                return None
    return None


def parse_linestring(node: ET.Element, convert_coord):
    coords3d = parse_ring(node)
    coords = []
    for coord in coords3d:
        converted = convert_coord(coord)
        if not coords or coords[-1] != converted:
            coords.append(converted)
    if len(coords) < 2:
        return None
    return LineString(coords)


def extract_geometry(obj: ET.Element, file_crs: CRS | None, target_crs: CRS):
    geom_crs = parse_crs_name(first_srs_name(obj)) or file_crs
    convert_coord, transform_state = make_coord_transformer(geom_crs, target_crs)
    polygons = []
    lines = []
    geometry_source = None

    for node in obj.iter():
        name = local_name(node.tag)
        if name.startswith("lod") and geometry_source is None:
            geometry_source = name
        if name == "Polygon":
            poly = parse_polygon(node, convert_coord)
            if poly is not None:
                polygons.append(poly)
        elif name in {"LineString", "LinearRing"}:
            line = parse_linestring(node, convert_coord)
            if line is not None:
                lines.append(line)

    if polygons:
        geom = polygons[0] if len(polygons) == 1 else MultiPolygon(polygons)
        return normalize_geometry(geom), geometry_source or "surface", transform_state
    if lines:
        geom = lines[0] if len(lines) == 1 else MultiLineString(lines)
        if geom.is_empty:
            return None, geometry_source or "line", transform_state
        return geom, geometry_source or "line", transform_state
    return None, None, transform_state


def estimate_length_m(geom) -> float | None:
    if geom is None or geom.is_empty:
        return None
    geod = Geod(ellps="WGS84")
    try:
        return float(geod.geometry_length(geom))
    except Exception:
        return None


def parse_bbox(value: str | None):
    if not value:
        return None
    parts = [float(part.strip()) for part in value.split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("--bbox must be min_lon,min_lat,max_lon,max_lat")
    return parts


def intersects_bbox(feature: dict, bbox) -> bool:
    if bbox is None:
        return True
    minx, miny, maxx, maxy = bbox
    query = Polygon([(minx, miny), (maxx, miny), (maxx, maxy), (minx, maxy), (minx, miny)])
    return shape(feature["geometry"]).intersects(query)


def iter_transport_objects(fh):
    for _event, elem in ET.iterparse(fh, events=("end",)):
        if local_name(elem.tag) in TARGET_NAMES:
            yield elem
            elem.clear()


def feature_from_object(obj: ET.Element, source_name: str, file_crs: CRS | None, target_crs: CRS):
    geom, geometry_source, transform_state = extract_geometry(obj, file_crs, target_crs)
    if geometry_source is None:
        return None, "no_geometry", transform_state
    if geom is None or geom.is_empty:
        return None, "invalid_geometry", transform_state
    if not geom.is_valid:
        geom = make_valid(geom)
    if geom.is_empty:
        return None, "invalid_geometry", transform_state

    centroid = geom.centroid
    props = {
        "gml_id": obj.attrib.get(GML_ID) or obj.attrib.get("id"),
        "source_file": source_name,
        "feature_type": local_name(obj.tag),
        "geometry_source": geometry_source,
        "class": text_of_first(obj, ("class",)),
        "function": text_of_first(obj, ("function",)),
        "usage": text_of_first(obj, ("usage",)),
        "area_m2": estimate_area_m2(geom) if geom.geom_type in {"Polygon", "MultiPolygon"} else None,
        "length_m": estimate_length_m(geom),
        "centroid_lon": centroid.x,
        "centroid_lat": centroid.y,
    }
    return {"type": "Feature", "geometry": mapping(geom), "properties": props}, None, transform_state


def run(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    input_path = Path(args.input)
    output_path = Path(args.output)
    stats_path = Path(args.stats_output)
    target_crs = CRS.from_user_input(args.target_crs)
    bbox = parse_bbox(args.bbox)
    sources, scanned_files, citygml_files_found = discover_sources(input_path)

    features = []
    skip_reasons = Counter()
    geom_sources = Counter()
    geom_types = Counter()
    stats = {
        "scanned_files": scanned_files,
        "citygml_files_found": citygml_files_found,
        "road_files_used": 0,
        "total_features_seen": 0,
        "features_written": 0,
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
        raw_crs = detect_file_crs(input_path, source)
        try:
            file_crs = parse_crs_name(raw_crs) if raw_crs else None
        except Exception:
            file_crs = None
        stats["detected_crs"][source.display_name] = raw_crs or None
        if args.verbose:
            print(f"Processing {source.display_name} srsName={raw_crs}", file=sys.stderr)
        used_file = False
        with open_source(input_path, source) as fh:
            for obj in iter_transport_objects(fh):
                stats["total_features_seen"] += 1
                feature, skip_reason, transform_state = feature_from_object(
                    obj, source.display_name, file_crs, target_crs
                )
                stats["coordinate_transform_applied"] = (
                    stats["coordinate_transform_applied"]
                    or transform_state["projected_transform"]
                )
                stats["coordinate_order_adjusted"] = (
                    stats["coordinate_order_adjusted"]
                    or transform_state["axis_order_adjusted"]
                )
                if feature is None:
                    skip_reasons[skip_reason or "unknown"] += 1
                    continue
                if not intersects_bbox(feature, bbox):
                    continue
                features.append(feature)
                used_file = True
                stats["features_written"] += 1
                geom_sources[feature["properties"]["geometry_source"]] += 1
                geom_types[feature["geometry"]["type"]] += 1
                stats["bounds"] = update_bounds(stats["bounds"], feature["geometry"])
                if args.limit is not None and stats["features_written"] >= args.limit:
                    break
        if used_file:
            stats["road_files_used"] += 1

    stats["skipped_no_geometry"] = skip_reasons["no_geometry"]
    stats["skipped_invalid_geometry"] = skip_reasons["invalid_geometry"]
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
    parser = argparse.ArgumentParser(description="Extract PLATEAU road CityGML to 2D GeoJSON.")
    parser.add_argument("--input", required=True, help="Path to PLATEAU zip or extracted directory.")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="Output GeoJSON path.")
    parser.add_argument("--stats-output", default=str(DEFAULT_STATS), help="Output stats JSON path.")
    parser.add_argument("--target-crs", default="EPSG:4326", help="Output CRS. Default: EPSG:4326.")
    parser.add_argument("--limit", type=int, help="Stop after writing N features.")
    parser.add_argument("--bbox", help="Keep features intersecting min_lon,min_lat,max_lon,max_lat.")
    parser.add_argument("--verbose", action="store_true", help="Print progress and stats.")
    return parser


def main(argv: list[str] | None = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
