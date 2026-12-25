#!/usr/bin/env python3
from typing import NamedTuple
import raylib_nb as rl
import select
import sys

from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.text import wrap_text
from openpilot.system.ui.widgets import Widget

# Constants
if gui_app.big_ui():
  PROGRESS_BAR_WIDTH = 1000
  PROGRESS_BAR_HEIGHT = 20
  TEXTURE_SIZE = 360
  MIN_TEXTURE_SIZE = 160
  WRAPPED_SPACING = 50
  CENTERED_SPACING = 150
  MARGIN_H = 100
  MARGIN_V = 20
  FONT_SIZE = 96
  LINE_HEIGHT = 128
else:
  PROGRESS_BAR_WIDTH = 268
  PROGRESS_BAR_HEIGHT = 10
  TEXTURE_SIZE = 140
  MIN_TEXTURE_SIZE = 60
  WRAPPED_SPACING = 10
  CENTERED_SPACING = 20
  MARGIN_H = 40
  MARGIN_V = 8
  FONT_SIZE = 28
  LINE_HEIGHT = 38
DEGREES_PER_SECOND = 360.0  # one full rotation per second
DARKGRAY = rl.Color(55, 55, 55, 255)


def clamp(value, min_value, max_value):
  return max(min(value, max_value), min_value)


class SpinnerLayout(NamedTuple):
  icon_size: float
  center_y: float
  content_y: float


def compute_spinner_layout(
  rect: rl.Rectangle,
  num_lines: int,
  *,
  texture_size: float | None = None,
  min_texture_size: float | None = None,
  wrapped_spacing: float | None = None,
  centered_spacing: float | None = None,
  line_height: float | None = None,
  margin_v: float | None = None,
) -> SpinnerLayout:
  texture_size = TEXTURE_SIZE if texture_size is None else texture_size
  min_texture_size = MIN_TEXTURE_SIZE if min_texture_size is None else min_texture_size
  wrapped_spacing = WRAPPED_SPACING if wrapped_spacing is None else wrapped_spacing
  centered_spacing = CENTERED_SPACING if centered_spacing is None else centered_spacing
  line_height = LINE_HEIGHT if line_height is None else line_height
  margin_v = MARGIN_V if margin_v is None else margin_v

  if num_lines > 0:
    spacing = wrapped_spacing
    text_height = num_lines * line_height
    available_icon_height = rect.height - 2.0 * margin_v - spacing - text_height
    icon_size = clamp(available_icon_height, min_texture_size, texture_size)
    total_height = icon_size + spacing + text_height
    center_y = rect.y + (rect.height - total_height) / 2.0 + icon_size / 2.0
    center_y = max(center_y, rect.y + icon_size / 2.0)
  else:
    spacing = centered_spacing
    icon_size = texture_size
    center_y = rect.y + rect.height / 2.0
    center_y = max(center_y, rect.y + icon_size / 2.0)

  content_y = center_y + icon_size / 2.0 + spacing
  return SpinnerLayout(icon_size=icon_size, center_y=center_y, content_y=content_y)


class Spinner(Widget):
  def __init__(self):
    super().__init__()
    self._comma_texture = gui_app.texture("images/spinner_comma.png", TEXTURE_SIZE, TEXTURE_SIZE)
    self._spinner_texture = gui_app.texture("images/spinner_track.png", TEXTURE_SIZE, TEXTURE_SIZE, alpha_premultiply=True)
    self._rotation = 0.0
    self._progress: int | None = None
    self._wrapped_lines: list[str] = []

  def set_text(self, text: str) -> None:
    if text.isdigit():
      self._progress = clamp(int(text), 0, 100)
      self._wrapped_lines = []
    else:
      self._progress = None
      self._wrapped_lines = wrap_text(text, FONT_SIZE, gui_app.width - MARGIN_H)

  def _render(self, rect: rl.Rectangle):
    layout = compute_spinner_layout(rect, len(self._wrapped_lines))
    y_pos = layout.content_y

    center = rl.Vector2(rect.x + rect.width / 2.0, layout.center_y)
    src_rect = rl.Rectangle(0, 0, TEXTURE_SIZE, TEXTURE_SIZE)
    dest_rect = rl.Rectangle(center.x, center.y, layout.icon_size, layout.icon_size)
    origin = rl.Vector2(layout.icon_size / 2.0, layout.icon_size / 2.0)

    delta_time = rl.get_frame_time()
    self._rotation = (self._rotation + DEGREES_PER_SECOND * delta_time) % 360.0

    # Draw rotating spinner and static comma logo
    rl.draw_texture_pro(self._spinner_texture, src_rect, dest_rect, origin, self._rotation, rl.WHITE)
    rl.draw_texture_pro(self._comma_texture, src_rect, dest_rect, origin, 0.0, rl.WHITE)

    # Display the progress bar or text based on user input
    if self._progress is not None:
      bar = rl.Rectangle(center.x - PROGRESS_BAR_WIDTH / 2.0, y_pos, PROGRESS_BAR_WIDTH, PROGRESS_BAR_HEIGHT)
      rl.draw_rectangle_rounded(bar, 1, 10, DARKGRAY)

      bar.width *= self._progress / 100.0
      rl.draw_rectangle_rounded(bar, 1, 10, rl.WHITE)
    elif self._wrapped_lines:
      for i, line in enumerate(self._wrapped_lines):
        text_size = measure_text_cached(gui_app.font(), line, FONT_SIZE)
        rl.draw_text_ex(gui_app.font(), line, rl.Vector2(center.x - text_size.x / 2, y_pos + i * LINE_HEIGHT),
                        FONT_SIZE, 0.0, rl.WHITE)


def _read_stdin():
  """Non-blocking read of available lines from stdin."""
  lines = []
  while True:
    rlist, _, _ = select.select([sys.stdin], [], [], 0.0)
    if not rlist:
      break
    line = sys.stdin.readline().strip()
    if line == "":
      break
    lines.append(line)
  return lines


def main():
  gui_app.init_window("Spinner")
  spinner = Spinner()
  for _ in gui_app.render():
    text_list = _read_stdin()
    if text_list:
      spinner.set_text(text_list[-1])

    spinner.render(rl.Rectangle(0, 0, gui_app.width, gui_app.height))


if __name__ == "__main__":
  main()
