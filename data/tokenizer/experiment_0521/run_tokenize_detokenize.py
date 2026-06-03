"""Single-patch building-only GeoJSON tokenizer/detokenizer experiment."""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from typing import Any

from shapely.geometry import MultiPolygon, Polygon, mapping, shape
from shapely.geometry.polygon import orient
from shapely.validation import make_valid


PATCH_SIZE = 256.0
COORD_BINS = 1024
MAX_VERTICES_PER_BUILDING = 20
MAX_SEQ_LEN = 7200
MIN_AREA = 1e-6

SPECIAL_TOKENS = {
    "PAD": 1024,
    "PATCH_BOS": 1025,
    "PATCH_EOS": 1026,
    "BUILDING_BOS": 1027,
    "BUILDING_EOS": 1028,
}
VOCAB_SIZE = 1029


@dataclass
class BuildingRecord:
    polygon: Polygon
    canonical_coords: list[tuple[float, float]]
    area_original: float
    source_feature_index: int
    source_part_index: int


def load_geojson(path: Path) -> dict[str, Any]:
    print(f"[load] reading {path}")
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if data.get("type") != "FeatureCollection":
        raise ValueError("Input must be a GeoJSON FeatureCollection.")
    return data


def remove_closing_and_duplicates(coords: list[tuple[float, float]]) -> list[tuple[float, float]]:
    clean: list[tuple[float, float]] = []
    for coord in coords:
        xy = (float(coord[0]), float(coord[1]))
        if not clean or xy != clean[-1]:
            clean.append(xy)
    if len(clean) > 1 and clean[0] == clean[-1]:
        clean.pop()
    return clean


def repair_geometry(geom):
    if geom is None or geom.is_empty:
        return None, False
    if geom.is_valid:
        return geom, False

    repaired = geom.buffer(0)
    if repaired is None or repaired.is_empty or not repaired.is_valid:
        repaired = make_valid(geom)
    if repaired is None or repaired.is_empty or not repaired.is_valid:
        return None, False
    return repaired, True


def iter_polygons(geom) -> list[Polygon]:
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        return [geom]
    if geom.geom_type == "MultiPolygon":
        return [part for part in geom.geoms if part.geom_type == "Polygon" and not part.is_empty]
    if hasattr(geom, "geoms"):
        polys: list[Polygon] = []
        for part in geom.geoms:
            polys.extend(iter_polygons(part))
        return polys
    return []


def polygon_from_exterior(poly: Polygon) -> Polygon | None:
    coords = remove_closing_and_duplicates(list(poly.exterior.coords))
    if len(coords) < 3:
        return None
    return Polygon(coords)


def canonicalize_polygon(poly: Polygon) -> tuple[Polygon | None, list[tuple[float, float]]]:
    exterior_only = polygon_from_exterior(poly)
    if exterior_only is None or exterior_only.is_empty:
        return None, []

    repaired, _ = repair_geometry(exterior_only)
    if repaired is None:
        return None, []
    polygons = iter_polygons(repaired)
    if not polygons:
        return None, []
    exterior_only = max(polygons, key=lambda p: p.area)
    if exterior_only.area <= MIN_AREA:
        return None, []

    ccw = orient(exterior_only, sign=1.0)
    coords = remove_closing_and_duplicates(list(ccw.exterior.coords))
    if len(coords) < 3:
        return None, []

    start_index = min(range(len(coords)), key=lambda i: (coords[i][1], coords[i][0]))
    canonical = coords[start_index:] + coords[:start_index]
    return Polygon(canonical), canonical


def simplify_to_vertex_limit(poly: Polygon) -> tuple[Polygon | None, list[tuple[float, float]]]:
    canonical_poly, coords = canonicalize_polygon(poly)
    if canonical_poly is None:
        return None, []
    if len(coords) <= MAX_VERTICES_PER_BUILDING:
        return canonical_poly, coords

    tolerances = [0.05, 0.1, 0.2, 0.35, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0, 8.0]
    for tolerance in tolerances:
        simplified = canonical_poly.simplify(tolerance, preserve_topology=True)
        repaired, _ = repair_geometry(simplified)
        for candidate in sorted(iter_polygons(repaired), key=lambda p: p.area, reverse=True):
            candidate_poly, candidate_coords = canonicalize_polygon(candidate)
            if (
                candidate_poly is not None
                and candidate_poly.is_valid
                and candidate_poly.area > MIN_AREA
                and len(candidate_coords) <= MAX_VERTICES_PER_BUILDING
            ):
                return candidate_poly, candidate_coords
    return None, []


