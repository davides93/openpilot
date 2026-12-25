from collections.abc import Callable
import time
import raylib_nb as rl

from openpilot.common.params import Params
from openpilot.common.qrcode import make_texture
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.lib.vehicle_diagnostics import (
  DrivingAlertRecord,
  RecognitionStatus,
  VehicleDiagnosticsSnapshot,
  clear_recent_driving_alerts,
  collect_vehicle_diagnostics,
  dismiss_car_unrecognized_alert,
  format_alert_route,
  format_alert_timestamp,
)
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, MousePos, TextAlignment, TextAlignmentVertical, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.scroll_panel import GuiScrollPanel
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.wrap_text import wrap_text
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label

BG_OUTER = rl.Color(14, 14, 17, 255)
BG_CONTAINER = rl.Color(27, 27, 30, 255)
BG_CARD = rl.Color(31, 31, 34, 255)
BG_BUTTON = rl.Color(53, 52, 56, 255)
BG_BUTTON_PRESSED = rl.Color(74, 73, 78, 255)
BG_BUTTON_DISABLED = rl.Color(39, 39, 42, 255)
BG_PRIMARY_BTN = rl.Color(255, 255, 255, 255)
BG_PRIMARY_BTN_PRESSED = rl.Color(226, 226, 226, 255)

BORDER_COLOR = rl.Color(68, 71, 72, 255)
TEXT_PRIMARY = rl.Color(228, 225, 230, 255)
TEXT_SECONDARY = rl.Color(196, 199, 200, 255)
TEXT_MUTED = rl.Color(142, 145, 146, 255)
TEXT_ON_PRIMARY = rl.Color(26, 28, 28, 255)

AMBER_TEXT = rl.Color(255, 185, 95, 255)
AMBER_BORDER = rl.Color(255, 185, 95, 115)
AMBER_SEVERITY = rl.Color(238, 152, 0, 255)
RED_SEVERITY = rl.Color(255, 122, 115, 255)
GREEN_TEXT = rl.Color(70, 211, 105, 255)
GREEN_BORDER = rl.Color(70, 211, 105, 115)

ECU_ROW_HEIGHT = 56
ALERT_ROW_HEIGHT = 112
SNAPSHOT_REFRESH_INTERVAL_S = 1.0


class _TabButton(Widget):
  def __init__(
    self,
    text: str | Callable[[], str],
    *,
    is_active: Callable[[], bool],
    font_size: int = 30,
    click_callback: Callable[[], None] | None = None,
  ):
    super().__init__()
    self._text = text
    self._is_active = is_active
    self._font_size = font_size
    if click_callback is not None:
      self.set_click_callback(click_callback)

  @property
  def text(self) -> str:
    return self._text if isinstance(self._text, str) else self._text()

  def _render(self, rect: rl.Rectangle):
    active = self._is_active()
    roundness = min(0.28, 18.0 / max(min(rect.width, rect.height), 1.0))
    if active:
      rl.draw_rectangle_rounded(rect, roundness, 10, BG_BUTTON)
      fg = TEXT_PRIMARY
      weight = FontWeight.SEMI_BOLD
    else:
      if self.is_pressed:
        rl.draw_rectangle_rounded(rect, roundness, 10, BG_BUTTON_DISABLED)
      fg = TEXT_SECONDARY
      weight = FontWeight.MEDIUM

    gui_label(
      rect,
      self.text,
      font_size=self._font_size,
      color=fg,
      font_weight=weight,
      alignment=TextAlignment.CENTER,
      alignment_vertical=TextAlignmentVertical.MIDDLE,
      elide_right=True,
    )


