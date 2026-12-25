from __future__ import annotations

import raylib_nb as rl

from openpilot.selfdrive.ui.lib.trip_stats import (
  TripStatsSnapshot,
  format_disengagements,
  format_distance,
  format_drives,
  format_duration,
  format_engagement_pct,
  format_since_month,
  format_trip_timestamp,
)
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, MousePos, TextAlignment, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label


class TripSummaryWidget(Widget):
  """Compact post-drive summary card for comma 3X offroad home screen."""

  BG_COLOR = rl.Color(51, 51, 51, 255)
  PRESSED_BG_COLOR = rl.Color(66, 66, 66, 255)
  PILL_BG_COLOR = rl.Color(30, 30, 32, 255)
  PILL_ACTIVE_COLOR = rl.Color(74, 74, 78, 255)
  PILL_BORDER_COLOR = rl.Color(78, 78, 84, 255)
  DIVIDER_COLOR = rl.Color(78, 78, 84, 255)
  MUTED_COLOR = rl.Color(160, 160, 170, 255)
  ENGAGED_GREEN = rl.Color(71, 226, 102, 255)

  def __init__(self):
    super().__init__()
    self._show_lifetime: bool = False
    self._last_drive_tab_rect = rl.Rectangle(0, 0, 0, 0)
    self._lifetime_tab_rect = rl.Rectangle(0, 0, 0, 0)

  @property
  def show_lifetime(self) -> bool:
    return self._show_lifetime

  def toggle_view(self) -> None:
    self._show_lifetime = not self._show_lifetime

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)
    snap = ui_state.trip_stats.snapshot()
    if snap.last_trip is None and snap.lifetime.drives == 0:
      return

    pt = rl.Vector2(mouse_pos.x, mouse_pos.y)
    if rl.check_collision_point_rec(pt, self._last_drive_tab_rect):
      self._show_lifetime = False
    elif rl.check_collision_point_rec(pt, self._lifetime_tab_rect):
      self._show_lifetime = True
    else:
      self.toggle_view()

  def _get_display_content(self, snap: TripStatsSnapshot, is_metric: bool) -> tuple[str, str, str, str, str]:
    use_lifetime = self._show_lifetime or snap.last_trip is None
    if not use_lifetime and snap.last_trip is not None:
      trip = snap.last_trip
      title = tr("Last Drive")
      distance_str = format_distance(trip.distance_m, is_metric)
      duration_str = format_duration(trip.duration_s)
      engaged_str = format_engagement_pct(trip.engagement_pct)
      footer = format_disengagements(trip.disengagements)
      ts_str = format_trip_timestamp(trip.ended_at)
      if ts_str:
        footer = f"{footer} · {ts_str}"
      return title, distance_str, duration_str, engaged_str, footer

    life = snap.lifetime
    title = tr("Lifetime")
    distance_str = format_distance(life.distance_m, is_metric)
    duration_str = format_duration(life.duration_s)
    engaged_str = format_engagement_pct(life.engagement_pct)
    footer = format_drives(life.drives)
    since_str = format_since_month(life.since)
    if since_str:
      footer = f"{footer} · {since_str}"
    return title, distance_str, duration_str, engaged_str, footer

  @staticmethod
  def _fit_font_size(font: rl.Font, text: str, max_width: float, base_size: int, min_size: int = 24) -> int:
    size = base_size
    while size > min_size and measure_text_cached(font, text, size).x > max_width:
      size -= 2
    return size

  def _render(self, rect: rl.Rectangle):
    bg_color = self.PRESSED_BG_COLOR if self.is_pressed else self.BG_COLOR
    rl.draw_rectangle_rounded(rect, 0.06, 20, bg_color)

    snap = ui_state.trip_stats.snapshot()
    if snap.last_trip is None and snap.lifetime.drives == 0:
      self._last_drive_tab_rect = rl.Rectangle(0, 0, 0, 0)
      self._lifetime_tab_rect = rl.Rectangle(0, 0, 0, 0)
      self._render_empty(rect)
      return

    pad_x = 44
    pad_y = 30
    x = rect.x + pad_x
    y = rect.y + pad_y
    inner_w = rect.width - 2 * pad_x

    title, distance_str, duration_str, engaged_str, footer = self._get_display_content(snap, ui_state.is_metric)
    show_lifetime = self._show_lifetime or snap.last_trip is None

    # Top row: Title (left) + Segmented pill toggle (right)
    title_font = gui_app.font(FontWeight.SEMI_BOLD)
    rl.draw_text_ex(title_font, title, rl.Vector2(x, y + 6), 40, 0, rl.WHITE)

    pill_font = gui_app.font(FontWeight.MEDIUM)
    pill_font_size = 24
    last_label = tr("Last Drive")
    life_label = tr("Lifetime")
    tab_pad_x = 20
    last_size = measure_text_cached(pill_font, last_label, pill_font_size)
    life_size = measure_text_cached(pill_font, life_label, pill_font_size)
    last_w = last_size.x + 2 * tab_pad_x
    life_w = life_size.x + 2 * tab_pad_x
    pill_pad = 5
    pill_h = 52
    pill_w = last_w + life_w + 2 * pill_pad
    pill_x = rect.x + rect.width - pad_x - pill_w
    pill_y = y

    pill_rect = rl.Rectangle(pill_x, pill_y, pill_w, pill_h)
    rl.draw_rectangle_rounded(pill_rect, 1.0, 20, self.PILL_BG_COLOR)
    rl.draw_rectangle_rounded_lines_ex(pill_rect, 1.0, 20, 1.5, self.PILL_BORDER_COLOR)

    self._last_drive_tab_rect = rl.Rectangle(pill_x + pill_pad, pill_y + pill_pad, last_w, pill_h - 2 * pill_pad)
    self._lifetime_tab_rect = rl.Rectangle(pill_x + pill_pad + last_w, pill_y + pill_pad, life_w, pill_h - 2 * pill_pad)

    active_rect = self._lifetime_tab_rect if show_lifetime else self._last_drive_tab_rect
    rl.draw_rectangle_rounded(active_rect, 1.0, 20, self.PILL_ACTIVE_COLOR)

    rl.draw_text_ex(
      pill_font,
      last_label,
      rl.Vector2(
        self._last_drive_tab_rect.x + (self._last_drive_tab_rect.width - last_size.x) / 2,
        self._last_drive_tab_rect.y + (self._last_drive_tab_rect.height - last_size.y) / 2,
      ),
      pill_font_size,
      0,
      rl.WHITE if not show_lifetime else self.MUTED_COLOR,
    )
    rl.draw_text_ex(
      pill_font,
      life_label,
      rl.Vector2(
        self._lifetime_tab_rect.x + (self._lifetime_tab_rect.width - life_size.x) / 2,
        self._lifetime_tab_rect.y + (self._lifetime_tab_rect.height - life_size.y) / 2,
      ),
      pill_font_size,
      0,
      rl.WHITE if show_lifetime else self.MUTED_COLOR,
    )

    # Middle row: 3 metrics (Distance, Duration, Engaged)
    bold_font = gui_app.font(FontWeight.BOLD)
    label_font = gui_app.font(FontWeight.MEDIUM)
    col_gap = 16
    col_w = (inner_w - 2 * col_gap) / 3.0
    metrics_y = rect.y + 132
    base_val_size = 52

    metrics = (
      (distance_str, tr("Distance"), rl.WHITE),
      (duration_str, tr("Duration"), rl.WHITE),
      (engaged_str, tr("Engaged"), self.ENGAGED_GREEN),
    )
    for idx, (val_text, lbl_text, val_color) in enumerate(metrics):
      col_x = x + idx * (col_w + col_gap)
      val_size = self._fit_font_size(bold_font, val_text, col_w - 4, base_val_size)
      val_y = metrics_y + (base_val_size - val_size) * 0.72
      rl.draw_text_ex(bold_font, val_text, rl.Vector2(col_x, val_y), val_size, 0, val_color)
      rl.draw_text_ex(label_font, lbl_text, rl.Vector2(col_x, metrics_y + 62), 26, 0, self.MUTED_COLOR)

    # Footer row with subtle top divider
    divider_y = rect.y + rect.height - 82
    rl.draw_line_ex(rl.Vector2(x, divider_y), rl.Vector2(x + inner_w, divider_y), 1.5, self.DIVIDER_COLOR)
    footer_rect = rl.Rectangle(x, divider_y + 14, inner_w, 46)
    gui_label(footer_rect, footer, 28, self.MUTED_COLOR, font_weight=FontWeight.NORMAL)

  def _render_empty(self, rect: rl.Rectangle):
    pad_x = 44
    pad_y = 30
    x = rect.x + pad_x
    y = rect.y + pad_y
    inner_w = rect.width - 2 * pad_x

    title_font = gui_app.font(FontWeight.SEMI_BOLD)
    rl.draw_text_ex(title_font, tr("Last Drive"), rl.Vector2(x, y + 6), 40, 0, rl.WHITE)

    center_y = rect.y + rect.height * 0.45
    gui_label(
      rl.Rectangle(x, center_y - 24, inner_w, 48),
      tr("No drives recorded yet"),
      36,
      rl.WHITE,
      font_weight=FontWeight.MEDIUM,
      alignment=TextAlignment.CENTER,
    )
    gui_label(
      rl.Rectangle(x, center_y + 30, inner_w, 44),
      tr("Complete a drive to see your trip summary"),
      26,
      self.MUTED_COLOR,
      font_weight=FontWeight.NORMAL,
      alignment=TextAlignment.CENTER,
    )
