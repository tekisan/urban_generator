#!/usr/bin/env python
"""Inspect and extract official PLATEAU tran:lod0Network road lines."""

from __future__ import annotations

import argparse
import json
import sys
import time
import zipfile
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterable

from lxml import etree
from pyproj import CRS, Geod
from shapely.geometry import LineString, MultiLineString, Polygon, mapping, shape

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from extract_setagaya_lod0_to_geojson import (  # noqa: E402
    GML_ID,
    CityGmlSource,
    first_srs_name,
    is_citygml_candidate,
    local_name,
    make_coord_transformer,
    parse_crs_name,
    text_of_first,
    update_bounds,
)


DEFAULT_OUTPUT = Path("data/processed/setagaya_2023_road_lod0_network.geojson")
DEFAULT_STATS = Path("data/processed/setagaya_2023_road_lod0_network_stats.json")
DEFAULT_REPORT = Path("docs/road_lod0_network_inspection.md")
TRANSPORTATION_NS = "http://www.opengis.net/citygml/transportation/"
IGNORED_PATH_PARTS = (
    "3dtiles",
    "mvt",
    ".obj",
    ".glb",
    "texture",
    "appearance",
    "metadata/",
    "schemas/",
    "codelists/",
)


def is_transportation_candidate(name: str) -> bool:
    lower = name.replace("\\", "/").lower()
    if any(part in lower for part in IGNORED_PATH_PARTS):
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


def find_default_input(root: Path) -> Path:
    candidates = sorted(root.glob("*setagaya*citygml*.zip"))
    if not candidates:
        candidates = sorted(root.glob("*.zip"))
    if candidates:
        return candidates[0]
    raise FileNotFoundError("No PLATEAU zip found. Pass --input explicitly.")


def discover_sources(input_path: Path, limit_files: int | None = None):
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
                if is_transportation_candidate(info.filename):
                    sources.append(CityGmlSource(info.filename, info.filename, None))
                    if limit_files and len(sources) >= limit_files:
                        break
        return sources, scanned, citygml_found
    if input_path.is_dir():
        for path in input_path.rglob("*"):
            if not path.is_file():
                continue
            scanned += 1
            rel = path.relative_to(input_path).as_posix()
            if is_citygml_candidate(rel):
                citygml_found += 1
            if is_transportation_candidate(rel):
                sources.append(CityGmlSource(rel, None, path))
                if limit_files and len(sources) >= limit_files:
                    break
        return sources, scanned, citygml_found
    raise FileNotFoundError(f"Input must be zip or directory: {input_path}")


@contextmanager
def open_source(input_path: Path, source: CityGmlSource) -> Iterable[BinaryIO]:
    if source.zip_member:
        with zipfile.ZipFile(input_path) as zf:
            with zf.open(source.zip_member) as fh:
                yield fh
    elif source.path:
        with source.path.open("rb") as fh:
            yield fh
    else:  # pragma: no cover
        raise RuntimeError("Invalid source")


