import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_extracts_road_polygon(tmp_path):
    fixture = tmp_path / "udx" / "tran"
    fixture.mkdir(parents=True)
    gml = fixture / "sample_tran_op.gml"
    gml.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<core:CityModel xmlns:core="http://www.opengis.net/citygml/2.0"
  xmlns:tran="http://www.opengis.net/citygml/transportation/2.0"
  xmlns:gml="http://www.opengis.net/gml">
  <gml:boundedBy>
    <gml:Envelope srsName="http://www.opengis.net/def/crs/EPSG/0/6697" srsDimension="3">
      <gml:lowerCorner>35.60 139.60 0</gml:lowerCorner>
      <gml:upperCorner>35.61 139.61 0</gml:upperCorner>
    </gml:Envelope>
  </gml:boundedBy>
  <core:cityObjectMember>
    <tran:Road gml:id="road_001">
      <tran:class>1040</tran:class>
      <tran:function>9020</tran:function>
      <tran:lod1MultiSurface>
        <gml:MultiSurface>
          <gml:surfaceMember>
            <gml:Polygon>
              <gml:exterior>
                <gml:LinearRing>
                  <gml:posList>35.6000 139.6000 0 35.6000 139.6010 0 35.6010 139.6010 0 35.6010 139.6000 0 35.6000 139.6000 0</gml:posList>
                </gml:LinearRing>
              </gml:exterior>
            </gml:Polygon>
          </gml:surfaceMember>
        </gml:MultiSurface>
      </tran:lod1MultiSurface>
    </tran:Road>
  </core:cityObjectMember>
</core:CityModel>
""",
        encoding="utf-8",
    )
    output = tmp_path / "roads.geojson"
    stats = tmp_path / "roads_stats.json"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools/plateau/extract_setagaya_roads_to_geojson.py"),
            "--input",
            str(tmp_path),
            "--output",
            str(output),
            "--stats-output",
            str(stats),
        ],
        check=True,
    )
    data = json.loads(output.read_text(encoding="utf-8"))
    feature = data["features"][0]
    assert feature["geometry"]["type"] == "Polygon"
    assert len(feature["geometry"]["coordinates"][0][0]) == 2
    assert feature["properties"]["gml_id"] == "road_001"
    assert feature["properties"]["source_file"].endswith("sample_tran_op.gml")
    assert feature["properties"]["geometry_source"] == "lod1MultiSurface"


def test_extracts_terrain_envelope_boundary(tmp_path):
    fixture = tmp_path / "udx" / "dem"
    fixture.mkdir(parents=True)
    gml = fixture / "sample_dem_op.gml"
    gml.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<core:CityModel xmlns:core="http://www.opengis.net/citygml/2.0"
  xmlns:dem="http://www.opengis.net/citygml/relief/2.0"
  xmlns:gml="http://www.opengis.net/gml">
  <gml:boundedBy>
    <gml:Envelope srsName="http://www.opengis.net/def/crs/EPSG/0/6697" srsDimension="3">
      <gml:lowerCorner>35.60 139.60 0</gml:lowerCorner>
      <gml:upperCorner>35.61 139.62 0</gml:upperCorner>
    </gml:Envelope>
  </gml:boundedBy>
  <core:cityObjectMember>
    <dem:ReliefFeature gml:id="relief_001">
      <dem:reliefComponent>
        <dem:TINRelief>
          <dem:tin>
            <gml:TriangulatedSurface>
              <gml:trianglePatches>
                <gml:Triangle>
                  <gml:exterior>
                    <gml:LinearRing>
                      <gml:posList>35.600 139.600 0 35.600 139.610 0 35.610 139.600 0 35.600 139.600 0</gml:posList>
                    </gml:LinearRing>
                  </gml:exterior>
                </gml:Triangle>
              </gml:trianglePatches>
            </gml:TriangulatedSurface>
          </dem:tin>
        </dem:TINRelief>
      </dem:reliefComponent>
    </dem:ReliefFeature>
  </core:cityObjectMember>
</core:CityModel>
""",
        encoding="utf-8",
    )
    output = tmp_path / "terrain.geojson"
    stats = tmp_path / "terrain_stats.json"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools/plateau/extract_setagaya_terrain_to_geojson.py"),
            "--input",
            str(tmp_path),
            "--output",
            str(output),
            "--stats-output",
            str(stats),
            "--mode",
            "envelope",
        ],
        check=True,
    )
    data = json.loads(output.read_text(encoding="utf-8"))
    feature = data["features"][0]
    assert feature["geometry"]["type"] == "Polygon"
    assert len(feature["geometry"]["coordinates"][0][0]) == 2
    assert feature["properties"]["gml_id"] == "relief_001"
    assert feature["properties"]["source_file"].endswith("sample_dem_op.gml")
    assert feature["properties"]["geometry_source"] == "boundedBy.Envelope"
