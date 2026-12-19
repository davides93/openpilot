import json
import re
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

from opendbc.car import Bus
from opendbc.car.fingerprints import MIGRATION
from opendbc.car.values import PLATFORMS
from openpilot.tools.dbc.generate_dbc_map import generate_dbc_dict, render_header, render_json

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "generate_dbc_map.py"


class TestGenerateDbcMap(unittest.TestCase):
  def test_real_platforms_and_migration(self):
    dbc_map = generate_dbc_dict()
    assert len(dbc_map) > 0
    assert "MOCK" not in dbc_map

    # Bus.main platform (COMMA_BODY) is resolved via Bus.main without special-casing
    assert "COMMA_BODY" in dbc_map
    assert dbc_map["COMMA_BODY"] == PLATFORMS["COMMA_BODY"].config.dbc_dict[Bus.main]

    # Bus.party platform (Tesla) is resolved via Bus.party
    tesla_platforms = [p for p in PLATFORMS.values() if p != "MOCK" and Bus.pt not in p.config.dbc_dict and Bus.party in p.config.dbc_dict]
    assert len(tesla_platforms) > 0
    for platform in tesla_platforms:
      assert dbc_map[platform.name] == platform.config.dbc_dict[Bus.party]

    # MIGRATION entries inherit their target platform's DBC
    for fingerprint, car in MIGRATION.items():
      if str(car) in dbc_map:
        assert dbc_map[fingerprint] == dbc_map[str(car)]

  def test_synthetic_bus_priority_and_unknown_bus(self):
    def make_platform(name: str, dbc_dict: dict):
      return types.SimpleNamespace(name=name, config=types.SimpleNamespace(dbc_dict=dbc_dict))

    platforms = {
      "MOCK": "MOCK",
      "PT_CAR": make_platform("PT_CAR", {Bus.pt: "pt_dbc", Bus.main: "main_dbc"}),
      "MAIN_CAR": make_platform("MAIN_CAR", {Bus.main: "main_only_dbc", Bus.party: "party_dbc"}),
      "PARTY_CAR": make_platform("PARTY_CAR", {Bus.party: "party_only_dbc"}),
    }
    migration = {"OLD_MAIN_CAR": "MAIN_CAR", "MISSING_CAR": "NONEXISTENT"}

    result = generate_dbc_dict(platforms=platforms, migration=migration)
    assert result == {
      "PT_CAR": "pt_dbc",
      "MAIN_CAR": "main_only_dbc",
      "PARTY_CAR": "party_only_dbc",
      "OLD_MAIN_CAR": "main_only_dbc",
    }

    bad_platforms = {"BAD_CAR": make_platform("BAD_CAR", {Bus.cam: "cam_only_dbc"})}
    with self.assertRaises(ValueError):
      generate_dbc_dict(platforms=bad_platforms, migration={})

  def test_json_and_header_cli_outputs_match(self):
    with tempfile.TemporaryDirectory() as tmp:
      tmp_dir = Path(tmp)
      json_path = tmp_dir / "map.json"
      header_path = tmp_dir / "map.h"

      subprocess.run([sys.executable, str(SCRIPT_PATH), "--format", "json", "--out", str(json_path)], check=True)
      subprocess.run([sys.executable, str(SCRIPT_PATH), "--format", "header", "--out", str(header_path)], check=True)

      json_map = json.loads(json_path.read_text(encoding="utf-8"))
      header_text = header_path.read_text(encoding="utf-8")

      pairs = dict(re.findall(r'^\s*\{"([^"]+)", "([^"]+)"\},$', header_text, re.MULTILINE))
      assert pairs == json_map
      assert "dbc_for_car_fingerprint" in header_text
      assert json_path.read_text(encoding="utf-8") == render_json(json_map)
      assert header_text == render_header(json_map)


if __name__ == "__main__":
  unittest.main()