class _TouchButton(Widget):
  def __init__(
    self,
    text: str | Callable[[], str],
    *,
    primary: bool = False,
    font_size: int = 38,
    click_callback: Callable[[], None] | None = None,
  ):
    super().__init__()
    self._text = text
    self._primary = primary
    self._font_size = font_size
    if click_callback is not None:
      self.set_click_callback(click_callback)

  @property
  def text(self) -> str:
    if isinstance(self._text, str):
      return self._text
    return self._text()

  def _render(self, rect: rl.Rectangle):
    roundness = min(0.3, 24.0 / max(min(rect.width, rect.height), 1.0))
    if self._primary:
      bg = BG_PRIMARY_BTN_PRESSED if (self.is_pressed and self.enabled) else BG_PRIMARY_BTN
      fg = TEXT_ON_PRIMARY
    elif not self.enabled:
      bg = BG_BUTTON_DISABLED
      fg = TEXT_MUTED
    else:
      bg = BG_BUTTON_PRESSED if self.is_pressed else BG_BUTTON
      fg = TEXT_PRIMARY

    rl.draw_rectangle_rounded(rect, roundness, 12, bg)
    gui_label(
      rect,
      self.text,
      font_size=self._font_size,
      color=fg,
      font_weight=FontWeight.SEMI_BOLD,
      alignment=TextAlignment.CENTER,
      alignment_vertical=TextAlignmentVertical.MIDDLE,
    )