def preprocess_geometries(data: dict[str, Any]) -> tuple[list[BuildingRecord], dict[str, Any]]:
    stats: dict[str, Any] = {
        "original_feature_count": len(data.get("features", [])),
        "polygon_count_after_explode": 0,
        "multipolygon_count": 0,
        "holes_ignored_count": 0,
        "invalid_fixed_count": 0,
        "invalid_skipped_count": 0,
        "skipped_invalid": 0,
        "skipped_too_many_vertices": 0,
        "empty_or_too_small_count": 0,
        "max_vertices_observed": 0,
    }
    records: list[BuildingRecord] = []
    original_areas: list[float] = []

    for feature_index, feature in enumerate(data.get("features", [])):
        raw_geom = feature.get("geometry")
        if raw_geom is None:
            stats["empty_or_too_small_count"] += 1
            continue

        geom = shape(raw_geom)
        if geom.geom_type == "MultiPolygon":
            stats["multipolygon_count"] += 1

        repaired, fixed = repair_geometry(geom)
        if repaired is None:
            stats["invalid_skipped_count"] += 1
            stats["skipped_invalid"] += 1
            continue
        if fixed:
            stats["invalid_fixed_count"] += 1

        polygons = iter_polygons(repaired)
        if not polygons:
            stats["empty_or_too_small_count"] += 1
            continue

        for part_index, poly in enumerate(polygons):
            stats["polygon_count_after_explode"] += 1
            if poly.is_empty or poly.area <= MIN_AREA:
                stats["empty_or_too_small_count"] += 1
                continue

            if len(poly.interiors) > 0:
                stats["holes_ignored_count"] += len(poly.interiors)

            exterior_coords = remove_closing_and_duplicates(list(poly.exterior.coords))
            stats["max_vertices_observed"] = max(stats["max_vertices_observed"], len(exterior_coords))
            original_areas.append(float(poly.area))

            canonical_poly, canonical_coords = simplify_to_vertex_limit(poly)
            if canonical_poly is None or len(canonical_coords) < 3:
                stats["skipped_too_many_vertices"] += 1
                continue

            records.append(
                BuildingRecord(
                    polygon=canonical_poly,
                    canonical_coords=canonical_coords,
                    area_original=float(poly.area),
                    source_feature_index=feature_index,
                    source_part_index=part_index,
                )
            )

    if original_areas:
        stats["min_area_original"] = min(original_areas)
        stats["mean_area_original"] = mean(original_areas)
        stats["max_area_original"] = max(original_areas)
    else:
        stats["min_area_original"] = None
        stats["mean_area_original"] = None
        stats["max_area_original"] = None

    print(f"[preprocess] encoded candidates before seq cap: {len(records)}")
    return records, stats


def sort_buildings(records: list[BuildingRecord]) -> list[BuildingRecord]:
    return sorted(
        records,
        key=lambda r: (
            r.polygon.centroid.y,
            r.polygon.centroid.x,
            r.polygon.area,
            tuple((round(x, 6), round(y, 6)) for x, y in r.canonical_coords),
        ),
    )


def infer_patch_origin(records: list[BuildingRecord]) -> tuple[float, float]:
    if not records:
        return 0.0, 0.0
    minx = min(record.polygon.bounds[0] for record in records)
    miny = min(record.polygon.bounds[1] for record in records)
    return float(minx), float(miny)


def infer_patch_origin_from_total_bounds(data: dict[str, Any]) -> tuple[float, float]:
    bounds = []
    for feature in data.get("features", []):
        raw_geom = feature.get("geometry")
        if raw_geom is None:
            continue
        geom = shape(raw_geom)
        if not geom.is_empty:
            bounds.append(geom.bounds)
    if not bounds:
        return 0.0, 0.0
    minx = min(item[0] for item in bounds)
    miny = min(item[1] for item in bounds)
    return float(minx), float(miny)


