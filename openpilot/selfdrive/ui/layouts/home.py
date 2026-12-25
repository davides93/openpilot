from __future__ import annotations

import threading
import time
import raylib_nb as rl
from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum
from typing import TYPE_CHECKING
from openpilot.common.params import Params
from openpilot.common.realtime import drop_realtime
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.lib.driver_profiles import DriverProfileManager
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.widgets.notification import NotificationWidget
from openpilot.selfdrive.ui.widgets.offroad_alerts import OFFROAD_ALERT_KEYS, UpdateAlert, OffroadAlert
from openpilot.selfdrive.ui.widgets.prime import PrimeWidget
from openpilot.selfdrive.ui.widgets.setup import SetupWidget
from openpilot.selfdrive.ui.widgets.trip_summary import TripSummaryWidget
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.application import gui_app, FontWeight, MousePos, TextAlignment, TextAlignmentVertical
from openpilot.system.ui.lib.multilang import tr, trn
from openpilot.system.ui.widgets.label import gui_label
from openpilot.system.ui.widgets.option_dialog import MultiOptionDialog
from openpilot.system.ui.widgets import DialogResult, Widget

if TYPE_CHECKING:
  from openpilot.selfdrive.ui.layouts.settings.settings import PanelType

HEADER_HEIGHT = 80
HEAD_BUTTON_FONT_SIZE = 40
UPDATE_PILL_MIN_WIDTH = 200
ALERT_PILL_MIN_WIDTH = 220
PILL_HEIGHT = HEADER_HEIGHT - 10
PILL_HORIZONTAL_PADDING = 14
PILL_GAP = 20
CONTENT_MARGIN = 40
SPACING = 25
RIGHT_COLUMN_WIDTH = 750
REFRESH_INTERVAL = 10.0


class HomeLayoutState(IntEnum):
  HOME = 0
  UPDATE = 1
  ALERTS = 2


@dataclass(frozen=True)
class _HomeParamsSnapshot:
  version_description: str | None
  update_available: bool
  release_notes: bytes | str | None
  offroad_alerts: dict[str, dict | None]
  active_profile_name: str = ""


