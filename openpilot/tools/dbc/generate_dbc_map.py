#!/usr/bin/env python3
import argparse
import json
from collections.abc import Mapping
from typing import Any

from opendbc.car import Bus
from opendbc.car.fingerprints import MIGRATION
from opendbc.car.values import PLATFORMS


def generate_dbc_dict(platforms: Mapping[str, Any] = PLATFORMS,
                      migration: Mapping[str, Any] = MIGRATION) -> dict[str, str]:
  dbc_map: dict[str, str] = {}
  for platform in platforms.values():
    if platform != "MOCK":
      if Bus.pt in platform.config.dbc_dict:
        dbc_map[platform.name] = platform.config.dbc_dict[Bus.pt]
      elif Bus.main in platform.config.dbc_dict:
        dbc_map[platform.name] = platform.config.dbc_dict[Bus.main]
      elif Bus.party in platform.config.dbc_dict:
        dbc_map[platform.name] = platform.config.dbc_dict[Bus.party]
      else:
        raise ValueError(f"Unknown main bus type for platform {platform.name}")

  for fingerprint, car in migration.items():
    car_key = str(car)
    if car_key in dbc_map:
      dbc_map[fingerprint] = dbc_map[car_key]

  return dbc_map


def render_json(dbc_map: Mapping[str, str]) -> str:
  return json.dumps(dict(sorted(dbc_map.items())), indent=2)


def render_header(dbc_map: Mapping[str, str]) -> str:
  lines = [
    "#pragma once",
    "",
    "#include <string_view>",
    "#include <utility>",
    "",
    "inline constexpr std::pair<std::string_view, std::string_view> kCarFingerprintToDbc[] = {",
  ]
  lines.extend(f'  {{"{fingerprint}", "{dbc}"}},' for fingerprint, dbc in sorted(dbc_map.items()))
  lines.extend([
    "};",
    "",
    "inline std::string_view dbc_for_car_fingerprint(std::string_view fingerprint) {",
    "  for (const auto &[car_fingerprint, dbc] : kCarFingerprintToDbc) {",
    "    if (car_fingerprint == fingerprint) return dbc;",
    "  }",
    "  return {};",
    "}",
    "",
  ])
  return "\n".join(lines)


def main() -> None:
  parser = argparse.ArgumentParser(
    description="Generate mapping for all car fingerprints to DBC names",
    formatter_class=argparse.ArgumentDefaultsHelpFormatter,
  )
  parser.add_argument("--out", required=True, help="Output filepath")
  parser.add_argument("--format", choices=("json", "header"), default="json", help="Output format")
  args = parser.parse_args()

  dbc_map = generate_dbc_dict()
  content = render_json(dbc_map) if args.format == "json" else render_header(dbc_map)
  with open(args.out, "w") as f:
    f.write(content)
  print(f"Generated and written to {args.out}")


if __name__ == "__main__":
  main()