def quantize_coord(value: float) -> tuple[int, bool]:
    clamped = False
    if value < 0.0:
        value = 0.0
        clamped = True
    elif value > PATCH_SIZE:
        value = PATCH_SIZE
        clamped = True
    token = int(round((value / PATCH_SIZE) * (COORD_BINS - 1)))
    return max(0, min(COORD_BINS - 1, token)), clamped


def tokenize_patch(records: list[BuildingRecord], patch_origin: tuple[float, float]) -> tuple[list[int], list[BuildingRecord], dict[str, Any]]:
    print("[tokenize] converting polygons to patch-level coordinate tokens")
    tokens = [SPECIAL_TOKENS["PATCH_BOS"]]
    encoded_records: list[BuildingRecord] = []
    stats: dict[str, Any] = {
        "clamped_coordinate_count": 0,
        "skipped_due_to_max_seq_len": 0,
    }
    origin_x, origin_y = patch_origin

    sorted_records = sort_buildings(records)
    for index, record in enumerate(sorted_records):
        building_tokens = [SPECIAL_TOKENS["BUILDING_BOS"]]
        for x_global, y_global in record.canonical_coords:
            x_local = x_global - origin_x
            y_local = y_global - origin_y
            x_token, x_clamped = quantize_coord(x_local)
            y_token, y_clamped = quantize_coord(y_local)
            stats["clamped_coordinate_count"] += int(x_clamped) + int(y_clamped)
            building_tokens.extend([x_token, y_token])
        building_tokens.append(SPECIAL_TOKENS["BUILDING_EOS"])

        if len(tokens) + len(building_tokens) + 1 > MAX_SEQ_LEN:
            stats["skipped_due_to_max_seq_len"] = len(sorted_records) - index
            break

        tokens.extend(building_tokens)
        encoded_records.append(record)

    tokens.append(SPECIAL_TOKENS["PATCH_EOS"])
    stats["token_length_before_padding"] = len(tokens)
    if len(tokens) > MAX_SEQ_LEN:
        raise ValueError("Token sequence exceeded MAX_SEQ_LEN before padding.")
    pad_count = MAX_SEQ_LEN - len(tokens)
    tokens.extend([SPECIAL_TOKENS["PAD"]] * pad_count)
    stats["pad_count"] = pad_count
    stats["token_length_after_padding"] = len(tokens)
    stats["encoded_building_count"] = len(encoded_records)
    stats["mean_vertices_encoded"] = (
        mean(len(record.canonical_coords) for record in encoded_records) if encoded_records else None
    )
    return tokens, encoded_records, stats


def dequantize_coord(token: int) -> float:
    return float(token) / float(COORD_BINS - 1) * PATCH_SIZE


def detokenize_patch(tokens: list[int], patch_origin: tuple[float, float]) -> tuple[list[Polygon], dict[str, Any]]:
    print("[detokenize] reconstructing polygons from tokens")
    stats = {
        "detokenized_invalid_fixed_count": 0,
        "detokenized_invalid_skipped_count": 0,
    }
    origin_x, origin_y = patch_origin
    polygons: list[Polygon] = []

    try:
        position = tokens.index(SPECIAL_TOKENS["PATCH_BOS"]) + 1
    except ValueError as exc:
        raise ValueError("PATCH_BOS not found in token sequence.") from exc

    while position < len(tokens):
        token = tokens[position]
        if token in {SPECIAL_TOKENS["PATCH_EOS"], SPECIAL_TOKENS["PAD"]}:
            break
        if token != SPECIAL_TOKENS["BUILDING_BOS"]:
            position += 1
            continue

        position += 1
        coord_tokens: list[int] = []
        while position < len(tokens) and tokens[position] != SPECIAL_TOKENS["BUILDING_EOS"]:
            if tokens[position] in {SPECIAL_TOKENS["PATCH_EOS"], SPECIAL_TOKENS["PAD"]}:
                break
            coord_tokens.append(tokens[position])
            position += 1

        if position < len(tokens) and tokens[position] == SPECIAL_TOKENS["BUILDING_EOS"]:
            position += 1

        if len(coord_tokens) < 6 or len(coord_tokens) % 2 != 0:
            stats["detokenized_invalid_skipped_count"] += 1
            continue

        coords = []
        for x_token, y_token in zip(coord_tokens[0::2], coord_tokens[1::2], strict=True):
            if not (0 <= x_token < COORD_BINS and 0 <= y_token < COORD_BINS):
                stats["detokenized_invalid_skipped_count"] += 1
                coords = []
                break
            coords.append((origin_x + dequantize_coord(x_token), origin_y + dequantize_coord(y_token)))
        if len(coords) < 3:
            continue

        poly = Polygon(coords + [coords[0]])
        repaired, fixed = repair_geometry(poly)
        if repaired is None:
            stats["detokenized_invalid_skipped_count"] += 1
            continue
        if fixed:
            stats["detokenized_invalid_fixed_count"] += 1

        candidates = iter_polygons(repaired)
        if not candidates:
            stats["detokenized_invalid_skipped_count"] += 1
            continue
        polygons.append(max(candidates, key=lambda p: p.area))

    stats["reconstructed_building_count"] = len(polygons)
    return polygons, stats


