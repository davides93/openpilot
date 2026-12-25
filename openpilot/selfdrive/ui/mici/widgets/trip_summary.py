from __future__ import annotations

import raylib_nb as rl

from openpilot.selfdrive.ui.lib.trip_stats import (
  TripStatsSnapshot,
  format_disengagements,
  format_distance,
  format_drives,
  format_duration,
  format_engagement_pct,
)
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel


class TripSummaryCardMici(Widget):
  """Horizontal-scroller card showing Last Drive and Lifetime trip stats on comma four."""

  BG_COLOR = rl.Color(36, 36, 40, 255)
  SUBTEXT_COLOR = rl.Color(255, 255, 255, int(255 * 0.72))

  def __init__(self, *, width: int = 420):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, width, 180))

    max_width = int(self._rect.width - 40)
    self._last_title = UnifiedLabel(tr("last drive"), 34, max_width=max_width, font_weight=FontWeight.DISPLAY, wrap_text=False)
    self._last_value = UnifiedLabel("", 28, max_width=max_width, text_color=self.SUBTEXT_COLOR,
                                    font_weight=FontWeight.ROMAN, wrap_text=False, scroll=True)
    self._lifetime_title = UnifiedLabel(tr("lifetime"), 34, max_width=max_width, font_weight=FontWeight.DISPLAY, wrap_text=False)
    self._lifetime_value = UnifiedLabel("", 28, max_width=max_width, text_color=self.SUBTEXT_COLOR,
                                        font_weight=FontWeight.ROMAN, wrap_text=False, scroll=True)
    self._refresh_text()

  @staticmethod
  def format_sections(snap: TripStatsSnapshot, is_metric: bool) -> tuple[str, str]:
    if snap.last_trip is None:
      last_text = tr("no drives yet")
    else:
      trip = snap.last_trip
      last_text = " · ".join([
        format_distance(trip.distance_m, is_metric),
        format_duration(trip.duration_s),
        format_engagement_pct(trip.engagement_pct),
        format_disengagements(trip.disengagements),
      ])

    life = snap.lifetime
    if life.drives == 0:
      lifetime_text = tr("no drives yet")
    else:
      lifetime_text = " · ".join([
        format_distance(life.distance_m, is_metric),
        format_duration(life.duration_s),
        format_engagement_pct(life.engagement_pct),
        format_drives(life.drives),
      ])
    return last_text, lifetime_text

  def _refresh_text(self) -> None:
    snap = ui_state.trip_stats.snapshot()
    last_text, lifetime_text = self.format_sections(snap, ui_state.is_metric)
    self._last_title.set_text(tr("last drive"))
    self._last_value.set_text(last_text)
    self._lifetime_title.set_text(tr("lifetime"))
    self._lifetime_value.set_text(lifetime_text)

  def _update_state(self):
    super()._update_state()
    self._refresh_text()

  def _layout(self):
    x = self._rect.x + 20
    self._last_title.set_position(x, self._rect.y + 14)
    self._last_value.set_position(x, self._rect.y + 52)
    self._lifetime_title.set_position(x, self._rect.y + 96)
    self._lifetime_value.set_position(x, self._rect.y + 134)

  def _render(self, rect: rl.Rectangle):
    rl.draw_rectangle_rounded(self._rect, 0.2, 20, self.BG_COLOR)
    for widget in (self._last_title, self._last_value, self._lifetime_title, self._lifetime_value):
      widget.render()