class HomeLayout(Widget):
  def __init__(self):
    super().__init__()
    self.params = Params()
    self._profile_manager = DriverProfileManager(self.params)
    self._open_settings_callback: Callable[[PanelType], None] | None = None
    self._active_profile_name: str = ""
    self._profile_switcher_dialog: MultiOptionDialog | None = None

    self.update_alert = UpdateAlert()
    self.offroad_alert = OffroadAlert()

    self._layout_widgets = {HomeLayoutState.UPDATE: self.update_alert, HomeLayoutState.ALERTS: self.offroad_alert}

    self.current_state = HomeLayoutState.HOME
    self.last_refresh = 0

    self.update_available = False
    self.alert_count = 0
    self._version_text = ""
    self._prev_update_available = False
    self._prev_alerts_present = False
    self._notifications: list[dict] = []

    self.header_rect = rl.Rectangle(0, 0, 0, 0)
    self.content_rect = rl.Rectangle(0, 0, 0, 0)
    self.left_column_rect = rl.Rectangle(0, 0, 0, 0)
    self.right_column_rect = rl.Rectangle(0, 0, 0, 0)

    self.update_notif_rect = rl.Rectangle(0, 0, UPDATE_PILL_MIN_WIDTH, PILL_HEIGHT)
    self.alert_notif_rect = rl.Rectangle(0, 0, ALERT_PILL_MIN_WIDTH, PILL_HEIGHT)
    self.profile_pill_rect = rl.Rectangle(0, 0, ALERT_PILL_MIN_WIDTH, PILL_HEIGHT)

    self._notification_widget = NotificationWidget(on_dismiss=self._refresh_notifications)
    self._prime_widget = PrimeWidget()
    self._setup_widget = SetupWidget()
    self._trip_summary_widget = TripSummaryWidget()

    self._setup_callbacks()

    self._refresh_event = threading.Event()
    self._snapshot_lock = threading.Lock()
    self._pending_snapshot: _HomeParamsSnapshot | None = None
    self._params_thread = threading.Thread(target=self._params_worker, daemon=True)
    self._params_thread.start()

  def show_event(self):
    super().show_event()
    self.last_refresh = time.monotonic()
    self._request_refresh()
    self._apply_pending_snapshot()

  def _setup_callbacks(self):
    self.update_alert.set_dismiss_callback(lambda: self._set_state(HomeLayoutState.HOME))
    self.offroad_alert.set_dismiss_callback(lambda: self._set_state(HomeLayoutState.HOME))
    self.offroad_alert.set_on_alert_dismissed_callback(self._request_refresh)

  def set_open_settings_callback(self, callback: Callable[[PanelType], None]):
    self._open_settings_callback = callback
    self.offroad_alert.set_open_settings_callback(callback)

  def _set_state(self, state: HomeLayoutState):
    # propagate show/hide events
    if state != self.current_state:
      if state in self._layout_widgets:
        self._layout_widgets[state].show_event()
      if self.current_state in self._layout_widgets:
        self._layout_widgets[self.current_state].hide_event()

    self.current_state = state

  def _render(self, rect: rl.Rectangle):
    current_time = time.monotonic()
    if current_time - self.last_refresh >= REFRESH_INTERVAL:
      self.last_refresh = current_time
      self._request_refresh()

    self._apply_pending_snapshot()
    self._render_header()

    # Render content based on current state
    if self.current_state == HomeLayoutState.HOME:
      self._render_home_content()
    elif self.current_state == HomeLayoutState.UPDATE:
      self._render_update_view()
    elif self.current_state == HomeLayoutState.ALERTS:
      self._render_alerts_view()

  def _update_state(self):
    self.header_rect = rl.Rectangle(
      self._rect.x + CONTENT_MARGIN, self._rect.y + CONTENT_MARGIN, self._rect.width - 2 * CONTENT_MARGIN, HEADER_HEIGHT
    )

    content_y = self._rect.y + CONTENT_MARGIN + HEADER_HEIGHT + SPACING
    content_height = self._rect.height - CONTENT_MARGIN - HEADER_HEIGHT - SPACING - CONTENT_MARGIN

    self.content_rect = rl.Rectangle(
      self._rect.x + CONTENT_MARGIN, content_y, self._rect.width - 2 * CONTENT_MARGIN, content_height
    )

    left_width = self.content_rect.width - RIGHT_COLUMN_WIDTH - SPACING

    self.left_column_rect = rl.Rectangle(self.content_rect.x, self.content_rect.y, left_width, self.content_rect.height)

    self.right_column_rect = rl.Rectangle(
      self.content_rect.x + left_width + SPACING, self.content_rect.y, RIGHT_COLUMN_WIDTH, self.content_rect.height
    )

    self._update_header_rects()

  def _update_header_rects(self):
    update_width = UPDATE_PILL_MIN_WIDTH
    alert_width = ALERT_PILL_MIN_WIDTH

    if self.update_available or self.alert_count > 0:
      font = gui_app.font(FontWeight.MEDIUM)
      if self.update_available:
        update_text_size = measure_text_cached(font, tr("UPDATE"), HEAD_BUTTON_FONT_SIZE)
        update_width = max(UPDATE_PILL_MIN_WIDTH, int(update_text_size.x) + 2 * PILL_HORIZONTAL_PADDING)

      if self.alert_count > 0:
        alert_text = trn("{} ALERT", "{} ALERTS", self.alert_count).format(self.alert_count)
        alert_text_size = measure_text_cached(font, alert_text, HEAD_BUTTON_FONT_SIZE)
        alert_width = max(ALERT_PILL_MIN_WIDTH, int(alert_text_size.x) + 2 * PILL_HORIZONTAL_PADDING)

    self.update_notif_rect.width = update_width
    self.update_notif_rect.x = self.header_rect.x
    self.update_notif_rect.y = self.header_rect.y + (self.header_rect.height - self.update_notif_rect.height) // 2

    self.alert_notif_rect.width = alert_width
    self.alert_notif_rect.x = (
      self.header_rect.x + self.update_notif_rect.width + PILL_GAP
      if self.update_available
      else self.header_rect.x
    )
    self.alert_notif_rect.y = self.header_rect.y + (self.header_rect.height - self.alert_notif_rect.height) // 2

    pill_x = self.alert_notif_rect.x + (self.alert_notif_rect.width + PILL_GAP if self.alert_count > 0 else 0)
    if self._active_profile_name:
      try:
        font = gui_app.font(FontWeight.MEDIUM)
        text_width = measure_text_cached(font, self._active_profile_name, 36).x
      except (KeyError, TypeError):
        text_width = len(self._active_profile_name) * 20.0
      pill_width = min(max(text_width + 72, 180), 420)
    else:
      pill_width = 180
    self.profile_pill_rect = rl.Rectangle(
      pill_x,
      self.header_rect.y + (self.header_rect.height - PILL_HEIGHT) // 2,
      pill_width,
      PILL_HEIGHT,
    )

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)

    if self.update_available and rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self.update_notif_rect):
      self._set_state(HomeLayoutState.UPDATE)
    elif self.alert_count > 0 and rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self.alert_notif_rect):
      self._set_state(HomeLayoutState.ALERTS)
    elif ui_state.is_offroad() and rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self.profile_pill_rect):
      self._on_profile_pill_clicked()

  def _on_profile_pill_clicked(self):
    if not ui_state.is_offroad():
      return

    profiles, active_name = self._profile_manager.ensure_initialized()
    self._active_profile_name = active_name
    if len(profiles) > 1:
      options = [p.name for p in profiles]

      def handle_selection(result: DialogResult):
        dialog = self._profile_switcher_dialog
        self._profile_switcher_dialog = None
        if result == DialogResult.CONFIRM and dialog is not None and ui_state.is_offroad():
          try:
            self._profile_manager.switch_profile(dialog.selection)
          except (ValueError, RuntimeError):
            cloudlog.exception("Failed to switch driver profile")
          self._active_profile_name = self._profile_manager.active_profile_name()

      self._profile_switcher_dialog = MultiOptionDialog(
        tr("Switch Driver Profile"),
        options,
        active_name,
        callback=handle_selection,
      )
      gui_app.push_widget(self._profile_switcher_dialog)
    elif self._open_settings_callback is not None:
      from openpilot.selfdrive.ui.layouts.settings.settings import PanelType
      self._open_settings_callback(PanelType.PROFILES)

  def _render_header(self):
    font = gui_app.font(FontWeight.MEDIUM)

    # Update notification button
    if self.update_available:
      # Highlight if currently viewing updates
      highlight_color = rl.Color(75, 95, 255, 255) if self.current_state == HomeLayoutState.UPDATE else rl.Color(54, 77, 239, 255)
      rl.draw_rectangle_rounded(self.update_notif_rect, 0.3, 10, highlight_color)

      text = tr("UPDATE")
      text_size = measure_text_cached(font, text, HEAD_BUTTON_FONT_SIZE)
      text_x = self.update_notif_rect.x + (self.update_notif_rect.width - text_size.x) // 2
      text_y = self.update_notif_rect.y + (self.update_notif_rect.height - text_size.y) // 2
      rl.draw_text_ex(font, text, rl.Vector2(int(text_x), int(text_y)), HEAD_BUTTON_FONT_SIZE, 0, rl.WHITE)

    # Alert notification button
    if self.alert_count > 0:
      # Highlight if currently viewing alerts
      highlight_color = rl.Color(255, 70, 70, 255) if self.current_state == HomeLayoutState.ALERTS else rl.Color(226, 44, 44, 255)
      rl.draw_rectangle_rounded(self.alert_notif_rect, 0.3, 10, highlight_color)

      alert_text = trn("{} ALERT", "{} ALERTS", self.alert_count).format(self.alert_count)
      text_size = measure_text_cached(font, alert_text, HEAD_BUTTON_FONT_SIZE)
      text_x = self.alert_notif_rect.x + (self.alert_notif_rect.width - text_size.x) // 2
      text_y = self.alert_notif_rect.y + (self.alert_notif_rect.height - text_size.y) // 2
      rl.draw_text_ex(font, alert_text, rl.Vector2(int(text_x), int(text_y)), HEAD_BUTTON_FONT_SIZE, 0, rl.WHITE)

    # Active driver profile quick-switch pill (offroad only)
    show_profile_pill = ui_state.is_offroad() and bool(self._active_profile_name)
    if show_profile_pill:
      rl.draw_rectangle_rounded(self.profile_pill_rect, 1.0, 20, rl.Color(48, 48, 52, 255))
      rl.draw_rectangle_rounded_lines_ex(self.profile_pill_rect, 1.0, 20, 2.0, rl.Color(92, 96, 110, 255))
      dot_x = int(self.profile_pill_rect.x + 26)
      dot_y = int(self.profile_pill_rect.y + self.profile_pill_rect.height / 2)
      rl.draw_circle(dot_x, dot_y, 8, rl.Color(70, 91, 234, 255))
      label_rect = rl.Rectangle(
        self.profile_pill_rect.x + 44,
        self.profile_pill_rect.y,
        max(0.0, self.profile_pill_rect.width - 62),
        self.profile_pill_rect.height,
      )
      gui_label(
        label_rect,
        self._active_profile_name,
        36,
        rl.WHITE,
        font_weight=FontWeight.MEDIUM,
        alignment=TextAlignment.LEFT,
        alignment_vertical=TextAlignmentVertical.MIDDLE,
        elide_right=True,
      )

    # Version text (right aligned)
    header_right = self.header_rect.x + self.header_rect.width
    if show_profile_pill:
      version_x = self.profile_pill_rect.x + self.profile_pill_rect.width + SPACING * 1.5
      version_text_width = max(0.0, header_right - version_x)
    elif self.alert_count > 0:
      version_x = self.alert_notif_rect.x + self.alert_notif_rect.width + SPACING * 1.5
      version_text_width = max(0.0, header_right - version_x)
    elif self.update_available:
      version_x = self.update_notif_rect.x + self.update_notif_rect.width + SPACING * 1.5
      version_text_width = max(0.0, header_right - version_x)
    else:
      version_x = self.header_rect.x
      version_text_width = max(0.0, self.header_rect.width)

    if version_text_width > 0:
      version_rect = rl.Rectangle(version_x, self.header_rect.y, version_text_width, self.header_rect.height)
      gui_label(version_rect, self._version_text, 48, rl.WHITE, alignment=TextAlignment.RIGHT)

  def _render_home_content(self):
    self._render_left_column()
    self._render_right_column()

  def _render_update_view(self):
    self.update_alert.render(self.content_rect)

  def _render_alerts_view(self):
    self.offroad_alert.render(self.content_rect)

  def _render_left_column(self):
    if self._notifications:
      self._notification_widget.render(self.left_column_rect)
    else:
      self._prime_widget.render(self.left_column_rect)

  def _render_right_column(self):
    if ui_state.prime_state.is_paired():
      rc = self.right_column_rect
      setup_height = min(500.0, rc.height)
      setup_rect = rl.Rectangle(rc.x, rc.y, rc.width, setup_height)
      self._setup_widget.render(setup_rect)

      trip_y = rc.y + setup_height + SPACING
      trip_height = rc.height - setup_height - SPACING
      if trip_height > 0:
        trip_rect = rl.Rectangle(rc.x, trip_y, rc.width, trip_height)
        self._trip_summary_widget.render(trip_rect)
    else:
      self._setup_widget.render(self.right_column_rect)

  def _request_refresh(self):
    self._refresh_event.set()

  def _fetch_params_snapshot(self) -> _HomeParamsSnapshot:
    version_description = self.params.get("UpdaterCurrentDescription")
    update_available = bool(self.params.get_bool("UpdateAvailable"))
    release_notes = self.params.get("UpdaterNewReleaseNotes") if update_available else None
    offroad_alerts = {key: self.params.get(key) for key in OFFROAD_ALERT_KEYS}
    active_profile_name = self._profile_manager.active_profile_name()
    return _HomeParamsSnapshot(
      version_description=version_description,
      update_available=update_available,
      release_notes=release_notes,
      offroad_alerts=offroad_alerts,
      active_profile_name=active_profile_name,
    )

  def _params_worker(self):
    drop_realtime()
    while True:
      self._refresh_event.clear()
      try:
        snapshot = self._fetch_params_snapshot()
      except Exception:
        cloudlog.exception("Failed to poll home layout params")
      else:
        with self._snapshot_lock:
          self._pending_snapshot = snapshot
      self._refresh_event.wait(REFRESH_INTERVAL)

  def _apply_pending_snapshot(self):
    with self._snapshot_lock:
      snapshot = self._pending_snapshot
      self._pending_snapshot = None
    if snapshot is not None:
      self._apply_snapshot(snapshot)

  def _apply_snapshot(self, snapshot: _HomeParamsSnapshot):
    self._version_text = self._format_version_text(snapshot.version_description)
    self._active_profile_name = snapshot.active_profile_name
    update_available = self.update_alert.refresh(
      update_available=snapshot.update_available,
      release_notes=snapshot.release_notes,
    )
    alert_count = self.offroad_alert.refresh(snapshot.offroad_alerts)
    self._apply_refresh_result(update_available, alert_count)

  def _apply_refresh_result(self, update_available: bool, alert_count: int):
    alerts_present = alert_count > 0

    # Show panels on transition from no alert/update to any alerts/update
    if not update_available and not alerts_present:
      self._set_state(HomeLayoutState.HOME)
    elif update_available and ((not self._prev_update_available) or (not alerts_present and self.current_state == HomeLayoutState.ALERTS)):
      self._set_state(HomeLayoutState.UPDATE)
    elif alerts_present and ((not self._prev_alerts_present) or (not update_available and self.current_state == HomeLayoutState.UPDATE)):
      self._set_state(HomeLayoutState.ALERTS)

    self.update_available = update_available
    self.alert_count = alert_count
    self._prev_update_available = update_available
    self._prev_alerts_present = alerts_present
    self._update_header_rects()

    self._refresh_notifications()

  def _refresh(self):
    self._version_text = self._get_version_text()
    self._active_profile_name = self._profile_manager.active_profile_name()
    update_available = self.update_alert.refresh()
    alert_count = self.offroad_alert.refresh()
    self._apply_refresh_result(update_available, alert_count)

  def _refresh_notifications(self):
    self._notifications = list(ui_state.notifications.active)
    self._notification_widget.set_notification(self._notifications[0] if self._notifications else None)

  def _format_version_text(self, description: str | None) -> str:
    brand = "openpilot"
    return f"{brand} {description}" if description else brand

  def _get_version_text(self) -> str:
    return self._format_version_text(self.params.get("UpdaterCurrentDescription"))
