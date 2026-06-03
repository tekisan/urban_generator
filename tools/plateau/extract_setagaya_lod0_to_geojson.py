#!/usr/bin/env python
"""Extract PLATEAU building LOD0 footprints/roof edges to 2D GeoJSON."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
import zipfile
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterable
from xml.etree import ElementTree as ET

try:
    from pyproj import CRS, Geod, Transformer
    from shapely.geometry import MultiPolygon, Polygon, mapping, shape
    from shapely.ops import transform as shapely_transform
    from shapely.validation import make_valid
except ImportError as exc:  # pragma: no cover - exercised before runtime use
    raise SystemExit(
        "Missing dependency. Install project requirements first: "
        "python -m pip install -r requirements.txt"
    ) from exc


GML_ID = "{http://www.opengis.net/gml}id"
DEFAULT_OUTPUT = Path("data/processed/setagaya_2023_lod0_buildings.geojson")
DEFAULT_STATS = Path("data/processed/setagaya_2023_lod0_buildings_stats.json")
TOKYO_LAT_RANGE = (34.0, 37.0)
TOKYO_LON_RANGE = (138.0, 141.5)


@dataclass(frozen=True)
class CityGmlSource:
    display_name: str
    zip_member: str | None
    path: Path | None


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def text_of_first(parent: ET.Element, names: tuple[str, ...]) -> str | None:
    for child in parent.iter():
        if local_name(child.tag) in names and child.text and child.text.strip():
            value = child.text.strip()
            if value in {"-9999", "9999", ""}:
                return None
            return value
    return None


def parse_number(value: str | None) -> float | int | None:
    if value is None:
        return None
    try:
        number = float(value)
    except ValueError:
        return value
    if math.isfinite(number) and number.is_integer():
        return int(number)
    return number if math.isfinite(number) else None


def is_citygml_candidate(name: str) -> bool:
    lower = name.replace("\\", "/").lower()
    if not lower.endswith((".gml", ".xml")):
        return False
    ignored = (".obj", ".glb", ".b3dm", ".mvt", ".json", ".geojson", "3dtiles")
    if any(token in lower for token in ignored):
        return False
    return True


def is_building_candidate(name: str) -> bool:
    lower = name.replace("\\", "/").lower()
    if lower.startswith(("codelists/", "schemas/", "metadata/", "specification/")):
        return False
    return is_citygml_candidate(lower) and (
        "/udx/bldg/" in lower
        or "_bldg_" in lower
        or lower.endswith("_bldg.gml")
        or "/building/" in lower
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
                if is_building_candidate(info.filename):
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
            if is_building_candidate(rel):
                sources.append(CityGmlSource(rel, None, path))
        return sources, scanned, citygml_found

    raise FileNotFoundError(f"Input must be a zip file or directory: {input_path}")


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
        raise RuntimeError("Invalid source handle")


def parse_crs_name(raw: str | None) -> CRS | None:
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None
    if "EPSG" in text.upper():
        code = text.rstrip("/").split("/")[-1].split(":")[-1]
        if code.isdigit():
            return CRS.from_epsg(int(code))
    return CRS.from_user_input(text)


def detect_file_crs(path: Path, source: CityGmlSource) -> str | None:
    with open_source(path, source) as fh:
        for event, elem in ET.iterparse(fh, events=("start",)):
            srs = elem.attrib.get("srsName")
            if srs:
                return srs
            if local_name(elem.tag) == "Building":
                return None
    return None


def first_srs_name(element: ET.Element) -> str | None:
    for node in element.iter():
        srs = node.attrib.get("srsName")
        if srs:
            return srs
    return None


def child_elements(parent: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in list(parent) if local_name(child.tag) == name]


def split_pos_values(text: str, dimension: int) -> list[tuple[float, float, float | None]]:
    values = [float(part) for part in text.split()]
    if not values:
        return []
    if len(values) % dimension != 0:
        dimension = 3 if len(values) % 3 == 0 else 2
    coords = []
    for i in range(0, len(values), dimension):
        chunk = values[i : i + dimension]
        if len(chunk) >= 2:
            coords.append((chunk[0], chunk[1], chunk[2] if len(chunk) > 2 else None))
    return coords


def parse_ring(ring: ET.Element) -> list[tuple[float, float, float | None]]:
    for node in ring.iter():
        if local_name(node.tag) == "posList" and node.text:
            dimension = int(node.attrib.get("srsDimension") or ring.attrib.get("srsDimension") or 3)
            return split_pos_values(node.text, dimension)
    coords = []
    for node in ring.iter():
        if local_name(node.tag) == "pos" and node.text:
            dimension = int(node.attrib.get("srsDimension") or ring.attrib.get("srsDimension") or 3)
            coords.extend(split_pos_values(node.text, dimension))
    return coords


def dedupe_and_close(coords: list[tuple[float, float]]) -> list[tuple[float, float]]:
    deduped: list[tuple[float, float]] = []
    for coord in coords:
        if not deduped or coord != deduped[-1]:
            deduped.append(coord)
    if deduped and deduped[0] != deduped[-1]:
        deduped.append(deduped[0])
    return deduped


def looks_like_tokyo_lat_lon(x: float, y: float) -> bool:
    return TOKYO_LAT_RANGE[0] <= x <= TOKYO_LAT_RANGE[1] and TOKYO_LON_RANGE[0] <= y <= TOKYO_LON_RANGE[1]


def looks_like_tokyo_lon_lat(x: float, y: float) -> bool:
    return TOKYO_LON_RANGE[0] <= x <= TOKYO_LON_RANGE[1] and TOKYO_LAT_RANGE[0] <= y <= TOKYO_LAT_RANGE[1]


def crs_uses_lat_lon_axis(crs: CRS | None) -> bool:
    if crs is None or not crs.axis_info:
        return False
    first = crs.axis_info[0]
    return "north" in first.direction.lower() or first.abbrev.lower() in {"lat", "b"}


def make_coord_transformer(source_crs: CRS | None, target_crs: CRS):
    projected_transformer = None
    state = {"projected_transform": False, "axis_order_adjusted": False}
    if source_crs and source_crs != target_crs and not source_crs.is_geographic:
        projected_transformer = Transformer.from_crs(source_crs, target_crs, always_xy=True)
        state["projected_transform"] = True

    def convert(coord: tuple[float, float, float | None]) -> tuple[float, float]:
        x, y, _z = coord
        if looks_like_tokyo_lat_lon(x, y):
            state["axis_order_adjusted"] = True
            return (y, x)
        if looks_like_tokyo_lon_lat(x, y):
            return (x, y)
        if projected_transformer:
            lon, lat = projected_transformer.transform(x, y)
            return (lon, lat)
        if source_crs and source_crs.is_geographic and crs_uses_lat_lon_axis(source_crs):
            state["axis_order_adjusted"] = True
            return (y, x)
        return (x, y)

    return convert, state


def parse_polygon(poly: ET.Element, convert_coord) -> Polygon | None:
    exterior = None
    interiors = []
    for child in poly.iter():
        name = local_name(child.tag)
        if name in {"exterior", "outerBoundaryIs"}:
            rings = [node for node in child.iter() if local_name(node.tag) == "LinearRing"]
            if rings:
                exterior = dedupe_and_close([convert_coord(c) for c in parse_ring(rings[0])])
        elif name in {"interior", "innerBoundaryIs"}:
            rings = [node for node in child.iter() if local_name(node.tag) == "LinearRing"]
            if rings:
                ring = dedupe_and_close([convert_coord(c) for c in parse_ring(rings[0])])
                if len(ring) >= 4:
                    interiors.append(ring)
    if not exterior or len(exterior) < 4:
        return None
    return Polygon(exterior, interiors)


def normalize_geometry(geom):
    if geom.is_empty:
        return None
    if not geom.is_valid:
        geom = make_valid(geom)
    if geom.is_empty:
        return None
    polys = []
    if geom.geom_type == "Polygon":
        polys = [geom]
    elif geom.geom_type == "MultiPolygon":
        polys = list(geom.geoms)
    elif geom.geom_type == "GeometryCollection":
        polys = [g for g in geom.geoms if g.geom_type == "Polygon"]
    if not polys:
        return None
    polys = [p for p in polys if not p.is_empty and p.area > 0]
    if not polys:
        return None
    return polys[0] if len(polys) == 1 else MultiPolygon(polys)


def extract_lod0_geometry(building: ET.Element, source_crs: CRS | None, target_crs: CRS):
    source_node = None
    source_name = None
    for candidate in ("lod0FootPrint", "lod0RoofEdge"):
        for node in building.iter():
            if local_name(node.tag) == candidate:
                source_node = node
                source_name = candidate
                break
        if source_node is not None:
            break
    if source_node is None or source_name is None:
        return None, None, False

    geom_crs = parse_crs_name(first_srs_name(source_node)) or source_crs
    convert_coord, transform_state = make_coord_transformer(geom_crs, target_crs)
    polygons = []
    for poly in source_node.iter():
        if local_name(poly.tag) == "Polygon":
            polygon = parse_polygon(poly, convert_coord)
            if polygon is not None:
                polygons.append(polygon)
    if not polygons:
        return None, source_name, transform_state
    geom = polygons[0] if len(polygons) == 1 else MultiPolygon(polygons)
    return normalize_geometry(geom), source_name, transform_state


def estimate_area_m2(geom) -> float | None:
    if geom.is_empty:
        return None
    geod = Geod(ellps="WGS84")
    try:
        area, _perimeter = geod.geometry_area_perimeter(geom)
    except Exception:
        return None
    return abs(area)


def feature_from_building(
    building: ET.Element,
    source_name: str,
    file_crs: CRS | None,
    target_crs: CRS,
) -> tuple[dict | None, str | None, bool]:
    geom, geom_source, transform_state = extract_lod0_geometry(building, file_crs, target_crs)
    if geom_source is None:
        return None, "no_lod0", transform_state
    if geom is None:
        return None, "invalid_geometry", transform_state

    centroid = geom.centroid
    props = {
        "gml_id": building.attrib.get(GML_ID) or building.attrib.get("id"),
        "source_file": source_name,
        "lod": "0",
        "geometry_source": geom_source,
        "measuredHeight": parse_number(text_of_first(building, ("measuredHeight",))),
        "storeysAboveGround": parse_number(text_of_first(building, ("storeysAboveGround",))),
        "usage": text_of_first(building, ("usage",)),
        "class": text_of_first(building, ("class",)),
        "function": text_of_first(building, ("function",)),
        "area_m2": estimate_area_m2(geom),
        "centroid_lon": centroid.x,
        "centroid_lat": centroid.y,
    }
    return {"type": "Feature", "geometry": mapping(geom), "properties": props}, None, transform_state


def parse_bbox(value: str | None) -> tuple[float, float, float, float] | None:
    if not value:
        return None
    parts = [float(part.strip()) for part in value.split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("--bbox must be min_lon,min_lat,max_lon,max_lat")
    minx, miny, maxx, maxy = parts
    if minx >= maxx or miny >= maxy:
        raise argparse.ArgumentTypeError("--bbox min values must be smaller than max values")
    return minx, miny, maxx, maxy


def intersects_bbox(feature: dict, bbox: tuple[float, float, float, float] | None) -> bool:
    if bbox is None:
        return True
    geom = shape(feature["geometry"])
    minx, miny, maxx, maxy = bbox
    query = Polygon([(minx, miny), (maxx, miny), (maxx, maxy), (minx, maxy), (minx, miny)])
    return geom.intersects(query)


def update_bounds(bounds: list[float] | None, geom_mapping: dict) -> list[float]:
    geom = shape(geom_mapping)
    minx, miny, maxx, maxy = geom.bounds
    if bounds is None:
        return [minx, miny, maxx, maxy]
    return [min(bounds[0], minx), min(bounds[1], miny), max(bounds[2], maxx), max(bounds[3], maxy)]


def iter_buildings(fh: BinaryIO):
    context = ET.iterparse(fh, events=("end",))
    for _event, elem in context:
        if local_name(elem.tag) == "Building":
            yield elem
            elem.clear()


def run(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    input_path = Path(args.input)
    output_path = Path(args.output)
    stats_path = Path(args.stats_output)
    target_crs = CRS.from_user_input(args.target_crs)
    bbox = parse_bbox(args.bbox)

    sources, scanned_files, citygml_files_found = discover_sources(input_path)
    features = []
    stats = {
        "scanned_files": scanned_files,
        "citygml_files_found": citygml_files_found,
        "building_files_used": 0,
        "total_buildings_seen": 0,
        "features_written": 0,
        "skipped_no_lod0": 0,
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
    source_counts: Counter[str] = Counter()
    geom_types: Counter[str] = Counter()
    skip_reasons: Counter[str] = Counter()

    for source in sources:
        if args.limit is not None and stats["features_written"] >= args.limit:
            break
        raw_crs = detect_file_crs(input_path, source)
        try:
            file_crs = parse_crs_name(raw_crs) if raw_crs else None
        except Exception:
            file_crs = None
        stats["detected_crs"][source.display_name] = raw_crs or None
        used_file = False
        if args.verbose:
            print(f"Processing {source.display_name} srsName={raw_crs}", file=sys.stderr)
        with open_source(input_path, source) as fh:
            for building in iter_buildings(fh):
                stats["total_buildings_seen"] += 1
                feature, skip_reason, transform_state = feature_from_building(
                    building, source.display_name, file_crs, target_crs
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
                source_counts[feature["properties"]["geometry_source"]] += 1
                geom_types[feature["geometry"]["type"]] += 1
                stats["features_written"] += 1
                stats["bounds"] = update_bounds(stats["bounds"], feature["geometry"])
                if args.limit is not None and stats["features_written"] >= args.limit:
                    break
        if used_file:
            stats["building_files_used"] += 1

    stats["skipped_no_lod0"] = skip_reasons["no_lod0"]
    stats["skipped_invalid_geometry"] = skip_reasons["invalid_geometry"]
    stats["geometry_source_counts"] = dict(source_counts)
    stats["geometry_type_counts"] = dict(geom_types)
    stats["runtime_seconds"] = round(time.perf_counter() - started, 3)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    stats_path.parent.mkdir(parents=True, exist_ok=True)
    collection = {
        "type": "FeatureCollection",
        "name": output_path.stem,
        "crs": {"type": "name", "properties": {"name": target_crs.to_string()}},
        "features": features,
    }
    output_path.write_text(json.dumps(collection, ensure_ascii=False), encoding="utf-8")
    stats_path.write_text(json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.verbose:
        print(json.dumps(stats, indent=2, ensure_ascii=False), file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Extract PLATEAU Setagaya 2023 building LOD0 CityGML to 2D GeoJSON."
    )
    parser.add_argument("--input", required=True, help="Path to PLATEAU zip or extracted directory.")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="Output GeoJSON path.")
    parser.add_argument(
        "--stats-output", default=str(DEFAULT_STATS), help="Output processing stats JSON path."
    )
    parser.add_argument("--target-crs", default="EPSG:4326", help="Output CRS. Default: EPSG:4326.")
    parser.add_argument("--limit", type=int, help="Stop after writing N features.")
    parser.add_argument("--bbox", help="Keep features intersecting min_lon,min_lat,max_lon,max_lat.")
    parser.add_argument("--verbose", action="store_true", help="Print per-file progress and stats.")
    return parser


def main(argv: list[str] | None = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
