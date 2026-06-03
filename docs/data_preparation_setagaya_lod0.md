# PLATEAU Setagaya 2023 LOD0 Building GeoJSON Preparation

This repository keeps the PLATEAU preprocessing step separate from any MeshXL model or training code. The script extracts 2D building footprints from the Setagaya 2023 CityGML package and writes a GeoJSON file for later urban morphology model training.

## Input Data

Place the PLATEAU Setagaya 2023 zip in the project root or pass an extracted PLATEAU directory. The current local package is:

```powershell
E:\CodexProjects\0509_Geojson\13112_setagaya-ku_pref_2023_citygml_2_op.zip
```

The script recursively scans zip members or directories and only processes CityGML-like building files such as `udx/bldg/*.gml`. It ignores non-CityGML assets such as 3D Tiles, MVT, OBJ, and glb.

## Install

```powershell
python -m pip install -r requirements.txt
```

## Run

Smoke test with the first 100 written buildings:

```powershell
python tools/plateau/extract_setagaya_lod0_to_geojson.py `
  --input 13112_setagaya-ku_pref_2023_citygml_2_op.zip `
  --output data/processed/setagaya_2023_lod0_buildings_limit100.geojson `
  --stats-output data/processed/setagaya_2023_lod0_buildings_limit100_stats.json `
  --target-crs EPSG:4326 `
  --limit 100 `
  --verbose
```

Full conversion:

```powershell
python tools/plateau/extract_setagaya_lod0_to_geojson.py `
  --input 13112_setagaya-ku_pref_2023_citygml_2_op.zip `
  --output data/processed/setagaya_2023_lod0_buildings.geojson `
  --stats-output data/processed/setagaya_2023_lod0_buildings_stats.json `
  --target-crs EPSG:4326
```

Optional spatial filtering:

```powershell
python tools/plateau/extract_setagaya_lod0_to_geojson.py `
  --input 13112_setagaya-ku_pref_2023_citygml_2_op.zip `
  --bbox 139.55,35.58,139.70,35.70
```

## Output Files

Default outputs:

- `data/processed/setagaya_2023_lod0_buildings.geojson`
- `data/processed/setagaya_2023_lod0_buildings_stats.json`

Each GeoJSON feature contains a 2D `Polygon` or `MultiPolygon` and properties including `gml_id`, `source_file`, `lod`, `geometry_source`, optional building attributes, measured geodesic `area_m2`, and centroid longitude/latitude.

## LOD0 Extraction Logic

For each `bldg:Building`, the script first looks for `bldg:lod0FootPrint`. If that is missing, it falls back to `bldg:lod0RoofEdge`. It intentionally ignores `lod1Solid`, `lod2Solid`, `lod2MultiSurface`, and other higher LOD geometry.

Polygon rings are closed if needed, adjacent duplicate points are removed, invalid polygons are repaired with Shapely where possible, and unrecoverable geometries are skipped. The stats JSON records skip counts.

## CRS And Coordinate Order

The script reads `srsName` from CityGML envelope and geometry nodes when available and uses `pyproj` for projected CRS conversion to the target CRS. Output defaults to `EPSG:4326` and GeoJSON coordinate order `[longitude, latitude]`.

PLATEAU CityGML may store geographic coordinates as `lat lon height`, including Setagaya 2023 files using `EPSG:6697`. The script detects Tokyo-area latitude/longitude pairs and swaps them to valid GeoJSON order. If input coordinates are projected, it transforms them to `EPSG:4326`.

## Use For 2D Urban Morphology Training

The resulting GeoJSON can be used as a building footprint layer for later preprocessing steps such as clipping to tiles, rasterization, graph construction, block-level aggregation, or vector tokenization. For model training, keep this file as the source 2D geometry layer and derive normalized training samples in separate scripts.