class VehicleDiagnosticsDialog(Widget):
  """Full-screen comma 3X Vehicle Diagnostics view matching the approved layout."""

  def __init__(self, on_alert_dismissed: Callable[[], None] | None = None):
    super().__init__()
    self._params = Params()
    self._on_alert_dismissed = on_alert_dismissed
    self._ecu_scroll = GuiScrollPanel()
    self._alerts_scroll = GuiScrollPanel()
    self._active_tab = "vehicle"

    self.qr_texture: rl.Texture | None = None
    self._qr_url: str | None = None
    self._dismissed_in_session = False

    self._back_btn = _TouchButton("<", font_size=44, click_callback=gui_app.pop_widget)
    self._vehicle_tab_btn = _TabButton(
      lambda: tr("Vehicle & ECUs"),
      is_active=lambda: self._active_tab == "vehicle",
      click_callback=lambda: self.set_active_tab("vehicle"),
    )
    self._alerts_tab_btn = _TabButton(
      lambda: tr("Recent Alerts ({})").format(len(self._snapshot.recent_alerts)),
      is_active=lambda: self._active_tab == "alerts",
      click_callback=lambda: self.set_active_tab("alerts"),
    )
    self._clear_history_btn = _TouchButton(
      lambda: tr("Clear History"),
      font_size=28,
      click_callback=self._on_clear_history,
    )
    self._dismiss_btn = _TouchButton(self._dismiss_button_text, font_size=36, click_callback=self._on_dismiss_alert)
    self._done_btn = _TouchButton(lambda: tr("Done"), primary=True, font_size=36, click_callback=gui_app.pop_widget)

    self._last_snapshot_time: float = 0.0
    self._last_cp: object = None
    self._snapshot: VehicleDiagnosticsSnapshot = self._refresh_snapshot()

  def _refresh_snapshot(self, now: float | None = None) -> VehicleDiagnosticsSnapshot:
    self._snapshot = collect_vehicle_diagnostics(ui_state, self._params)
    self._last_snapshot_time = time.monotonic() if now is None else now
    self._last_cp = getattr(ui_state, "CP", None)
    return self._snapshot

  def show_event(self) -> None:
    super().show_event()
    self._refresh_snapshot()

  def set_active_tab(self, tab: str) -> None:
    if tab in ("vehicle", "alerts"):
      self._active_tab = tab

  def _on_clear_history(self) -> None:
    if clear_recent_driving_alerts(self._params, ui_state.is_offroad()):
      self._snapshot = collect_vehicle_diagnostics(ui_state, self._params)

  def _dismiss_button_text(self) -> str:
    if self._dismissed_in_session:
      return tr("Alert Dismissed")
    return tr("Dismiss Alert")

  def _on_dismiss_alert(self) -> None:
    if dismiss_car_unrecognized_alert(self._params, ui_state.is_offroad()):
      self._dismissed_in_session = True
      self._refresh_snapshot()
      if self._on_alert_dismissed is not None:
        self._on_alert_dismissed()

  def _ensure_qr_texture(self, url: str) -> None:
    if url == self._qr_url and self.qr_texture is not None:
      return
    self._qr_url = url
    try:
      if self.qr_texture and self.qr_texture.id != 0:
        rl.unload_texture(self.qr_texture)
      self.qr_texture = make_texture(url)
    except Exception:
      cloudlog.exception("Vehicle Diagnostics QR code generation failed")
      self.qr_texture = None

  def _update_state(self) -> None:
    now = time.monotonic()
    current_cp = getattr(ui_state, "CP", None)
    if current_cp is not self._last_cp or (now - self._last_snapshot_time) >= SNAPSHOT_REFRESH_INTERVAL_S:
      self._refresh_snapshot(now)
    is_offroad = ui_state.is_offroad()
    self._dismiss_btn.set_enabled(self._snapshot.unrecognized_alert_active and is_offroad)
    self._clear_history_btn.set_enabled(bool(self._snapshot.recent_alerts) and is_offroad)

  def _handle_mouse_release(self, mouse_pos: MousePos) -> None:
    super()._handle_mouse_release(mouse_pos)

  def _render(self, rect: rl.Rectangle):
    rl.clear_background(BG_OUTER)

    snap = self._snapshot
    self._ensure_qr_texture(snap.support_url)

    outer_pad = 36
    shell = rl.Rectangle(rect.x + outer_pad, rect.y + outer_pad, rect.width - outer_pad * 2, rect.height - outer_pad * 2)
    rl.draw_rectangle_rounded(shell, 0.03, 16, BG_CONTAINER)
    rl.draw_rectangle_rounded_lines_ex(shell, 0.03, 16, 2, BORDER_COLOR)

    inner_pad = 40
    inner = rl.Rectangle(shell.x + inner_pad, shell.y + inner_pad, shell.width - inner_pad * 2, shell.height - inner_pad * 2)

    # Top header row
    header_h = 92
    self._render_header(rl.Rectangle(inner.x, inner.y, inner.width, header_h), snap)

    divider_y = inner.y + header_h + 18
    rl.draw_line_ex(rl.Vector2(inner.x, divider_y), rl.Vector2(inner.x + inner.width, divider_y), 2, BORDER_COLOR)

    # Two-column body (60% left, 40% right)
    body_y = divider_y + 28
    body_h = inner.y + inner.height - body_y
    gap = 32
    left_w = int((inner.width - gap) * 0.59)
    right_w = inner.width - gap - left_w

    left_rect = rl.Rectangle(inner.x, body_y, left_w, body_h)
    right_rect = rl.Rectangle(inner.x + left_w + gap, body_y, right_w, body_h)

    self._render_left_column(left_rect, snap)
    self._render_right_column(right_rect, snap)

  def _render_header(self, rect: rl.Rectangle, snap: VehicleDiagnosticsSnapshot) -> None:
    back_size = 84
    back_rect = rl.Rectangle(rect.x, rect.y + (rect.height - back_size) / 2, back_size, back_size)
    self._back_btn.render(back_rect)

    title_x = back_rect.x + back_rect.width + 24
    title_rect = rl.Rectangle(title_x, rect.y, rect.width * 0.48, rect.height)
    gui_label(
      title_rect,
      tr("Vehicle Diagnostics"),
      font_size=52,
      color=TEXT_PRIMARY,
      font_weight=FontWeight.SEMI_BOLD,
      alignment=TextAlignment.LEFT,
      alignment_vertical=TextAlignmentVertical.MIDDLE,
    )

    if snap.status == RecognitionStatus.UNRECOGNIZED:
      badge_text = tr("Car Not Recognized (Dashcam Mode)")
      badge_text_color = AMBER_TEXT
      badge_border = AMBER_BORDER
    elif snap.status == RecognitionStatus.RECOGNIZED:
      badge_text = tr("Vehicle Recognized")
      badge_text_color = GREEN_TEXT
      badge_border = GREEN_BORDER
    else:
      badge_text = tr("Waiting for Vehicle")
      badge_text_color = TEXT_SECONDARY
      badge_border = BORDER_COLOR

    badge_font = gui_app.font(FontWeight.MEDIUM)
    badge_font_size = 30
    text_size = measure_text_cached(badge_font, badge_text, badge_font_size)
    badge_w = min(text_size.x + 56, rect.width * 0.45)
    badge_h = 68
    badge_rect = rl.Rectangle(rect.x + rect.width - badge_w, rect.y + (rect.height - badge_h) / 2, badge_w, badge_h)
    rl.draw_rectangle_rounded(badge_rect, 0.25, 10, BG_CARD)
    rl.draw_rectangle_rounded_lines_ex(badge_rect, 0.25, 10, 2, badge_border)
    gui_label(
      badge_rect,
      badge_text,
      font_size=badge_font_size,
      color=badge_text_color,
      font_weight=FontWeight.MEDIUM,
      alignment=TextAlignment.CENTER,
      alignment_vertical=TextAlignmentVertical.MIDDLE,
      elide_right=True,
    )

  def _render_kv_row(self, x: float, y: float, width: float, height: float, label: str, value: str, value_color: rl.Color = TEXT_PRIMARY) -> None:
    label_w = int(width * 0.34)
    gui_label(
      rl.Rectangle(x, y, label_w, height),
      label,
      font_size=32,
      color=TEXT_SECONDARY,
      font_weight=FontWeight.NORMAL,
      alignment=TextAlignment.LEFT,
      alignment_vertical=TextAlignmentVertical.MIDDLE,
      elide_right=True,
    )
    gui_label(
      rl.Rectangle(x + label_w + 16, y, width - label_w - 16, height),
      value,
      font_size=34,
      color=value_color,
      font_weight=FontWeight.MEDIUM,
      alignment=TextAlignment.RIGHT,
      alignment_vertical=TextAlignmentVertical.MIDDLE,
      elide_right=True,
    )

  def _severity_color(self, alert: DrivingAlertRecord) -> rl.Color:
    if alert.alert_status == "critical" or alert.event_type == "immediateDisable":
      return RED_SEVERITY
    if alert.alert_status == "userPrompt" or alert.event_type in ("softDisable", "noEntry", "warning", "permanent"):
      return AMBER_SEVERITY
    return TEXT_MUTED

  def _render_left_column(self, rect: rl.Rectangle, snap: VehicleDiagnosticsSnapshot) -> None:
    rl.draw_rectangle_rounded(rect, 0.03, 16, BG_CARD)
    rl.draw_rectangle_rounded_lines_ex(rect, 0.03, 16, 2, BORDER_COLOR)

    pad = 24
    x = rect.x + pad
    w = rect.width - pad * 2
    y = rect.y + pad

    # Segmented tab bar + Clear History button
    tab_bar_h = 68
    clear_w = 228
    seg_pad = 6
    seg_w = min(w - clear_w - 16, 680)
    seg_rect = rl.Rectangle(x, y, seg_w, tab_bar_h)
    rl.draw_rectangle_rounded(seg_rect, 0.18, 10, BG_CONTAINER)
    rl.draw_rectangle_rounded_lines_ex(seg_rect, 0.18, 10, 1.5, BORDER_COLOR)

    half_seg_w = (seg_w - seg_pad * 3) / 2
    tab_h = tab_bar_h - seg_pad * 2
    self._vehicle_tab_btn.render(rl.Rectangle(seg_rect.x + seg_pad, seg_rect.y + seg_pad, half_seg_w, tab_h))
    self._alerts_tab_btn.render(rl.Rectangle(seg_rect.x + seg_pad * 2 + half_seg_w, seg_rect.y + seg_pad, half_seg_w, tab_h))

    if self._active_tab == "alerts":
      clear_h = 60
      clear_rect = rl.Rectangle(x + w - clear_w, y + (tab_bar_h - clear_h) / 2, clear_w, clear_h)
      self._clear_history_btn.render(clear_rect)

    y += tab_bar_h + 14
    rl.draw_line_ex(rl.Vector2(rect.x, y), rl.Vector2(rect.x + rect.width, y), 1.5, BORDER_COLOR)
    y += 16

    content_rect = rl.Rectangle(x, y, w, max(rect.y + rect.height - pad - y, 80))
    if self._active_tab == "alerts":
      self._render_recent_alerts_tab(content_rect, snap)
    else:
      self._render_vehicle_ecus_tab(content_rect, snap)

  def _render_vehicle_ecus_tab(self, rect: rl.Rectangle, snap: VehicleDiagnosticsSnapshot) -> None:
    x = rect.x
    w = rect.width
    y = rect.y

    # Section 1: Vehicle Identity
    gui_label(rl.Rectangle(x, y, w, 38), tr("Vehicle Identity"), font_size=36, color=TEXT_PRIMARY, font_weight=FontWeight.SEMI_BOLD)
    y += 40

    if snap.status == RecognitionStatus.RECOGNIZED:
      status_text = tr("Recognized")
      status_color = GREEN_TEXT
      vehicle_value = snap.car_fingerprint or snap.brand
      if snap.brand and snap.car_fingerprint and snap.brand.lower() not in snap.car_fingerprint.lower():
        vehicle_value = f"{snap.brand} - {snap.car_fingerprint}"
    elif snap.status == RecognitionStatus.UNRECOGNIZED:
      fp = snap.car_fingerprint or snap.brand or "mock"
      status_text = tr("Unrecognized ({})").format(fp)
      status_color = AMBER_TEXT
      vehicle_value = tr("Dashcam Mode")
    else:
      status_text = tr("Waiting for vehicle")
      status_color = TEXT_SECONDARY
      vehicle_value = tr("Not connected yet")

    row_h = 36
    self._render_kv_row(x, y, w, row_h, tr("Status"), status_text, status_color)
    y += row_h
    self._render_kv_row(x, y, w, row_h, tr("Vehicle"), vehicle_value)
    y += row_h
    self._render_kv_row(x, y, w, row_h, tr("Last Route"), snap.last_route or tr("N/A"))
    y += row_h
    self._render_kv_row(x, y, w, row_h, tr("Branch"), snap.branch or tr("N/A"))
    y += row_h + 8

    rl.draw_line_ex(rl.Vector2(x, y), rl.Vector2(x + w, y), 1.5, BORDER_COLOR)
    y += 12

    # Section 2: Hardware & Harness
    gui_label(rl.Rectangle(x, y, w, 38), tr("Hardware & Harness"), font_size=36, color=TEXT_PRIMARY, font_weight=FontWeight.SEMI_BOLD)
    y += 40

    self._render_kv_row(x, y, w, row_h, tr("Panda"), snap.panda_type)
    y += row_h
    self._render_kv_row(x, y, w, row_h, tr("Harness"), snap.harness_status)
    y += row_h
    self._render_kv_row(
      x, y, w, row_h, tr("Ignition"),
      tr("On") if snap.ignition_on else tr("Off"),
      GREEN_TEXT if snap.ignition_on else TEXT_SECONDARY,
    )
    y += row_h + 8

    rl.draw_line_ex(rl.Vector2(x, y), rl.Vector2(x + w, y), 1.5, BORDER_COLOR)
    y += 12

    # Section 3: Detected ECUs
    gui_label(
      rl.Rectangle(x, y, w, 38),
      tr("Detected ECUs ({})").format(len(snap.ecus)),
      font_size=36,
      color=TEXT_PRIMARY,
      font_weight=FontWeight.SEMI_BOLD,
    )
    y += 40

    ecu_area_h = max(rect.y + rect.height - y, 80)
    ecu_area = rl.Rectangle(x, y, w, ecu_area_h)

    if not snap.ecus:
      empty_msg = (
        tr("Connect to a vehicle and start ignition to inspect ECUs.")
        if snap.status == RecognitionStatus.WAITING
        else tr("No ECU firmware responses recorded.")
      )
      font = gui_app.font(FontWeight.NORMAL)
      wrapped = wrap_text(font, empty_msg, 32, int(w))
      rl.draw_text_ex(font, "\n".join(wrapped), rl.Vector2(ecu_area.x, ecu_area.y + 12), 32, 0, TEXT_SECONDARY)
      return

    content_h = len(snap.ecus) * ECU_ROW_HEIGHT
    scroll_offset = self._ecu_scroll.update(ecu_area, rl.Rectangle(0, 0, ecu_area.width, content_h))

    rl.begin_scissor_mode(int(ecu_area.x), int(ecu_area.y), int(ecu_area.width), int(ecu_area.height))
    for i, ecu in enumerate(snap.ecus):
      row_y = ecu_area.y + scroll_offset + i * ECU_ROW_HEIGHT
      if row_y + ECU_ROW_HEIGHT < ecu_area.y or row_y > ecu_area.y + ecu_area.height:
        continue
      ecu_label = f"{ecu.ecu} (Bus {ecu.bus})"
      self._render_kv_row(ecu_area.x, row_y, ecu_area.width, ECU_ROW_HEIGHT - 2, ecu_label, ecu.fw_version, TEXT_SECONDARY)
      if i < len(snap.ecus) - 1:
        line_y = row_y + ECU_ROW_HEIGHT - 1
        rl.draw_line_ex(rl.Vector2(ecu_area.x, line_y), rl.Vector2(ecu_area.x + ecu_area.width, line_y), 1, BORDER_COLOR)
    rl.end_scissor_mode()

  def _render_recent_alerts_tab(self, rect: rl.Rectangle, snap: VehicleDiagnosticsSnapshot) -> None:
    if not snap.recent_alerts:
      center_y = rect.y + rect.height * 0.36
      gui_label(
        rl.Rectangle(rect.x, center_y, rect.width, 46),
        tr("No Recent Alerts"),
        font_size=38,
        color=TEXT_PRIMARY,
        font_weight=FontWeight.SEMI_BOLD,
        alignment=TextAlignment.CENTER,
        alignment_vertical=TextAlignmentVertical.MIDDLE,
      )
      empty_desc = tr("Disengagements, engagement refusals, and high-priority warnings will appear here automatically.")
      font = gui_app.font(FontWeight.NORMAL)
      wrapped = wrap_text(font, empty_desc, 30, int(rect.width - 64))
      desc_y = center_y + 58
      for line in wrapped:
        gui_label(
          rl.Rectangle(rect.x + 32, desc_y, rect.width - 64, 38),
          line,
          font_size=30,
          color=TEXT_SECONDARY,
          font_weight=FontWeight.NORMAL,
          alignment=TextAlignment.CENTER,
          alignment_vertical=TextAlignmentVertical.MIDDLE,
        )
        desc_y += 40
      return

    content_h = len(snap.recent_alerts) * ALERT_ROW_HEIGHT
    scroll_offset = self._alerts_scroll.update(rect, rl.Rectangle(0, 0, rect.width, content_h))

    rl.begin_scissor_mode(int(rect.x), int(rect.y), int(rect.width), int(rect.height))
    for i, alert in enumerate(snap.recent_alerts):
      row_y = rect.y + scroll_offset + i * ALERT_ROW_HEIGHT
      if row_y + ALERT_ROW_HEIGHT < rect.y or row_y > rect.y + rect.height:
        continue

      bar_w = 8
      bar_h = 66
      bar_rect = rl.Rectangle(rect.x + 4, row_y + (ALERT_ROW_HEIGHT - bar_h) / 2, bar_w, bar_h)
      rl.draw_rectangle_rounded(bar_rect, 0.9, 6, self._severity_color(alert))

      text_x = bar_rect.x + bar_w + 20
      meta_w = min(int(rect.width * 0.34), 340)
      text_w = max(rect.width - (text_x - rect.x) - meta_w - 16, 120)

      primary_text = alert.alert_text_1 or alert.alert_text_2 or alert.alert_type
      secondary_text = alert.alert_text_2 if alert.alert_text_1 else ""

      gui_label(
        rl.Rectangle(text_x, row_y + 18, text_w, 38),
        primary_text,
        font_size=34,
        color=TEXT_PRIMARY,
        font_weight=FontWeight.SEMI_BOLD,
        alignment=TextAlignment.LEFT,
        alignment_vertical=TextAlignmentVertical.MIDDLE,
        elide_right=True,
      )
      if secondary_text:
        gui_label(
          rl.Rectangle(text_x, row_y + 58, text_w, 34),
          secondary_text,
          font_size=28,
          color=TEXT_SECONDARY,
          font_weight=FontWeight.NORMAL,
          alignment=TextAlignment.LEFT,
          alignment_vertical=TextAlignmentVertical.MIDDLE,
          elide_right=True,
        )

      meta_x = rect.x + rect.width - meta_w
      time_text = format_alert_timestamp(alert.timestamp)
      route_text = format_alert_route(alert.route)
      if time_text:
        gui_label(
          rl.Rectangle(meta_x, row_y + 20, meta_w, 36),
          time_text,
          font_size=28,
          color=TEXT_PRIMARY,
          font_weight=FontWeight.NORMAL,
          alignment=TextAlignment.RIGHT,
          alignment_vertical=TextAlignmentVertical.MIDDLE,
          elide_right=True,
        )
      if route_text:
        gui_label(
          rl.Rectangle(meta_x, row_y + 58, meta_w, 32),
          route_text,
          font_size=24,
          color=TEXT_MUTED,
          font_weight=FontWeight.NORMAL,
          alignment=TextAlignment.RIGHT,
          alignment_vertical=TextAlignmentVertical.MIDDLE,
          elide_right=True,
        )

      if i < len(snap.recent_alerts) - 1:
        line_y = row_y + ALERT_ROW_HEIGHT - 1
        rl.draw_line_ex(rl.Vector2(rect.x, line_y), rl.Vector2(rect.x + rect.width, line_y), 1, BORDER_COLOR)
    rl.end_scissor_mode()

  def _render_right_column(self, rect: rl.Rectangle, snap: VehicleDiagnosticsSnapshot) -> None:
    btn_h = 104
    btn_gap = 24
    qr_card_h = rect.height - btn_h - btn_gap
    qr_card = rl.Rectangle(rect.x, rect.y, rect.width, qr_card_h)

    rl.draw_rectangle_rounded(qr_card, 0.03, 16, BG_CARD)
    rl.draw_rectangle_rounded_lines_ex(qr_card, 0.03, 16, 2, BORDER_COLOR)

    # White QR container centered in top portion of card
    qr_box_size = min(int(qr_card.width * 0.56), int(qr_card.height * 0.54), 380)
    qr_box_x = qr_card.x + (qr_card.width - qr_box_size) / 2
    qr_box_y = qr_card.y + (qr_card.height - qr_box_size - 120) / 2
    qr_box = rl.Rectangle(qr_box_x, qr_box_y, qr_box_size, qr_box_size)

    rl.draw_rectangle_rounded(qr_box, 0.08, 12, rl.WHITE)
    qr_pad = 16
    qr_draw_rect = rl.Rectangle(qr_box.x + qr_pad, qr_box.y + qr_pad, qr_box.width - qr_pad * 2, qr_box.height - qr_pad * 2)
    if self.qr_texture and self.qr_texture.id != 0:
      src = rl.Rectangle(0, 0, self.qr_texture.width, self.qr_texture.height)
      rl.draw_texture_pro(self.qr_texture, src, qr_draw_rect, rl.Vector2(0, 0), 0.0, rl.WHITE)
    else:
      gui_label(
        qr_draw_rect,
        tr("QR Code Error"),
        font_size=30,
        color=rl.RED,
        font_weight=FontWeight.BOLD,
        alignment=TextAlignment.CENTER,
        alignment_vertical=TextAlignmentVertical.MIDDLE,
      )

    # Caption & Dongle ID below QR
    caption_y = qr_box.y + qr_box.height + 28
    gui_label(
      rl.Rectangle(qr_card.x + 24, caption_y, qr_card.width - 48, 46),
      tr("Scan for comma support"),
      font_size=38,
      color=TEXT_PRIMARY,
      font_weight=FontWeight.SEMI_BOLD,
      alignment=TextAlignment.CENTER,
      alignment_vertical=TextAlignmentVertical.MIDDLE,
      elide_right=True,
    )
    dongle_text = f"{tr('Dongle ID')}: {snap.dongle_id or tr('N/A')}"
    gui_label(
      rl.Rectangle(qr_card.x + 24, caption_y + 52, qr_card.width - 48, 40),
      dongle_text,
      font_size=30,
      color=TEXT_SECONDARY,
      font_weight=FontWeight.NORMAL,
      alignment=TextAlignment.CENTER,
      alignment_vertical=TextAlignmentVertical.MIDDLE,
      elide_right=True,
    )

    # Bottom two touch buttons
    btn_y = rect.y + qr_card_h + btn_gap
    half_w = (rect.width - btn_gap) / 2
    self._dismiss_btn.render(rl.Rectangle(rect.x, btn_y, half_w, btn_h))
    self._done_btn.render(rl.Rectangle(rect.x + half_w + btn_gap, btn_y, half_w, btn_h))

  def __del__(self):
    if self.qr_texture and self.qr_texture.id != 0:
      rl.unload_texture(self.qr_texture)
