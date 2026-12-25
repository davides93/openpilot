import raylib_nb as rl

from openpilot.selfdrive.controls.lib.longitudinal_planner import (
  SPEED_LIMIT_OFFSET_FIXED,
  SPEED_LIMIT_OFFSET_PERCENTAGE,
)
from openpilot.selfdrive.ui.layouts.settings.initial_cruise_speed import (
  RepeatButton,
  STEP_BUTTON_WIDTH,
  VALUE_FONT_SIZE,
)
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, TextAlignment
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets.label import gui_label
from openpilot.system.ui.widgets.list_view import ItemAction, BUTTON_HEIGHT

SPEED_LIMIT_OFFSET_MIN = -15
SPEED_LIMIT_OFFSET_MAX = 25


def clamp_speed_limit_offset(offset: int) -> int:
  return max(SPEED_LIMIT_OFFSET_MIN, min(SPEED_LIMIT_OFFSET_MAX, int(offset)))


def get_speed_limit_offset_options() -> tuple[list[int], int]:
  options = list(range(SPEED_LIMIT_OFFSET_MIN, SPEED_LIMIT_OFFSET_MAX + 1))
  clamped = clamp_speed_limit_offset(ui_state.speed_limit_offset)
  return options, clamped - SPEED_LIMIT_OFFSET_MIN


def set_speed_limit_offset(offset: int) -> None:
  ui_state.params.put("SpeedLimitOffset", clamp_speed_limit_offset(offset), block=True)
  ui_state.update_params()


def format_speed_limit_offset(offset: int, offset_type: int, is_metric: bool) -> str:
  sign = "+" if offset > 0 else ""
  if offset_type == SPEED_LIMIT_OFFSET_PERCENTAGE:
    return f"{sign}{offset}%"
  unit = tr("km/h") if is_metric else tr("mph")
  return f"{sign}{offset} {unit}"


def format_speed_limit_assist_badge(offset: int, offset_type: int) -> str:
  if offset == 0:
    return tr("ASSIST")
  sign = "+" if offset > 0 else ""
  suffix = "%" if offset_type == SPEED_LIMIT_OFFSET_PERCENTAGE else ""
  return f"{tr('ASSIST')} {sign}{offset}{suffix}"


class SpeedLimitOffsetControl(ItemAction):
  def __init__(self):
    super().__init__(width=580)
    self._options, self._selected_idx = get_speed_limit_offset_options()

    self._decrease = self._child(RepeatButton("-", lambda: self._adjust_offset(-1), VALUE_FONT_SIZE))
    self._increase = self._child(RepeatButton("+", lambda: self._adjust_offset(1), VALUE_FONT_SIZE))
    self._decrease.set_enabled(lambda: self.enabled and self._selected_idx > 0)
    self._increase.set_enabled(lambda: self.enabled and self._selected_idx < len(self._options) - 1)
    self._decrease.set_touch_valid_callback(self._touch_valid)
    self._increase.set_touch_valid_callback(self._touch_valid)

  def refresh(self):
    self._options, self._selected_idx = get_speed_limit_offset_options()

  def _adjust_offset(self, step: int):
    new_idx = max(0, min(len(self._options) - 1, self._selected_idx + step))
    if new_idx != self._selected_idx:
      self._selected_idx = new_idx
      set_speed_limit_offset(self._options[self._selected_idx])

  def _render(self, rect):
    y = rect.y + (rect.height - BUTTON_HEIGHT) / 2
    self._decrease.render(rl.Rectangle(rect.x, y, STEP_BUTTON_WIDTH, BUTTON_HEIGHT))
    self._increase.render(rl.Rectangle(rect.x + rect.width - STEP_BUTTON_WIDTH, y, STEP_BUTTON_WIDTH, BUTTON_HEIGHT))
    text = format_speed_limit_offset(self._options[self._selected_idx], ui_state.speed_limit_offset_type, ui_state.is_metric)
    gui_label(
      rl.Rectangle(rect.x + STEP_BUTTON_WIDTH, y, rect.width - 2 * STEP_BUTTON_WIDTH, BUTTON_HEIGHT),
      text,
      VALUE_FONT_SIZE,
      color=rl.WHITE if self.enabled else rl.GRAY,
      font_weight=FontWeight.MEDIUM,
      alignment=TextAlignment.CENTER,
    )


__all__ = [
  "SPEED_LIMIT_OFFSET_FIXED",
  "SPEED_LIMIT_OFFSET_MAX",
  "SPEED_LIMIT_OFFSET_MIN",
  "SPEED_LIMIT_OFFSET_PERCENTAGE",
  "SpeedLimitOffsetControl",
  "clamp_speed_limit_offset",
  "format_speed_limit_assist_badge",
  "format_speed_limit_offset",
  "get_speed_limit_offset_options",
  "set_speed_limit_offset",
]