def feature_collection(polygons: list[Polygon], crs: dict[str, Any] | None = None) -> dict[str, Any]:
    features = []
    for index, poly in enumerate(polygons):
        coords = list(poly.exterior.coords)
        if coords and coords[0] != coords[-1]:
            coords.append(coords[0])
            poly = Polygon(coords)
        features.append(
            {
                "type": "Feature",
                "properties": {"reconstructed_id": index},
                "geometry": mapping(poly),
            }
        )
    output: dict[str, Any] = {"type": "FeatureCollection", "name": "reconstructed_buildings"}
    if crs:
        output["crs"] = crs
    output["features"] = features
    return output


def compute_reconstruction_metrics(original_records: list[BuildingRecord], reconstructed: list[Polygon]) -> dict[str, Any]:
    pair_count = min(len(original_records), len(reconstructed))
    if pair_count == 0:
        return {
            "mean_area_error": None,
            "mean_iou_approx": None,
            "metrics_note": "No paired original/reconstructed polygons available.",
        }

    area_errors = []
    ious = []
    for original, recon in zip(original_records[:pair_count], reconstructed[:pair_count], strict=False):
        original_area = original.polygon.area
        area_errors.append(abs(recon.area - original_area))
        union_area = original.polygon.union(recon).area
        ious.append(original.polygon.intersection(recon).area / union_area if union_area > 0 else 0.0)

    return {
        "mean_area_error": mean(area_errors),
        "mean_iou_approx": mean(ious),
        "metrics_note": "Metrics compare sorted encoded polygons with reconstructed polygons after quantization.",
    }


def generate_report(
    input_path: Path,
    tokens_path: Path,
    geojson_path: Path,
    patch_origin: tuple[float, float],
    origin_source: str,
    preprocess_stats: dict[str, Any],
    tokenize_stats: dict[str, Any],
    detokenize_stats: dict[str, Any],
    metrics: dict[str, Any],
) -> dict[str, Any]:
    report = {
        "input_path": str(input_path),
        "output_tokens_path": str(tokens_path),
        "output_geojson_path": str(geojson_path),
        "patch_size": PATCH_SIZE,
        "coord_bins": COORD_BINS,
        "max_seq_len": MAX_SEQ_LEN,
        "vocab_size": VOCAB_SIZE,
        "patch_origin": [patch_origin[0], patch_origin[1]],
        "origin_source": origin_source,
    }
    if origin_source == "inferred_from_total_bounds":
        report["warning"] = (
            "Temporary inferred origin from sample_buildings.geojson total_bounds minx,miny; "
            "this may not equal the true 256m patch lower-left origin."
        )
    report.update(preprocess_stats)
    report.update(tokenize_stats)
    report.update(detokenize_stats)
    report.update(metrics)
    return report


