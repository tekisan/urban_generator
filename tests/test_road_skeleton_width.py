import json
import subprocess
import sys
from pathlib import Path

from pyproj import Transformer
from shapely.geometry import box, mapping
from shapely.ops import transform, unary_union


ROOT = Path(__file__).resolve().parents[1]


def projected_polygon_to_wgs84(geom):
    transformer = Transformer.from_crs("EPSG:6677", "EPSG:4326", always_xy=True)
    return transform(transformer.transform, geom)


def write_roads_fixture(path: Path):
    horizontal = box(0, -5, 100, 5)
    vertical = box(45, -5, 55, 55)
    t_road = projected_polygon_to_wgs84(unary_union([horizontal, vertical]))
    data = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": mapping(t_road),
                "properties": {"source": "test"},
            }
        ],
    }
    path.write_text(json.dumps(data), encoding="utf-8")


def test_road_skeleton_edges_nodes_and_width(tmp_path):
    roads = tmp_path / "roads.geojson"
    edges = tmp_path / "edges.geojson"
    nodes = tmp_path / "nodes.geojson"
    debug = tmp_path / "debug.geojson"
    stats = tmp_path / "stats.json"
    write_roads_fixture(roads)

    subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools/plateau/extract_road_skeleton_width.py"),
            "--roads",
            str(roads),
            "--output-edges",
            str(edges),
            "--output-nodes",
            str(nodes),
            "--output-debug",
            str(debug),
            "--stats-output",
            str(stats),
            "--resolution",
            "1",
            "--padding",
            "5",
            "--min-segment-length",
            "3",
            "--min-road-area",
            "1",
        ],
        check=True,
    )

    edge_data = json.loads(edges.read_text(encoding="utf-8"))
    node_data = json.loads(nodes.read_text(encoding="utf-8"))
    assert edge_data["features"]
    assert node_data["features"]
    assert edge_data["features"][0]["geometry"]["type"] == "LineString"
    assert node_data["features"][0]["geometry"]["type"] == "Point"
    assert len(edge_data["features"][0]["geometry"]["coordinates"][0]) == 2
    assert len(node_data["features"][0]["geometry"]["coordinates"]) == 2

    widths = [f["properties"]["width_m"] for f in edge_data["features"]]
    assert all(width > 0 for width in widths)
    assert min(widths) >= 6
    assert max(widths) <= 16
    for feature in edge_data["features"]:
        assert "width_m" in feature["properties"]
        assert feature["properties"]["source"] == "road_polygon_skeleton"

    stats_data = json.loads(stats.read_text(encoding="utf-8"))
    assert stats_data["edge_count"] > 0
    assert stats_data["node_count"] > 0
