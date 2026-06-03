#!/usr/bin/env python
"""Convert road polygons to skeleton graph edges with approximate width tokens."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable

import numpy as np
from pyproj import CRS, Transformer
from scipy import ndimage
from shapely import contains_xy
from shapely.geometry import (
    LineString,
    MultiLineString,
    MultiPoint,
    MultiPolygon,
    Point,
    Polygon,
    box,
    mapping,
    shape,
)
from shapely.ops import transform as shapely_transform
from shapely.ops import unary_union
from shapely.validation import make_valid
from skimage.morphology import medial_axis, skeletonize


DEFAULT_EDGES = Path("data/processed/setagaya_2023_road_skeleton_edges.geojson")
DEFAULT_NODES = Path("data/processed/setagaya_2023_road_skeleton_nodes.geojson")
DEFAULT_DEBUG = Path("data/processed/setagaya_2023_road_skeleton_debug.geojson")
DEFAULT_STATS = Path("data/processed/setagaya_2023_road_skeleton_stats.json")
DEFAULT_PROJECTED_CRS = "EPSG:6677"
NEIGHBORS_8 = [
    (-1, -1),
    (-1, 0),
    (-1, 1),
    (0, -1),
    (0, 1),
    (1, -1),
    (1, 0),
    (1, 1),
]


def parse_bbox(value: str | None):
    if not value:
        return None
    parts = [float(p.strip()) for p in value.split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("--bbox must be minlon,minlat,maxlon,maxlat")
    minx, miny, maxx, maxy = parts
    if minx >= maxx or miny >= maxy:
        raise argparse.ArgumentTypeError("--bbox min values must be smaller than max values")
    return minx, miny, maxx, maxy


def strip_z(geom):
    def xy_only(x, y, z=None):
        return (x, y)

    return shapely_transform(xy_only, geom)


def clean_polygon(geom):
    geom = strip_z(geom)
    if not geom.is_valid:
        geom = make_valid(geom)
    if not geom.is_valid:
        geom = geom.buffer(0)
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


def load_projected_roads(
    roads_path: Path,
    bbox_lonlat,
    projected_crs: CRS,
    min_road_area: float,
):
    transformer = Transformer.from_crs("EPSG:4326", projected_crs, always_xy=True)
    bbox_geom = box(*bbox_lonlat) if bbox_lonlat else None
    input_features = 0
    valid_polygons = 0
    skipped_small = 0
    skipped_invalid = 0
    projected = []

    with roads_path.open(encoding="utf-8") as fh:
        data = json.load(fh)
    for feature in data.get("features", []):
        input_features += 1
        try:
            geom = clean_polygon(shape(feature.get("geometry")))
        except Exception:
            skipped_invalid += 1
            continue
        if geom is None:
            skipped_invalid += 1
            continue
        if bbox_geom is not None:
            if not geom.intersects(bbox_geom):
                continue
            geom = geom.intersection(bbox_geom)
            geom = clean_polygon(geom)
            if geom is None:
                skipped_invalid += 1
                continue
        geom_p = shapely_transform(transformer.transform, geom)
        geom_p = clean_polygon(geom_p)
        if geom_p is None:
            skipped_invalid += 1
            continue
        if geom_p.area < min_road_area:
            skipped_small += 1
            continue
        projected.append(geom_p)
        valid_polygons += 1

    return {
        "input_features": input_features,
        "valid_polygons": valid_polygons,
        "skipped_small": skipped_small,
        "skipped_invalid": skipped_invalid,
        "projected_geometries": projected,
    }


def rasterize_geometry(geom, resolution: float, padding: float, verbose: bool = False):
    minx, miny, maxx, maxy = geom.bounds
    minx -= padding
    miny -= padding
    maxx += padding
    maxy += padding
    width = int(math.ceil((maxx - minx) / resolution))
    height = int(math.ceil((maxy - miny) / resolution))
    mask = np.zeros((height, width), dtype=bool)
    xs = minx + (np.arange(width) + 0.5) * resolution
    chunk_rows = max(1, min(height, 512))
    for start in range(0, height, chunk_rows):
        end = min(height, start + chunk_rows)
        ys = maxy - (np.arange(start, end) + 0.5) * resolution
        xx, yy = np.meshgrid(xs, ys)
        mask[start:end, :] = contains_xy(geom, xx, yy)
        if verbose and start == 0:
            print(f"Rasterizing {height}x{width} cells", file=sys.stderr)
    return mask, (minx, miny, maxx, maxy)


def pixel_to_projected(row: int, col: int, raster_bounds, resolution: float):
    minx, _miny, _maxx, maxy = raster_bounds
    x = minx + (col + 0.5) * resolution
    y = maxy - (row + 0.5) * resolution
    return x, y


def projected_to_pixel(x: float, y: float, raster_bounds, resolution: float):
    minx, _miny, _maxx, maxy = raster_bounds
    col = int(round((x - minx) / resolution - 0.5))
    row = int(round((maxy - y) / resolution - 0.5))
    return row, col


def skeleton_mask(mask: np.ndarray, method: str):
    if method == "medial_axis":
        skeleton, dist = medial_axis(mask, return_distance=True)
        return skeleton, dist
    dist = ndimage.distance_transform_edt(mask)
    return skeletonize(mask), dist


def skeleton_adjacency(skel: np.ndarray):
    pixels = set(map(tuple, np.argwhere(skel)))
    adj = {}
    for r, c in pixels:
        neigh = []
        for dr, dc in NEIGHBORS_8:
            p = (r + dr, c + dc)
            if p in pixels:
                neigh.append(p)
        adj[(r, c)] = neigh
    return pixels, adj


def line_length(coords: list[tuple[float, float]]) -> float:
    if len(coords) < 2:
        return 0.0
    return float(LineString(coords).length)


def simplify_points(points, max_points: int | None):
    if not max_points or len(points) <= max_points:
        return points
    idx = np.linspace(0, len(points) - 1, max_points).round().astype(int)
    idx = np.unique(idx)
    if idx[0] != 0:
        idx = np.insert(idx, 0, 0)
    if idx[-1] != len(points) - 1:
        idx = np.append(idx, len(points) - 1)
    return [points[i] for i in idx]


def trace_skeleton_edges(
    skel: np.ndarray,
    dist: np.ndarray,
    raster_bounds,
    resolution: float,
    min_segment_length: float,
    max_segment_points: int | None,
):
    pixels, adj = skeleton_adjacency(skel)
    if not pixels:
        return {}, []
    node_pixels = {p for p, neigh in adj.items() if len(neigh) != 2}
    if not node_pixels:
        node_pixels = {next(iter(pixels))}

    node_by_pixel = {pix: f"n{idx}" for idx, pix in enumerate(sorted(node_pixels))}
    visited_links = set()
    edges = []

    def link_key(a, b):
        return tuple(sorted((a, b)))

    def trace_from(start, nxt):
        path = [start, nxt]
        prev = start
        cur = nxt
        while cur not in node_pixels:
            candidates = [p for p in adj[cur] if p != prev]
            if not candidates:
                break
            step = candidates[0]
            if step == start:
                path.append(step)
                break
            prev, cur = cur, step
            path.append(cur)
        return path

    for node in sorted(node_pixels):
        for neigh in adj[node]:
            if link_key(node, neigh) in visited_links:
                continue
            path = trace_from(node, neigh)
            for a, b in zip(path[:-1], path[1:]):
                visited_links.add(link_key(a, b))
            end = path[-1]
            if end not in node_pixels:
                if end not in node_by_pixel:
                    node_by_pixel[end] = f"n{len(node_by_pixel)}"
                    node_pixels.add(end)
            coords = [pixel_to_projected(r, c, raster_bounds, resolution) for r, c in path]
            length = line_length(coords)
            if length < min_segment_length:
                continue
            width_samples = np.array([dist[r, c] * resolution * 2.0 for r, c in path], dtype=float)
            coords = simplify_points(coords, max_segment_points)
            edges.append(
                {
                    "from_pixel": path[0],
                    "to_pixel": path[-1],
                    "coords": coords,
                    "width_samples": width_samples,
                    "length_m": length,
                }
            )

    nodes = {node_id: pix for pix, node_id in node_by_pixel.items()}
    return nodes, edges


def merge_near_nodes(nodes, edges, tolerance: float):
    if tolerance <= 0 or not nodes:
        return nodes, edges
    # Conservative placeholder: merge exact duplicate node pixels only. Pixel graph nodes are already
    # snapped to raster centers; broader geometric merging can change topology at intersections.
    return nodes, edges


def build_features(nodes, edges, raster_bounds, resolution, projected_crs: CRS):
    to_wgs84 = Transformer.from_crs(projected_crs, "EPSG:4326", always_xy=True)
    degree = Counter()
    for edge in edges:
        degree[edge["from_pixel"]] += 1
        degree[edge["to_pixel"]] += 1
    used_pixels = set(degree)

    node_features = []
    node_id_by_pixel = {}
    used_nodes = [(node_id, pix) for node_id, pix in nodes.items() if pix in used_pixels]
    for idx, (_node_id, pix) in enumerate(sorted(used_nodes, key=lambda kv: kv[1])):
        node_id = f"n{idx}"
        node_id_by_pixel[pix] = node_id
        x, y = pixel_to_projected(*pix, raster_bounds, resolution)
        lon, lat = to_wgs84.transform(x, y)
        node_features.append(
            {
                "type": "Feature",
                "geometry": mapping(Point(lon, lat)),
                "properties": {
                    "node_id": node_id,
                    "degree": int(degree[pix]),
                    "x_projected": x,
                    "y_projected": y,
                    "source": "road_polygon_skeleton",
                },
            }
        )

    edge_features = []
    for idx, edge in enumerate(edges):
        coords_lonlat = [to_wgs84.transform(x, y) for x, y in edge["coords"]]
        samples = edge["width_samples"]
        if len(coords_lonlat) < 2:
            continue
        edge_features.append(
            {
                "type": "Feature",
                "geometry": mapping(LineString(coords_lonlat)),
                "properties": {
                    "edge_id": f"e{idx}",
                    "from_node": node_id_by_pixel.get(edge["from_pixel"]),
                    "to_node": node_id_by_pixel.get(edge["to_pixel"]),
                    "length_m": edge["length_m"],
                    "width_m": float(np.median(samples)),
                    "width_mean_m": float(np.mean(samples)),
                    "width_median_m": float(np.median(samples)),
                    "width_min_m": float(np.min(samples)),
                    "width_max_m": float(np.max(samples)),
                    "num_points": len(edge["coords"]),
                    "source": "road_polygon_skeleton",
                },
            }
        )
    return node_features, edge_features


def connected_components(node_features, edge_features):
    parent = {f["properties"]["node_id"]: f["properties"]["node_id"] for f in node_features}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        if a is None or b is None:
            return
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for edge in edge_features:
        props = edge["properties"]
        union(props["from_node"], props["to_node"])
    return len({find(n) for n in parent}) if parent else 0


def output_collection(path: Path, features: list[dict], name: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "type": "FeatureCollection",
        "name": name,
        "crs": {"type": "name", "properties": {"name": "EPSG:4326"}},
        "features": features,
    }
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def debug_features(road_geom_projected, edge_features, node_features, projected_crs: CRS, simplify: float):
    to_wgs84 = Transformer.from_crs(projected_crs, "EPSG:4326", always_xy=True)
    boundary = road_geom_projected.boundary
    if simplify > 0:
        boundary = boundary.simplify(simplify)
    boundary_wgs = shapely_transform(to_wgs84.transform, boundary)
    features = [
        {
            "type": "Feature",
            "geometry": mapping(boundary_wgs),
            "properties": {"layer_type": "original_road_boundary"},
        }
    ]
    for feature in edge_features:
        f = json.loads(json.dumps(feature))
        f["properties"]["layer_type"] = "skeleton_edge"
        features.append(f)
    for feature in node_features:
        f = json.loads(json.dumps(feature))
        f["properties"]["layer_type"] = "skeleton_node"
        features.append(f)
    return features


def percentile_summary(values: Iterable[float]):
    vals = np.array(list(values), dtype=float)
    if vals.size == 0:
        return {}
    return {
        "p05": float(np.percentile(vals, 5)),
        "p25": float(np.percentile(vals, 25)),
        "p50": float(np.percentile(vals, 50)),
        "p75": float(np.percentile(vals, 75)),
        "p95": float(np.percentile(vals, 95)),
    }


def run(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    roads_path = Path(args.roads)
    projected_crs = CRS.from_user_input(args.projected_crs)
    bbox_lonlat = parse_bbox(args.bbox)

    with roads_path.open(encoding="utf-8") as fh:
        input_data = json.load(fh)
    input_bounds = input_data.get("bbox")
    if input_bounds is None:
        bounds = []
        for feat in input_data.get("features", []):
            geom = shape(feat["geometry"])
            bounds.append(geom.bounds)
        if bounds:
            input_bounds = [
                min(b[0] for b in bounds),
                min(b[1] for b in bounds),
                max(b[2] for b in bounds),
                max(b[3] for b in bounds),
            ]

    loaded = load_projected_roads(roads_path, bbox_lonlat, projected_crs, args.min_road_area)
    if not loaded["projected_geometries"]:
        raise SystemExit("No valid road polygons found for the requested input/bbox.")

    dissolved = unary_union(loaded["projected_geometries"])
    dissolved = clean_polygon(dissolved.buffer(0))
    if args.simplify_tolerance > 0:
        dissolved = dissolved.simplify(args.simplify_tolerance, preserve_topology=True)
    if dissolved is None or dissolved.is_empty:
        raise SystemExit("Dissolved road geometry is empty after cleaning.")

    mask, raster_bounds = rasterize_geometry(dissolved, args.resolution, args.padding, args.verbose)
    skel, dist = skeleton_mask(mask, args.skeleton_method)
    nodes_raw, edges_raw = trace_skeleton_edges(
        skel,
        dist,
        raster_bounds,
        args.resolution,
        args.min_segment_length,
        args.max_segment_points,
    )
    nodes_raw, edges_raw = merge_near_nodes(nodes_raw, edges_raw, args.node_merge_tolerance)
    node_features, edge_features = build_features(nodes_raw, edges_raw, raster_bounds, args.resolution, projected_crs)
    debug = debug_features(dissolved, edge_features, node_features, projected_crs, args.simplify_tolerance)

    output_collection(Path(args.output_edges), edge_features, Path(args.output_edges).stem)
    output_collection(Path(args.output_nodes), node_features, Path(args.output_nodes).stem)
    output_collection(Path(args.output_debug), debug, Path(args.output_debug).stem)

    widths = [f["properties"]["width_m"] for f in edge_features]
    lengths = [f["properties"]["length_m"] for f in edge_features]
    output_bounds = None
    if edge_features:
        edge_bounds = [shape(f["geometry"]).bounds for f in edge_features]
        output_bounds = [
            min(b[0] for b in edge_bounds),
            min(b[1] for b in edge_bounds),
            max(b[2] for b in edge_bounds),
            max(b[3] for b in edge_bounds),
        ]
    degrees = [f["properties"]["degree"] for f in node_features]
    stats = {
        "input_road_features": loaded["input_features"],
        "valid_road_polygons": loaded["valid_polygons"],
        "dissolved_geometry_type": dissolved.geom_type,
        "projected_crs": projected_crs.to_string(),
        "processing_bbox_lonlat": list(bbox_lonlat) if bbox_lonlat else None,
        "input_bounds": input_bounds,
        "output_bounds": output_bounds,
        "resolution": args.resolution,
        "padding": args.padding,
        "raster_shape": list(mask.shape),
        "raster_bounds_projected": list(raster_bounds),
        "skeleton_method": args.skeleton_method,
        "skeleton_pixels": int(np.count_nonzero(skel)),
        "node_count": len(node_features),
        "edge_count": len(edge_features),
        "connected_components": connected_components(node_features, edge_features),
        "average_degree": float(np.mean(degrees)) if degrees else 0.0,
        "total_edge_length_m": float(np.sum(lengths)) if lengths else 0.0,
        "average_edge_length_m": float(np.mean(lengths)) if lengths else 0.0,
        "average_width_m": float(np.mean(widths)) if widths else 0.0,
        "width_percentiles": percentile_summary(widths),
        "skipped_small_polygons": loaded["skipped_small"],
        "skipped_invalid_geometries": loaded["skipped_invalid"],
        "runtime_seconds": round(time.perf_counter() - started, 3),
    }
    stats_path = Path(args.stats_output)
    stats_path.parent.mkdir(parents=True, exist_ok=True)
    stats_path.write_text(json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.verbose:
        print(json.dumps(stats, indent=2, ensure_ascii=False), file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Extract road skeleton graph and width tokens.")
    parser.add_argument("--roads", required=True, help="Input road polygon GeoJSON in EPSG:4326.")
    parser.add_argument("--output-edges", default=str(DEFAULT_EDGES))
    parser.add_argument("--output-nodes", default=str(DEFAULT_NODES))
    parser.add_argument("--output-debug", default=str(DEFAULT_DEBUG))
    parser.add_argument("--stats-output", default=str(DEFAULT_STATS))
    parser.add_argument("--projected-crs", default=DEFAULT_PROJECTED_CRS)
    parser.add_argument("--resolution", type=float, default=1.0)
    parser.add_argument("--padding", type=float, default=10.0)
    parser.add_argument("--min-segment-length", type=float, default=5.0)
    parser.add_argument("--max-segment-points", type=int)
    parser.add_argument("--skeleton-method", choices=("skeletonize", "medial_axis"), default="skeletonize")
    parser.add_argument("--simplify-tolerance", type=float, default=0.0)
    parser.add_argument("--min-road-area", type=float, default=5.0)
    parser.add_argument("--node-merge-tolerance", type=float, default=0.0)
    parser.add_argument("--bbox", help="Process minlon,minlat,maxlon,maxlat only.")
    parser.add_argument("--verbose", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
