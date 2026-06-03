import json
import subprocess
import sys
from pathlib import Path


def test_extracts_lod0_footprint_to_2d_polygon(tmp_path):
    fixture = tmp_path / "udx" / "bldg"
    fixture.mkdir(parents=True)
    gml = fixture / "sample_bldg_op.gml"
    gml.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<core:CityModel
  xmlns:core="http://www.opengis.net/citygml/2.0"
  xmlns:bldg="http://www.opengis.net/citygml/building/2.0"
  xmlns:gml="http://www.opengis.net/gml">
  <gml:boundedBy>
    <gml:Envelope srsName="http://www.opengis.net/def/crs/EPSG/0/6697" srsDimension="3">
      <gml:lowerCorner>35.60 139.60 0</gml:lowerCorner>
      <gml:upperCorner>35.61 139.61 0</gml:upperCorner>
    </gml:Envelope>
  </gml:boundedBy>
  <core:cityObjectMember>
    <bldg:Building gml:id="bldg_test_001">
      <bldg:class>3001</bldg:class>
      <bldg:usage>461</bldg:usage>
      <bldg:measuredHeight uom="m">10.5</bldg:measuredHeight>
      <bldg:lod0FootPrint>
        <gml:MultiSurface>
          <gml:surfaceMember>
            <gml:Polygon>
              <gml:exterior>
                <gml:LinearRing>
                  <gml:posList>35.6000 139.6000 0 35.6000 139.6010 0 35.6010 139.6010 0 35.6010 139.6000 0</gml:posList>
                </gml:LinearRing>
              </gml:exterior>
            </gml:Polygon>
          </gml:surfaceMember>
        </gml:MultiSurface>
      </bldg:lod0FootPrint>
    </bldg:Building>
  </core:cityObjectMember>
</core:CityModel>
""",
        encoding="utf-8",
    )
    output = tmp_path / "out.geojson"
    stats = tmp_path / "stats.json"
    script = Path(__file__).resolve().parents[1] / "tools" / "plateau" / "extract_setagaya_lod0_to_geojson.py"

    subprocess.run(
        [
            sys.executable,
            str(script),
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
    assert len(data["features"]) == 1
    feature = data["features"][0]
    assert feature["geometry"]["type"] == "Polygon"
    assert len(feature["geometry"]["coordinates"][0][0]) == 2
    assert feature["geometry"]["coordinates"][0][0] == [139.6, 35.6]
    assert feature["properties"]["gml_id"] == "bldg_test_001"
    assert feature["properties"]["lod"] == "0"
    assert feature["properties"]["geometry_source"] == "lod0FootPrint"
