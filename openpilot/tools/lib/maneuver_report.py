import argparse
import base64
from collections.abc import Callable, Iterable, Sequence
import io
import os
from pathlib import Path
import pprint
from typing import Any
import webbrowser

import matplotlib.pyplot as plt

from openpilot.common.hardware.hw import Paths
from openpilot.common.utils import tabulate
from openpilot.tools.lib.logreader import LogReader

SUMMARY_PLACEHOLDER = '{ summary }'


def format_car_params(CP: Any) -> str:
  return pprint.pformat({k: v for k, v in CP.to_dict().items() if not k.endswith('DEPRECATED')}, indent=2)


def parse_report_args(description: str, argv: Sequence[str] | None = None) -> argparse.Namespace:
  parser = argparse.ArgumentParser(description=description)
  parser.add_argument('route', type=str, help='Route name (e.g. 00000000--5f742174be)')
  parser.add_argument('description', type=str, nargs='?')
  return parser.parse_args(argv)


def load_route_logreader(route: str, *, only_union_types: bool = False) -> LogReader:
  if '/' in route or '|' in route:
    return LogReader(route, only_union_types=only_union_types)
  segs = [seg for seg in os.listdir(Paths.log_root()) if route in seg]
  return LogReader([os.path.join(Paths.log_root(), seg, 'rlog.zst') for seg in segs], only_union_types=only_union_types)


def segment_maneuvers(msgs: Iterable[Any], is_active: Callable[[str], bool]) -> list[tuple[str, list[list[Any]]]]:
  maneuvers: list[tuple[str, list[list[Any]]]] = []
  active_prev = False
  description_prev = None

  for msg in msgs:
    if msg.which() == 'alertDebug':
      active = is_active(msg.alertDebug.alertText1)
      if active and not active_prev:
        if msg.alertDebug.alertText2 == description_prev:
          maneuvers[-1][1].append([])
        else:
          maneuvers.append((msg.alertDebug.alertText2, [[]]))
        description_prev = maneuvers[-1][0]
      active_prev = active

    if active_prev:
      maneuvers[-1][1][-1].append(msg)

  return maneuvers


def build_report_header(title: str, platform: str, route: str, description: str | None, CP: Any, ID: Any) -> list[str]:
  builder = [
    "<style>summary { cursor: pointer; }\n td, th { padding: 8px; } </style>\n",
    f"<h1>{title}</h1>\n",
    f"<h3>{platform}</h3>\n",
    f"<h3>{route}</h3>\n",
    f"<h3>{ID.gitCommit}, {ID.gitBranch}, {ID.gitRemote}</h3>\n",
  ]
  if description is not None:
    builder.append(f"<h3>Description: {description}</h3>\n")
  builder.append(f"<details><summary><h3 style='display: inline-block;'>CarParams</h3></summary><pre>{format_car_params(CP)}</pre></details>\n")
  builder.append(SUMMARY_PLACEHOLDER)
  return builder


def format_run_header(run: int, maneuver_valid: bool) -> str:
  _open = 'open' if maneuver_valid else ''
  title = f'Run #{int(run)+1}' + (' <span style="color: red">(invalid maneuver!)</span>' if not maneuver_valid else '')
  return f"<details {_open}><summary><h3 style='display: inline-block;'>{title}</h3></summary>\n"


def figure_to_webp_html(fig: Any) -> str:
  buffer = io.BytesIO()
  fig.savefig(buffer, format='webp')
  plt.close(fig)
  buffer.seek(0)
  return f"<img src='data:image/webp;base64,{base64.b64encode(buffer.getvalue()).decode()}' style='width:100%; max-width:800px;'>\n"


def format_cross_time_stats(times: Sequence[float]) -> list[float]:
  if not times:
    return []
  return [round(sum(times) / len(times), 2), round(min(times), 2), round(max(times), 2)]


def insert_summary_table(builder: list[str], table: list[list[Any]], headers: Sequence[str]) -> None:
  summary = [
    "<h2>Summary</h2>\n",
    tabulate(table, headers=list(headers), tablefmt='html', numalign='left') + '\n',
  ]
  sum_idx = builder.index(SUMMARY_PLACEHOLDER)
  builder[sum_idx:sum_idx + 1] = summary


def write_report(output_dir: Path, platform: str, route: str, html_parts: Sequence[str]) -> Path:
  output_dir.mkdir(exist_ok=True)
  output_fn = output_dir / f"{platform}_{route.replace('/', '_')}.html"
  with open(output_fn, "w") as f:
    f.write(''.join(html_parts))
  print(f"\nOpening report: {output_fn}\n")
  webbrowser.open_new_tab(str(output_fn))
  return output_fn
