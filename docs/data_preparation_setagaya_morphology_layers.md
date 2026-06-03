# Setagaya 2023 Morphology Layer Preparation

This preprocessing step prepares three 2D vector layers from the local PLATEAU Setagaya 2023 CityGML package:

- Building footprints from `bldg:Building` LOD0 geometry.
- Road surfaces from `tran:Road`, `tran:TrafficArea`, and `tran:AuxiliaryTrafficArea`.
- Terrain/background geometry from `dem:ReliefFeature` DEM files.

The scripts are independent utilities under `tools/plateau/` and do not modify MeshXL model or training code.

## Input

The local PLATEAU zip is expected at:

```powershell
E:\CodexProjects\0509_Geojson\13112_setagaya-ku_pref_2023_citygml_2_op.zip
```

Each extractor also accepts an already extracted PLATEAU directory.

## Commands

Install dependencies:

```powershell
python -m pip install -r requirements.txt
```

Run each layer:

```powershell
python tools/plateau/extract_setagaya_lod0_to_geojson.py `
  --input 13112_setagaya-ku_pref_2023_citygml_2_op.zip `
  --output data/processed/setagaya_2023_lod0_buildings.geojson `
  --stats-output data/processed/setagaya_2023_lod0_buildings_stats.json

python tools/plateau/extract_setagaya_roads_to_geojson.py `
  --input 13112_setagaya-ku_pref_2023_citygml_2_op.zip `
  --output data/processed/setagaya_2023_roads.geojson `
  --stats-output data/processed/setagaya_2023_roads_stats.json

python tools/plateau/extract_setagaya_terrain_to_geojson.py `
  --input 13112_setagaya-ku_pref_2023_citygml_2_op.zip `
  --output data/processed/setagaya_2023_terrain.geojson `
  --stats-output data/processed/setagaya_2023_terrain_stats.json `
  --mode envelope
```

Run the unified entry point:

```powershell
python tools/plateau/extract_setagaya_morphology_layers.py `
  --input 13112_setagaya-ku_pref_2023_citygml_2_op.zip `
  --skip-existing-buildings `
  --terrain-mode envelope
```

For smoke tests, add `--limit 100` to the building and road commands. Terrain envelope mode emits one boundary feature per DEM file, so it naturally stays small.

## Outputs

- `data/processed/setagaya_2023_lod0_buildings.geojson`
- `data/processed/setagaya_2023_roads.geojson`
- `data/processed/setagaya_2023_terrain.geojson`
- `data/processed/setagaya_2023_lod0_buildings_stats.json`
- `data/processed/setagaya_2023_roads_stats.json`
- `data/processed/setagaya_2023_terrain_stats.json`
- `data/processed/setagaya_2023_morphology_layers_stats.json`

All GeoJSON files are written in `EPSG:4326` with coordinates in GeoJSON order `[longitude, latitude]`.

## Extraction Logic

Buildings use `bldg:lod0FootPrint` first and fall back to `bldg:lod0RoofEdge`. Higher LOD solids and surfaces are ignored.

Road extraction scans `udx/tran/*.gml` and related transportation names. It reads `tran:Road`, `tran:TrafficArea`, and `tran:AuxiliaryTrafficArea`, preferring polygonal surfaces such as `lod1MultiSurface`. If only line geometry exists, it writes `LineString` or `MultiLineString`.

Terrain extraction scans `udx/dem/*.gml` and relief/terrain names. The default `--mode envelope` writes a lightweight terrain/background boundary from each DEM file's `gml:Envelope`. This is intentional because the Setagaya DEM CityGML files contain a very large TIN, and writing every triangle would produce a heavy layer that is not needed as a 2D urban morphology background. The optional `--mode hull` parses `dem:ReliefFeature` TIN vertices and writes a convex hull per relief feature.

## CRS And Geometry

The scripts read `srsName` from envelope or geometry nodes when present and use `pyproj` for conversion to the target CRS. Setagaya 2023 PLATEAU files use `EPSG:6697` and store geographic coordinates as latitude/longitude/height. The scripts detect Tokyo-area coordinate pairs and swap them to GeoJSON `[lon, lat]`.

All layers drop Z values, close polygon rings, remove adjacent duplicate coordinates, repair invalid polygons where possible, skip empty geometries, and record bounds, CRS, skip counts, and geometry type counts in stats JSON.

## Use In Tokenization

Use the three layers as separate semantic channels:

- Buildings: obstacle/footprint polygons and morphology primitives.
- Roads: circulation corridors and block separators.
- Terrain/background: study-area mask or spatial context boundary.

A later tokenization step can clip these layers to tiles, normalize coordinates to a local tile frame, encode each geometry type with a layer token, and preserve per-feature attributes such as area, length, centroid, and source class/function codes.