def parse_bbox(value: str | None):
    if not value:
        return None
    parts = [float(p.strip()) for p in value.split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("--bbox must be minlon,minlat,maxlon,maxlat")
    return tuple(parts)


def split_pos_values(text: str, dimension: int):
    vals = [float(p) for p in text.split()]
    if len(vals) % dimension != 0:
        dimension = 3 if len(vals) % 3 == 0 else 2
    coords = []
    for i in range(0, len(vals), dimension):
        chunk = vals[i : i + dimension]
        if len(chunk) >= 2:
            coords.append((chunk[0], chunk[1], chunk[2] if len(chunk) > 2 else None))
    return coords


def parse_line_node(node, convert_coord):
    coords = []
    for child in node.iter():
        name = local_name(child.tag)
        if name == "posList" and child.text:
            dim = int(child.attrib.get("srsDimension") or node.attrib.get("srsDimension") or 3)
            coords.extend(convert_coord(c) for c in split_pos_values(child.text, dim))
        elif name == "pos" and child.text:
            dim = int(child.attrib.get("srsDimension") or node.attrib.get("srsDimension") or 3)
            coords.extend(convert_coord(c) for c in split_pos_values(child.text, dim))
    deduped = []
    for coord in coords:
        if not deduped or deduped[-1] != coord:
            deduped.append(coord)
    if len(deduped) < 2:
        return None
    return LineString(deduped)


def extract_lines_from_lod0(lod0_node, file_crs: CRS | None, target_crs: CRS):
    geom_crs = parse_crs_name(first_srs_name(lod0_node)) or file_crs
    convert_coord, transform_state = make_coord_transformer(geom_crs, target_crs)
    lines = []
    line_sources = Counter()
    for node in lod0_node.iter():
        name = local_name(node.tag)
        if name in {"LineString", "LineStringSegment"}:
            line = parse_line_node(node, convert_coord)
            if line is not None and not line.is_empty:
                lines.append(line)
                line_sources[name] += 1
    if not lines:
        return None, line_sources, transform_state
    geom = lines[0] if len(lines) == 1 else MultiLineString(lines)
    return geom, line_sources, transform_state


def detect_file_crs(input_path: Path, source: CityGmlSource):
    with open_source(input_path, source) as fh:
        for _event, elem in etree.iterparse(fh, events=("start",), recover=True, huge_tree=True):
            srs = elem.attrib.get("srsName")
            if srs:
                return srs
            if local_name(elem.tag) == "Road":
                return None
    return None


def iter_roads(input_path: Path, source: CityGmlSource):
    with open_source(input_path, source) as fh:
        context = etree.iterparse(fh, events=("end",), recover=True, huge_tree=True)
        for _event, elem in context:
            if local_name(elem.tag) == "Road":
                yield elem
                elem.clear()
                parent = elem.getparent()
                while parent is not None and elem.getprevious() is not None:
                    del parent[0]


def child_lod0_network(road):
    for child in road.iter():
        if local_name(child.tag) == "lod0Network":
            return child
    return None


def estimate_length_m(geom):
    geod = Geod(ellps="WGS84")
    try:
        return float(geod.geometry_length(geom))
    except Exception:
        return None


def intersects_bbox(feature, bbox):
    if bbox is None:
        return True
    minx, miny, maxx, maxy = bbox
    query = Polygon([(minx, miny), (maxx, miny), (maxx, maxy), (minx, maxy), (minx, miny)])
    return shape(feature["geometry"]).intersects(query)


def compare_polygon_layer(path: Path, network_features: list[dict], network_bounds):
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)
    features = data.get("features", [])
    area = 0.0
    bounds = None
    for feature in features:
        geom = shape(feature["geometry"])
        area_value = feature.get("properties", {}).get("area_m2")
        if isinstance(area_value, (int, float)):
            area += float(area_value)
        if bounds is None:
            bounds = list(geom.bounds)
        else:
            b = geom.bounds
            bounds = [min(bounds[0], b[0]), min(bounds[1], b[1]), max(bounds[2], b[2]), max(bounds[3], b[3])]
    overlap = False
    if bounds and network_bounds:
        overlap = not (
            network_bounds[2] < bounds[0]
            or network_bounds[0] > bounds[2]
            or network_bounds[3] < bounds[1]
            or network_bounds[1] > bounds[3]
        )
    return {
        "road_polygon_features": len(features),
        "road_polygon_total_area_m2": area,
        "road_polygon_bounds": bounds,
        "lod0_network_features": len(network_features),
        "lod0_network_bounds": network_bounds,
        "bounds_overlap": overlap,
    }


