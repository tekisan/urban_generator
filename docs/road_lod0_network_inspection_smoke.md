# Road LOD0 Network Inspection

Input: `13112_setagaya-ku_pref_2023_citygml_2_op.zip`
Output GeoJSON: `data\processed\setagaya_2023_road_lod0_network_smoke.geojson`

## Finding

No `tran:lod0Network` was found in the scanned Setagaya 2023 transportation CityGML.

## Coverage

- road_features_seen: `180`
- roads_with_lod0Network: `0`
- coverage: `0.000000`
- lod0_network_geometries_extracted: `0`
- features_written: `0`
- total_length_m: `0.0`

## CRS And Geometry

- detected_crs_values: `{'http://www.opengis.net/def/crs/EPSG/0/6697': 2}`
- coordinate_order_assumption: `Tokyo lat/lon pairs are swapped to GeoJSON lon/lat; projected CRS uses pyproj.`
- output_crs: `EPSG:4326`
- bounds: `None`
- geometry_type_counts: `{}`

## Road Polygon Sanity Check

- road polygon feature count: `84685`
- road polygon total area m2: `14103463.753532894`
- lod0 network feature count: `0`
- network bounds overlaps polygon bounds: `False`

## Recommendation

Use road polygon skeletonization for road structure tokens; do not treat skeleton output as official PLATEAU network.

## Full Run Command

```powershell
python tools/plateau/inspect_extract_road_lod0_network.py `
  --input 13112_setagaya-ku_pref_2023_citygml_2_op.zip `
  --output data/processed/setagaya_2023_road_lod0_network.geojson `
  --stats-output data/processed/setagaya_2023_road_lod0_network_stats.json `
  --report-output docs/road_lod0_network_inspection.md `
  --target-crs EPSG:4326 `
  --verbose
```