def write_outputs(
    tokens_path: Path,
    geojson_path: Path,
    report_path: Path,
    summary_path: Path,
    tokens: list[int],
    patch_origin: tuple[float, float],
    reconstructed: list[Polygon],
    crs: dict[str, Any] | None,
    report: dict[str, Any],
) -> None:
    tokens_payload = {
        "tokens": tokens,
        "special_tokens": SPECIAL_TOKENS,
        "patch_size": PATCH_SIZE,
        "coord_bins": COORD_BINS,
        "max_seq_len": MAX_SEQ_LEN,
        "patch_origin": [patch_origin[0], patch_origin[1]],
        "vocab_size": VOCAB_SIZE,
    }
    with tokens_path.open("w", encoding="utf-8") as fh:
        json.dump(tokens_payload, fh, ensure_ascii=False, indent=2)
    with geojson_path.open("w", encoding="utf-8") as fh:
        json.dump(feature_collection(reconstructed, crs), fh, ensure_ascii=False)
    with report_path.open("w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)

    skipped = (
        report.get("skipped_too_many_vertices", 0)
        + report.get("skipped_invalid", 0)
        + report.get("empty_or_too_small_count", 0)
        + report.get("skipped_due_to_max_seq_len", 0)
    )
    summary_lines = [
        "Building-only tokenizer/detokenizer experiment completed.",
        f"Encoded buildings: {report.get('encoded_building_count')}",
        f"Reconstructed buildings: {report.get('reconstructed_building_count')}",
        f"Token length after padding: {report.get('token_length_after_padding')}",
        f"Skipped/failures recorded: {skipped}",
        f"Clamped coordinate values: {report.get('clamped_coordinate_count')}",
        f"Mean area error: {report.get('mean_area_error')}",
        f"Mean IoU approx: {report.get('mean_iou_approx')}",
        f"Warning: {report.get('warning')}" if report.get("warning") else "Warning: none",
    ]
    with summary_path.open("w", encoding="utf-8") as fh:
        fh.write("\n".join(summary_lines) + "\n")


def validate_tokens(tokens: list[int]) -> None:
    bad = [token for token in tokens if not (0 <= token < VOCAB_SIZE)]
    if bad:
        raise ValueError(f"Found token(s) outside vocab range: {bad[:10]}")
    if len(tokens) != MAX_SEQ_LEN:
        raise ValueError(f"Expected {MAX_SEQ_LEN} tokens after padding, got {len(tokens)}.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a single-patch building-only tokenization round trip.")
    parser.add_argument("--input", default="sample_buildings.geojson", help="Input building patch GeoJSON.")
    parser.add_argument("--tokens-output", default="tokens.json", help="Output token JSON.")
    parser.add_argument("--geojson-output", default="reconstructed_buildings.geojson", help="Output reconstructed GeoJSON.")
    parser.add_argument("--report-output", default="tokenization_report.json", help="Output report JSON.")
    parser.add_argument("--summary-output", default="comparison_summary.txt", help="Output text summary.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    base_dir = Path(__file__).resolve().parent
    input_path = Path(args.input)
    if not input_path.is_absolute():
        input_path = base_dir / input_path
    tokens_path = base_dir / args.tokens_output
    geojson_path = base_dir / args.geojson_output
    report_path = base_dir / args.report_output
    summary_path = base_dir / args.summary_output

    data = load_geojson(input_path)
    records, preprocess_stats = preprocess_geometries(data)
    records = sort_buildings(records)
    patch_origin = infer_patch_origin_from_total_bounds(data)
    origin_source = "inferred_from_total_bounds"

    tokens, encoded_records, tokenize_stats = tokenize_patch(records, patch_origin)
    validate_tokens(tokens)
    reconstructed, detokenize_stats = detokenize_patch(tokens, patch_origin)
    metrics = compute_reconstruction_metrics(encoded_records, reconstructed)
    report = generate_report(
        input_path=input_path,
        tokens_path=tokens_path,
        geojson_path=geojson_path,
        patch_origin=patch_origin,
        origin_source=origin_source,
        preprocess_stats=preprocess_stats,
        tokenize_stats=tokenize_stats,
        detokenize_stats=detokenize_stats,
        metrics=metrics,
    )
    write_outputs(
        tokens_path=tokens_path,
        geojson_path=geojson_path,
        report_path=report_path,
        summary_path=summary_path,
        tokens=tokens,
        patch_origin=patch_origin,
        reconstructed=reconstructed,
        crs=data.get("crs"),
        report=report,
    )
    print(f"[done] wrote {tokens_path}")
    print(f"[done] wrote {geojson_path}")
    print(f"[done] wrote {report_path}")


if __name__ == "__main__":
    main()
