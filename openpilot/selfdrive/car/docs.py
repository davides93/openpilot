#!/usr/bin/env python3
import argparse
import html
import os
from string import Template

from openpilot.common.basedir import BASEDIR
from opendbc.car.docs import get_all_car_docs, get_all_footnotes
from opendbc.car.docs_definitions import Column, Star, SupportType

CARS_MD_OUT = os.path.join(BASEDIR, "docs", "CARS.md")
CARS_MD_TEMPLATE = os.path.join(BASEDIR, "openpilot/selfdrive", "car", "CARS_template.md")

FOOTNOTE_TAG = '[<sup>{}</sup>](#footnotes)'
STAR_ALT_TEXT = {
  Star.FULL: "Full support",
  Star.HALF: "Partial support",
  Star.EMPTY: "Not supported",
}
STAR_ICON = '![{alt}](assets/icon-star-{{}}.svg)'
VIDEO_ICON = '<a href="{{}}" target="_blank"><img height="18px" src="assets/icon-youtube.svg" alt="{alt}" /></a>'


def _star_icon(item: object) -> str:
  alt = STAR_ALT_TEXT[item] if isinstance(item, Star) else "Support level"
  return STAR_ICON.format(alt=alt)


def _video_icon(car_name: str, column: Column) -> str:
  alt = html.escape(f"{car_name} {column.value}", quote=True).replace("{", "{{").replace("}", "}}")
  return VIDEO_ICON.format(alt=alt)


def _format_hardware_cell(cell: str, car_name: str) -> str:
  escaped_name = html.escape(car_name, quote=True)
  return (
    cell.replace(">Buy Here</a>", f">Buy Here for {escaped_name}</a>")
    .replace("<summary>Parts</summary>", f'<summary aria-label="Parts for {escaped_name}">Parts</summary>')
    .replace("<summary>Tools</summary>", f'<summary aria-label="Tools for {escaped_name}">Tools</summary>')
  )


def _build_cars_table(upstream_cars) -> tuple[str, str, str]:
  columns = list(Column)
  header_cells = [col.value for col in columns]
  table_header = "|" + "|".join(header_cells) + "|"

  # First three columns left-aligned (---), remaining centered (:---:)
  sep_parts = ["---"] * min(3, len(columns)) + [":---:"] * max(0, len(columns) - 3)
  table_separator = "|" + "|".join(sep_parts) + "|"

  rows = []
  for car_docs in upstream_cars:
    cells = []
    for column in columns:
      cell = car_docs.get_column(column, _star_icon(car_docs.row[column]), _video_icon(car_docs.name, column), FOOTNOTE_TAG)
      if column == Column.HARDWARE:
        cell = _format_hardware_cell(cell, car_docs.name)
      cells.append(cell)
    rows.append("|" + "|".join(cells) + "|")
  table_rows = "\n".join(rows) + ("\n" if rows else "")

  return table_header, table_separator, table_rows


def generate_cars_md(all_car_docs, template_fn: str, **kwargs) -> str:
  del kwargs  # kept for call-site compatibility

  upstream_cars = [c for c in all_car_docs if c.support_type == SupportType.UPSTREAM]
  table_header, table_separator, table_rows = _build_cars_table(upstream_cars)

  footnotes = [fn.value.text.replace('</br>', '') for fn in get_all_footnotes()]
  footnotes_md = "\n".join(
    f"{i}. {text}"
    for i, text in enumerate(footnotes, start=1)
  ) + ("\n" if footnotes else "")

  with open(template_fn) as f:
    template = Template(f.read())

  return template.substitute(
    supported_count=len(upstream_cars),
    table_header=table_header,
    table_separator=table_separator,
    table_rows=table_rows,
    footnotes=footnotes_md,
  )


if __name__ == "__main__":
  parser = argparse.ArgumentParser(description="Auto generates supported cars documentation",
                                   formatter_class=argparse.ArgumentDefaultsHelpFormatter)

  parser.add_argument("--template", default=CARS_MD_TEMPLATE, help="Override default template filename")
  parser.add_argument("--out", default=CARS_MD_OUT, help="Override default generated filename")
  args = parser.parse_args()

  with open(args.out, 'w') as f:
    f.write(generate_cars_md(get_all_car_docs(), args.template))
  print(f"Generated and written to {args.out}")
