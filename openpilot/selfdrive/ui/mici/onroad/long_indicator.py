from collections.abc import Callable
import numpy as np
import raylib_nb as rl
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.selfdrive.ui.mici.onroad import DIMMED_ICON_ALPHA
from openpilot.selfdrive.ui.mici.onroad.status import StatusFade
from openpilot.selfdrive.ui.ui_state import ui_state, UIStatus
from openpilot.system.ui.lib.application import gui_app, MousePos
from openpilot.system.ui.widgets import Widget

HIT_TOP_Y = 70
HIT_BOTTOM_Y = 172


class LongIndicator(Widget):
  def __init__(self, on_personality_changed: Callable[[int], None] | None = None):
    super().__init__()
    self._icons = [(self._texture('car', 40, 31), 96), (self._texture('distance_1', 33, 8), 123),
                   (self._texture('distance_2', 40, 9), 138), (self._texture('distance_3', 48, 10), 155)]
    self._lit_filters = [FirstOrderFilter(0.0, 0.1, 1 / gui_app.target_fps) for _ in self._icons]
    self._alpha_filter = FirstOrderFilter(np.zeros(2), 0.05, 1 / gui_app.target_fps)
    self._status = StatusFade(0.1)
    self._txt_speed_dial = self._texture('speed_dial', 56, 48)
    self._should_draw = self._has_lead = False
    self._tap_enabled = False
    self._tap_consumed = False
    self._on_personality_changed = on_personality_changed
    self.set_enabled(self._can_tap)

  @staticmethod
  def _texture(name: str, width: int, height: int) -> rl.Texture:
    return gui_app.texture(f'icons_mici/longitudinal/{name}.png', width, height, keep_aspect_ratio=False)

  def _can_tap(self) -> bool:
    return bool(ui_state.has_longitudinal_control and self._should_draw and self._tap_enabled)

  @property
  def _hit_rect(self) -> rl.Rectangle:
    base = super()._hit_rect
    top = min(base.y + HIT_TOP_Y, base.y + base.height)
    bottom = min(base.y + HIT_BOTTOM_Y, base.y + base.height)
    return rl.Rectangle(base.x, top, base.width, max(0.0, bottom - top))

  def set_should_draw(self, should_draw: bool):
    self._should_draw = should_draw

  def set_tap_enabled(self, tap_enabled: bool):
    self._tap_enabled = tap_enabled

  def set_has_lead(self, has_lead: bool):
    self._has_lead = has_lead

  def consume_tap(self) -> bool:
    consumed, self._tap_consumed = self._tap_consumed, False
    return consumed

  def _handle_mouse_release(self, mouse_pos: MousePos) -> None:
    if not self._can_tap():
      return
    self._tap_consumed = True
    new_personality = ui_state.cycle_personality()
    if new_personality is not None and self._on_personality_changed is not None:
      self._on_personality_changed(new_personality)

  def _render(self, rect: rl.Rectangle) -> None:
    long = ui_state.has_longitudinal_control
    dial_alpha, icons_alpha = self._alpha_filter.update(np.array([not long, long]) * self._should_draw).tolist()
    disengaged = min(1.0, self._status.weight(UIStatus.DISENGAGED) + self._status.weight(UIStatus.LATERAL_ONLY))
    dial_rect = rl.Rectangle(rect.x - 2, rect.y, rect.width, rect.height)
    self._draw_centered(self._txt_speed_dial, dial_rect, 120, (0.9 - (0.9 - DIMMED_ICON_ALPHA) * disengaged) * dial_alpha)

    personality = ui_state.active_personality()
    lit_alpha = 0.9 + (0.63 - 0.9) * disengaged
    for i, ((txt, y), f) in enumerate(zip(self._icons, self._lit_filters, strict=True)):
      lit = f.update(self._has_lead if i == 0 else i <= personality + 1)
      self._draw_centered(txt, rect, y, (0.35 + (lit_alpha - 0.35) * lit) * icons_alpha)

  @staticmethod
  def _draw_centered(texture: rl.Texture, rect: rl.Rectangle, y: float, alpha: float) -> None:
    pos = rl.Vector2(rect.x + (rect.width - texture.width) / 2, rect.y + y - texture.height / 2)
    rl.draw_texture_ex(texture, pos, 0.0, 1.0, rl.Color(255, 255, 255, round(255 * alpha)))
