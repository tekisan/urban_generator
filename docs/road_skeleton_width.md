# Road Skeleton And Width Tokens

Road polygons describe occupied road space, but a city morphology token stream usually needs road structure: centerline connectivity plus approximate width. This step converts the Setagaya road polygon layer into a skeleton graph where edges are centerline-like polylines and `width_m` encodes the local road-space width.

## Algorithm

1. Read `data/processed/setagaya_2023_roads.geojson` in `EPSG:4326`.
2. Optionally clip to `--bbox minlon,minlat,maxlon,maxlat`.
3. Project to `EPSG:6677`, suitable for meter-based Tokyo-area processing.
4. Clean polygons, remove invalid/empty geometries, drop too-small polygons, and dissolve road surfaces with `unary_union`.
5. Rasterize the dissolved road polygon at `--resolution` meters with `--padding`.
6. Run `skimage.morphology.skeletonize` or `medial_axis`.
7. Use the distance transform of the road mask to estimate local width: `distance_to_boundary * 2`.
8. Build an 8-neighbor skeleton pixel graph. Pixels with degree not equal to 2 become nodes; degree-2 chains become edges.
9. Remove short edges using `--min-segment-length`.
10. Write edges, nodes, debug layer, and stats back in `EPSG:4326`.

## CLI

```powershell
python tools/plateau/extract_road_skeleton_width.py `
  --roads data/processed/setagaya_2023_roads.geojson `
  --output-edges data/processed/setagaya_2023_road_skeleton_edges.geojson `
  --output-nodes data/processed/setagaya_2023_road_skeleton_nodes.geojson `
  --output-debug data/processed/setagaya_2023_road_skeleton_debug.geojson `
  --stats-output data/processed/setagaya_2023_road_skeleton_stats.json `
  --resolution 1.0 `
  --padding 10 `
  --min-segment-length 5 `
  --simplify-tolerance 0.5 `
  --min-road-area 5 `
  --skeleton-method skeletonize `
  --verbose
```

Recommended smoke test:

```powershell
python tools/plateau/extract_road_skeleton_width.py `
  --roads data/processed/setagaya_2023_roads.geojson `
  --output-edges data/processed/setagaya_2023_road_skeleton_edges_smoke.geojson `
  --output-nodes data/processed/setagaya_2023_road_skeleton_nodes_smoke.geojson `
  --output-debug data/processed/setagaya_2023_road_skeleton_debug_smoke.geojson `
  --stats-output data/processed/setagaya_2023_road_skeleton_stats_smoke.json `
  --bbox 139.610,35.611,139.625,35.617 `
  --resolution 1.0 `
  --padding 10 `
  --min-segment-length 5 `
  --simplify-tolerance 0.5 `
  --min-road-area 5 `
  --skeleton-method skeletonize `
  --verbose
```

## Parameters

- `--resolution`: raster cell size in meters. Smaller values improve detail but increase memory and runtime.
- `--padding`: meters added around the projected processing bounds.
- `--min-segment-length`: removes short skeleton edges in meters.
- `--max-segment-points`: optionally decimates long edge polylines.
- `--skeleton-method`: `skeletonize` or `medial_axis`.
- `--simplify-tolerance`: simplifies dissolved road polygons in projected meters before rasterization.
- `--min-road-area`: drops small polygons in square meters.
- `--bbox`: clips processing to a lon/lat box for smoke tests or tiled runs.
- `--node-merge-tolerance`: accepted by the CLI, but currently conservative; topology is left snapped to raster centers.

## Outputs

- `setagaya_2023_road_skeleton_edges.geojson`: centerline graph edges with `length_m`, `width_m`, width summary values, and node references.
- `setagaya_2023_road_skeleton_nodes.geojson`: graph nodes with degree and projected coordinates.
- `setagaya_2023_road_skeleton_debug.geojson`: QGIS debug layer with `layer_type` values `original_road_boundary`, `skeleton_edge`, and `skeleton_node`.
- `setagaya_2023_road_skeleton_stats.json`: raster shape, skeleton pixels, graph counts, connected components, length totals, width percentiles, and skipped geometry counts.

## Interpreting `width_m`

`width_m` is the median of `2 * distance_to_boundary` sampled along an edge's skeleton pixels. It is an approximate road-space width, not a surveyed carriageway width. `width_mean_m`, `width_min_m`, and `width_max_m` are also included for diagnostics.

## QGIS Check

Load the original road polygon GeoJSON and the debug GeoJSON. Style `debug.geojson` by `layer_type`: boundary as gray lines, skeleton edges as colored lines, and skeleton nodes as points. The skeleton should lie inside road polygons and `width_m` should be larger on wide corridors or intersections.

## Current Limits

- Raster resolution controls positional and width precision.
- Intersections can produce short spurs or small node clusters.
- Full Setagaya at 1 m resolution may require substantial memory; prefer `--bbox` or a tiled workflow.
- Road polygon topology issues propagate into the skeleton.
- Width is approximate and derived from polygon distance transform.

## Suggested Next Step

For training tokenization, process roads tile by tile, clip buildings and road skeleton to the same tile frame, normalize coordinates to local meters, and encode each road edge as a structure token with endpoints, polyline shape, length, and width statistics.
