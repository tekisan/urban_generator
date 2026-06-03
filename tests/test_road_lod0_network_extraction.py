import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "plateau" / "inspect_extract_road_lod0_network.py"


def run_script(input_dir: Path, output: Path, stats: Path, report: Path):
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--input",
            str(input_dir),
            "--output",
            str(output),
            "--stats-output",
            str(stats),
            "--report-output",
            str(report),
        ],
        check=True,
    )


def test_extracts_lod0_network_linestring(tmp_path):
    tran = tmp_path / "udx" / "tran"
    tran.mkdir(parents=True)
    (tran / "sample_tran_op.gml").write_text(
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
    <tran:Road gml:id="road_network_001">
      <tran:class>1040</tran:class>
      <tran:function>9020</tran:function>
      <tran:lod0Network>
        <gml:GeometricComplex>
          <gml:element>
            <gml:LineString>
              <gml:posList>35.6000 139.6000 0 35.6010 139.6010 0</gml:posList>
            </gml:LineString>
          </gml:element>
        </gml:GeometricComplex>
      </tran:lod0Network>
    </tran:Road>
  </core:cityObjectMember>
</core:CityModel>
""",
        encoding="utf-8",
    )
    output = tmp_path / "network.geojson"
    stats = tmp_path / "stats.json"
    report = tmp_path / "report.md"
    run_script(tmp_path, output, stats, report)

    data = json.loads(output.read_text(encoding="utf-8"))
    assert len(data["features"]) == 1
    feature = data["features"][0]
    assert feature["geometry"]["type"] == "LineString"
    assert len(feature["geometry"]["coordinates"][0]) == 2
    assert feature["geometry"]["coordinates"][0] == [139.6, 35.6]
    assert feature["properties"]["gml_id"] == "road_network_001"
    assert feature["properties"]["lod"] == "0"
    assert feature["properties"]["geometry_source"] == "tran:lod0Network"


def test_no_lod0_network_counts_skip_and_writes_empty(tmp_path):
    tran = tmp_path / "udx" / "tran"
    tran.mkdir(parents=True)
    (tran / "sample_tran_op.gml").write_text(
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
    <tran:Road gml:id="road_no_network_001">
      <tran:lod1MultiSurface />
    </tran:Road>
  </core:cityObjectMember>
</core:CityModel>
""",
        encoding="utf-8",
    )
    output = tmp_path / "network.geojson"
    stats = tmp_path / "stats.json"
    report = tmp_path / "report.md"
    run_script(tmp_path, output, stats, report)

    data = json.loads(output.read_text(encoding="utf-8"))
    stats_data = json.loads(stats.read_text(encoding="utf-8"))
    assert data["features"] == []
    assert stats_data["road_features_seen"] == 1
    assert stats_data["roads_with_lod0Network"] == 0
    assert stats_data["skipped_no_lod0Network"] == 1