def write_geojson(path: Path, features: list[dict], target_crs: CRS):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "type": "FeatureCollection",
        "name": path.stem,
        "crs": {"type": "name", "properties": {"name": target_crs.to_string()}},
        "features": features,
    }
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def write_report(path: Path, stats: dict):
    coverage = stats["roads_with_lod0Network"] / stats["road_features_seen"] if stats["road_features_seen"] else 0
    if stats["roads_with_lod0Network"] == 0:
        verdict = "No `tran:lod0Network` was found in the scanned Setagaya 2023 transportation CityGML."
        recommendation = "Use road polygon skeletonization for road structure tokens; do not treat skeleton output as official PLATEAU network."
    elif coverage < 0.5:
        verdict = "`tran:lod0Network` exists but coverage is low."
        recommendation = "Use the official network only as auxiliary evidence; keep polygon skeletonization as the primary complete structure layer."
    else:
        verdict = "`tran:lod0Network` coverage appears usable."
        recommendation = "Prefer the official network for road structure tokens, and use road polygons to estimate width."
    compare = stats.get("road_polygon_comparison") or {}
    lines = [
        "# Road LOD0 Network Inspection",
        "",
        f"Input: `{stats.get('input')}`",
        f"Output GeoJSON: `{stats.get('output_geojson')}`",
        "",
        "## Finding",
        "",
        verdict,
        "",
        "## Coverage",
        "",
        f"- road_features_seen: `{stats['road_features_seen']}`",
        f"- roads_with_lod0Network: `{stats['roads_with_lod0Network']}`",
        f"- coverage: `{coverage:.6f}`",
        f"- lod0_network_geometries_extracted: `{stats['lod0_network_geometries_extracted']}`",
        f"- features_written: `{stats['features_written']}`",
        f"- total_length_m: `{stats['total_length_m']}`",
        "",
        "## CRS And Geometry",
        "",
        f"- detected_crs_values: `{stats.get('detected_crs_values')}`",
        f"- coordinate_order_assumption: `{stats.get('coordinate_order_assumption')}`",
        f"- output_crs: `{stats.get('output_crs')}`",
        f"- bounds: `{stats.get('bounds')}`",
        f"- geometry_type_counts: `{stats.get('geometry_type_counts')}`",
        "",
        "## Road Polygon Sanity Check",
        "",
        f"- road polygon feature count: `{compare.get('road_polygon_features')}`",
        f"- road polygon total area m2: `{compare.get('road_polygon_total_area_m2')}`",
        f"- lod0 network feature count: `{compare.get('lod0_network_features')}`",
        f"- network bounds overlaps polygon bounds: `{compare.get('bounds_overlap')}`",
        "",
        "## Recommendation",
        "",
        recommendation,
        "",
        "## Full Run Command",
        "",
        "```powershell",
        "python tools/plateau/inspect_extract_road_lod0_network.py `",
        "  --input 13112_setagaya-ku_pref_2023_citygml_2_op.zip `",
        "  --output data/processed/setagaya_2023_road_lod0_network.geojson `",
        "  --stats-output data/processed/setagaya_2023_road_lod0_network_stats.json `",
        "  --report-output docs/road_lod0_network_inspection.md `",
        "  --target-crs EPSG:4326 `",
        "  --verbose",
        "```",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    root = Path.cwd()
    input_path = Path(args.input) if args.input else find_default_input(root)
    target_crs = CRS.from_user_input(args.target_crs)
    output_path = Path(args.output)
    stats_path = Path(args.stats_output)
    report_path = Path(args.report_output)
    bbox = parse_bbox(args.bbox)

    sources, scanned_files, citygml_files_found = discover_sources(input_path, args.limit_files)
    features = []
    stats = {
        "input": str(input_path),
        "output_geojson": str(output_path),
        "scanned_files": scanned_files,
        "citygml_files_found": citygml_files_found,
        "transportation_files_used": 0,
        "road_features_seen": 0,
        "roads_with_lod0Network": 0,
        "lod0_network_geometries_extracted": 0,
        "features_written": 0,
        "skipped_no_lod0Network": 0,
        "skipped_lod0Network_no_geometry": 0,
        "skipped_invalid_geometry": 0,
        "detected_crs_values": {},
        "output_crs": target_crs.to_string(),
        "bounds": None,
        "geometry_type_counts": {},
        "total_length_m": 0.0,
        "runtime_seconds": 0.0,
        "coordinate_order_assumption": "Tokyo lat/lon pairs are swapped to GeoJSON lon/lat; projected CRS uses pyproj.",
        "coordinate_transform_applied": False,
        "coordinate_order_adjusted": False,
    }
    geom_types = Counter()
    detected_crs = Counter()

    for source in sources:
        if args.limit_roads and stats["road_features_seen"] >= args.limit_roads:
            break
        raw_crs = detect_file_crs(input_path, source)
        detected_crs[str(raw_crs)] += 1
        try:
            file_crs = parse_crs_name(raw_crs) if raw_crs else None
        except Exception:
            file_crs = None
        if args.verbose:
            print(f"Processing {source.display_name} srsName={raw_crs}", file=sys.stderr)
        used_file = False
        for road in iter_roads(input_path, source):
            if args.limit_roads and stats["road_features_seen"] >= args.limit_roads:
                break
            stats["road_features_seen"] += 1
            lod0 = child_lod0_network(road)
            if lod0 is None:
                stats["skipped_no_lod0Network"] += 1
                continue
            stats["roads_with_lod0Network"] += 1
            geom, line_sources, transform_state = extract_lines_from_lod0(lod0, file_crs, target_crs)
            stats["coordinate_transform_applied"] = (
                stats["coordinate_transform_applied"] or transform_state["projected_transform"]
            )
            stats["coordinate_order_adjusted"] = (
                stats["coordinate_order_adjusted"] or transform_state["axis_order_adjusted"]
            )
            if geom is None or geom.is_empty:
                stats["skipped_lod0Network_no_geometry"] += 1
                continue
            if not geom.is_valid:
                stats["skipped_invalid_geometry"] += 1
                continue
            centroid = geom.centroid
            length = estimate_length_m(geom)
            feature = {
                "type": "Feature",
                "geometry": mapping(geom),
                "properties": {
                    "gml_id": road.attrib.get(GML_ID) or road.attrib.get("id"),
                    "source_file": source.display_name,
                    "lod": "0",
                    "geometry_source": "tran:lod0Network",
                    "road_class": text_of_first(road, ("class",)),
                    "class": text_of_first(road, ("class",)),
                    "function": text_of_first(road, ("function",)),
                    "usage": text_of_first(road, ("usage",)),
                    "length_m": length,
                    "centroid_lon": centroid.x,
                    "centroid_lat": centroid.y,
                    "line_geometry_sources": dict(line_sources),
                },
            }
            if not intersects_bbox(feature, bbox):
                continue
            features.append(feature)
            used_file = True
            stats["features_written"] += 1
            stats["lod0_network_geometries_extracted"] += 1
            geom_types[feature["geometry"]["type"]] += 1
            stats["bounds"] = update_bounds(stats["bounds"], feature["geometry"])
            if length:
                stats["total_length_m"] += length
        if used_file:
            stats["transportation_files_used"] += 1

    stats["geometry_type_counts"] = dict(geom_types)
    stats["detected_crs_values"] = dict(detected_crs)
    stats["runtime_seconds"] = round(time.perf_counter() - started, 3)
    stats["total_length_m"] = round(stats["total_length_m"], 3)
    polygon_compare_path = Path("data/processed/setagaya_2023_roads.geojson")
    stats["road_polygon_comparison"] = compare_polygon_layer(polygon_compare_path, features, stats["bounds"])

    write_geojson(output_path, features, target_crs)
    stats_path.parent.mkdir(parents=True, exist_ok=True)
    stats_path.write_text(json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8")
    write_report(report_path, stats)
    if args.verbose:
        print(json.dumps(stats, indent=2, ensure_ascii=False), file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Inspect and extract official tran:lod0Network roads.")
    parser.add_argument("--input", help="Path to PLATEAU zip or extracted directory. Auto-detected if omitted.")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--stats-output", default=str(DEFAULT_STATS))
    parser.add_argument("--report-output", default=str(DEFAULT_REPORT))
    parser.add_argument("--target-crs", default="EPSG:4326")
    parser.add_argument("--limit-files", type=int)
    parser.add_argument("--limit-roads", type=int)
    parser.add_argument("--bbox", help="Keep networks intersecting minlon,minlat,maxlon,maxlat.")
    parser.add_argument("--verbose", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
