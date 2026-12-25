from __future__ import annotations

import datetime
import math

from openpilot.cereal import log
import raylib_nb as rl
from collections.abc import Callable
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.layouts import HBoxLayout
from openpilot.system.ui.widgets.icon_widget import IconWidget
from openpilot.system.ui.widgets.label import UnifiedLabel, gui_label
from openpilot.system.ui.lib.application import gui_app, FontWeight, MousePos, TextAlignment, TextAlignmentVertical
from openpilot.selfdrive.ui.lib.trip_stats import format_mici_home_summary
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.selfdrive.ui.lib.driver_profiles import DriverProfileManager
from openpilot.selfdrive.ui.ui_state import ui_state, ChestnutState
from openpilot.common.version import RELEASE_BRANCHES

HEAD_BUTTON_FONT_SIZE = 40
HOME_PADDING = 8
ALERTS_ZONE_WIDTH = 180

# wake animation: (start, duration, slide distance) in seconds and px
WAKE_TITLE = (0.0, 0.8, 44)
WAKE_VERSION = (0.2, 0.8, 22)
WAKE_TRIP_SUMMARY = (0.4, 0.7, 16)
WAKE_ICONS_START = 0.7
WAKE_ICON_STAGGER = 0.1
WAKE_ICON_DURATION = 0.5

NetworkType = log.DeviceState.NetworkType

NETWORK_TYPES = {
  NetworkType.none: "Offline",
  NetworkType.wifi: "WiFi",
  NetworkType.cell2G: "2G",
  NetworkType.cell3G: "3G",
  NetworkType.cell4G: "LTE",
  NetworkType.cell5G: "5G",
  NetworkType.ethernet: "Ethernet",
}


class AlertsPill(Widget):
  ICON_OFFSET = 12
  COUNT_OFFSET = 40

  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, 104, 52))

    self._pill_bg_txt = gui_app.texture("icons_mici/alerts_pill.png", 104, 52)
    self._alert_count_callback: Callable[[], int] | None = None
    self._alert_icon_callback: Callable[[], rl.Texture | None] | None = None

  def set_alert_count_callback(self, callback: Callable[[], int] | None,
                               icon_callback: Callable[[], rl.Texture | None] | None = None):
    self._alert_count_callback = callback
    self._alert_icon_callback = icon_callback

  def _render(self, _):
    alert_count = self._alert_count_callback() if self._alert_count_callback else 0
    if alert_count > 0:
      pill_w, pill_h = self._pill_bg_txt.width, self._pill_bg_txt.height
      rl.draw_texture_ex(self._pill_bg_txt, rl.Vector2(self.rect.x, self.rect.y), 0.0, 1.0, rl.WHITE)

      warning_txt = self._alert_icon_callback() if self._alert_icon_callback else None
      if warning_txt is not None:
        scale = 36 / max(warning_txt.width, warning_txt.height)
        warn_x = self.rect.x + self.ICON_OFFSET
        warn_y = self.rect.y + (pill_h - warning_txt.height * scale) / 2
        rl.draw_texture_ex(warning_txt, rl.Vector2(warn_x, warn_y), 0.0, scale, rl.WHITE)

      count_rect = rl.Rectangle(self.rect.x + self.COUNT_OFFSET, self.rect.y, pill_w - self.COUNT_OFFSET, pill_h)
      gui_label(count_rect, str(alert_count), font_size=36,
                alignment=TextAlignment.CENTER,
                alignment_vertical=TextAlignmentVertical.MIDDLE)


class ProfilePill(Widget):
  HEIGHT = 44
  MIN_WIDTH = 100
  MAX_WIDTH = 190
  FONT_SIZE = 24

  def __init__(self):
    super().__init__()
    self._profile_name: str = ""
    self.set_rect(rl.Rectangle(0, 0, self.MIN_WIDTH, self.HEIGHT))

  def set_profile_name(self, name: str) -> None:
    self._profile_name = name
    try:
      font = gui_app.font(FontWeight.MEDIUM)
      text_w = measure_text_cached(font, name, self.FONT_SIZE).x
    except (KeyError, TypeError):
      text_w = len(name) * (self.FONT_SIZE * 0.6)
    pill_w = min(max(text_w + 38, self.MIN_WIDTH), self.MAX_WIDTH)
    self._rect.width = pill_w
    self._rect.height = self.HEIGHT

  def _render(self, _):
    if not self._profile_name:
      return
    rl.draw_rectangle_rounded(self._rect, 1.0, 16, rl.Color(44, 44, 48, 235))
    rl.draw_rectangle_rounded_lines_ex(self._rect, 1.0, 16, 1.5, rl.Color(96, 102, 118, 255))
    dot_x = int(self._rect.x + 15)
    dot_y = int(self._rect.y + self._rect.height / 2)
    rl.draw_circle(dot_x, dot_y, 5, rl.Color(70, 91, 234, 255))
    label_rect = rl.Rectangle(self._rect.x + 26, self._rect.y, max(0.0, self._rect.width - 36), self._rect.height)
    gui_label(
      label_rect,
      self._profile_name,
      font_size=self.FONT_SIZE,
      color=rl.WHITE,
      font_weight=FontWeight.MEDIUM,
      alignment=TextAlignment.LEFT,
      alignment_vertical=TextAlignmentVertical.MIDDLE,
      elide_right=True,
    )


class NetworkIcon(Widget):
  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, 60, 54))  # max size of all icons, plus the slash icon's offset below
    self._net_type = NetworkType.none
    self._net_strength = 0

    self._wifi_slash_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_slash.png", 54, 47)
    self._wifi_none_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_none.png", 54, 40)
    self._wifi_low_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_low.png", 54, 40)
    self._wifi_medium_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_medium.png", 54, 40)
    self._wifi_full_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_full.png", 54, 40)

    self._cell_none_txt = gui_app.texture("icons_mici/settings/network/cell_strength_none.png", 60, 40)
    self._cell_low_txt = gui_app.texture("icons_mici/settings/network/cell_strength_low.png", 60, 40)
    self._cell_medium_txt = gui_app.texture("icons_mici/settings/network/cell_strength_medium.png", 60, 40)
    self._cell_high_txt = gui_app.texture("icons_mici/settings/network/cell_strength_high.png", 60, 40)
    self._cell_full_txt = gui_app.texture("icons_mici/settings/network/cell_strength_full.png", 60, 40)

  def _update_state(self):
    device_state = ui_state.sm['deviceState']
    self._net_type = device_state.networkType
    strength = device_state.networkStrength
    self._net_strength = max(0, min(5, strength.raw + 1)) if strength.raw > 0 else 0

  def _render(self, _):
    color = rl.Color(255, 255, 255, int(255 * 0.9))
    if self._net_type == NetworkType.ethernet:
      gui_label(self._rect, "ETH", font_size=26, color=color, font_weight=FontWeight.SEMI_BOLD,
                alignment=TextAlignment.CENTER, alignment_vertical=TextAlignmentVertical.MIDDLE, elide_right=False)
      return

    if self._net_type == NetworkType.wifi:
      # There is no 1
      draw_net_txt = {0: self._wifi_none_txt,
                      2: self._wifi_low_txt,
                      3: self._wifi_medium_txt,
                      4: self._wifi_full_txt,
                      5: self._wifi_full_txt}.get(self._net_strength, self._wifi_low_txt)
    elif self._net_type in (NetworkType.cell2G, NetworkType.cell3G, NetworkType.cell4G, NetworkType.cell5G):
      draw_net_txt = {0: self._cell_none_txt,
                      2: self._cell_low_txt,
                      3: self._cell_medium_txt,
                      4: self._cell_high_txt,
                      5: self._cell_full_txt}.get(self._net_strength, self._cell_none_txt)
    else:
      draw_net_txt = self._wifi_slash_txt

    draw_x = self._rect.x + (self._rect.width - draw_net_txt.width) / 2
    draw_y = self._rect.y + (self._rect.height - draw_net_txt.height) / 2

    if draw_net_txt == self._wifi_slash_txt:
      # Offset by difference in height between slashless and slash icons to make center align match
      draw_y -= (self._wifi_slash_txt.height - self._wifi_none_txt.height) / 2

    rl.draw_texture_ex(draw_net_txt, rl.Vector2(draw_x, draw_y), 0.0, 1.0, color)


class MiciHomeLayout(Widget):
  def __init__(self):
    super().__init__()
    self._on_settings_click: Callable | None = None
    self._on_alerts_click: Callable | None = None
    self._on_profile_click: Callable | None = None
    self._alert_count_callback: Callable[[], int] | None = None
    self._profile_manager = DriverProfileManager(ui_state.params)

    self._version_text = self._get_version_text()

    self._usb_icon = IconWidget("icons_mici/usb.png", (62, 40))
    self._chestnut_icon = IconWidget("icons_mici/chestnut_green.png", (54, 40))
    self._chestnut_loading_icon = IconWidget("icons_mici/chestnut.png", (68, 40))
    self._chestnut_failed_icon = IconWidget("icons_mici/chestnut_orange.png", (68, 40))
    self._mic_icon = IconWidget("icons_mici/microphone.png", (32, 46))
    self._body_icon = IconWidget("icons_mici/body.png", (54, 37))

    self._alerts_pill = AlertsPill()
    self._profile_pill = ProfilePill()
    self.refresh_profile()

    self._status_bar_layout = HBoxLayout([
      IconWidget("icons_mici/settings.png", (48, 48), opacity=0.9),
      NetworkIcon(),
      self._usb_icon,
      self._chestnut_icon,
      self._chestnut_loading_icon,
      self._chestnut_failed_icon,
      self._body_icon,
      self._mic_icon,
    ], spacing=18)

    self._openpilot_label = UnifiedLabel("openpilot", font_size=96, font_weight=FontWeight.DISPLAY, max_width=480, wrap_text=False)
    self._version_label = UnifiedLabel("", font_size=36, font_weight=FontWeight.ROMAN, max_width=480, wrap_text=False)
    self._large_version_label = UnifiedLabel("", font_size=64, text_color=rl.GRAY, font_weight=FontWeight.ROMAN, max_width=480, wrap_text=False)
    self._date_label = UnifiedLabel("", font_size=36, text_color=rl.GRAY, font_weight=FontWeight.ROMAN, max_width=480, wrap_text=False)
    self._branch_label = UnifiedLabel("", font_size=36, text_color=rl.GRAY, font_weight=FontWeight.ROMAN, scroll=True)
    self._version_commit_label = UnifiedLabel("", font_size=36, text_color=rl.GRAY, font_weight=FontWeight.ROMAN, max_width=480, wrap_text=False)
    self._trip_summary_label = UnifiedLabel("", font_size=26, text_color=rl.Color(210, 210, 215, 255),
                                            font_weight=FontWeight.ROMAN, max_width=520, wrap_text=False, scroll=True)

    self._wake_pending = True  # greet on boot
    self._wake_start: float | None = None

  def play_wake_animation(self):
    self._wake_pending = True

  def _wake_progress(self, start: float, duration: float) -> float:
    if self._wake_start is None:
      return 1.0
    return min(max((rl.get_time() - self._wake_start - start) / duration, 0.0), 1.0)

  @staticmethod
  def _fade_in(rect: rl.Rectangle, progress: float):
    # background is black, so fading in is drawing black over it
    if progress < 1.0:
      rl.draw_rectangle_rec(rect, rl.Color(0, 0, 0, int(255 * (1.0 - progress))))

  def refresh_profile(self):
    self._profile_pill.set_profile_name(self._profile_manager.active_profile_name())

  def show_event(self):
    super().show_event()
    self.refresh_profile()

  def set_callbacks(self, on_settings: Callable | None = None, on_alerts: Callable | None = None,
                    alert_count_callback: Callable[[], int] | None = None,
                    alert_icon_callback: Callable[[], rl.Texture | None] | None = None,
                    on_profile: Callable | None = None):
    self._on_settings_click = on_settings
    self._on_alerts_click = on_alerts
    self._on_profile_click = on_profile
    self._alert_count_callback = alert_count_callback
    self._alerts_pill.set_alert_count_callback(alert_count_callback, alert_icon_callback)

  def _handle_mouse_release(self, mouse_pos: MousePos):
    if (ui_state.is_offroad() and self._profile_pill.is_visible and
        rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._profile_pill.rect)):
      if self._on_profile_click:
        self._on_profile_click()
      return
    in_alerts_zone = mouse_pos.x - self.rect.x > self.rect.width - ALERTS_ZONE_WIDTH
    if in_alerts_zone and self._on_alerts_click and self._alert_count_callback and self._alert_count_callback() > 0:
      self._on_alerts_click()
    elif self._on_settings_click:
      self._on_settings_click()

  def _get_version_text(self) -> tuple[str, str, str, str] | None:
    version = ui_state.params.get("Version")
    branch = ui_state.params.get("GitBranch")
    commit = ui_state.params.get("GitCommit")

    if not all((version, branch, commit)):
      return None

    commit_date_raw = ui_state.params.get("GitCommitDate")
    try:
      # GitCommitDate format from get_commit_date(): '%ct %ci' e.g. "'1708012345 2024-02-15 ...'"
      unix_ts = int(commit_date_raw.strip("'").split()[0])
      date_str = datetime.datetime.fromtimestamp(unix_ts).strftime("%b %d")
    except (ValueError, IndexError, TypeError, AttributeError):
      date_str = ""

    return version, branch, commit[:7], date_str

  def _render(self, _):
    # start once home is actually on screen, e.g. after swiping past boot alerts
    if self._wake_pending and abs(self.rect.x) < self.rect.width / 2:
      self._wake_pending = False
      self._wake_start = rl.get_time()

    # TODO: why is there extra space here to get it to be flush?
    text_pos = rl.Vector2(self.rect.x - 2 + HOME_PADDING, self.rect.y - 16)
    title_progress = self._wake_progress(*WAKE_TITLE[:2])
    title_y = text_pos.y + WAKE_TITLE[2] * (1.0 - title_progress) ** 3
    self._openpilot_label.set_position(text_pos.x, title_y)
    self._openpilot_label.render()
    self._fade_in(rl.Rectangle(self.rect.x, title_y, self.rect.width, self._openpilot_label.font_size + 16), title_progress)

    trip_summary = format_mici_home_summary(ui_state.trip_stats.snapshot().last_trip, ui_state.is_metric)

    if self._version_text is not None:
      # release branch
      release_branch = self._version_text[1] in RELEASE_BRANCHES
      version_progress = self._wake_progress(*WAKE_VERSION[:2])
      version_y = text_pos.y + self._openpilot_label.font_size + 16 + WAKE_VERSION[2] * (1.0 - version_progress) ** 3
      version_pos = rl.Rectangle(text_pos.x, version_y, 100, 44)
      self._version_label.set_text(self._version_text[0])
      self._version_label.set_position(version_pos.x, version_pos.y)
      self._version_label.render()

      self._date_label.set_text(" " + self._version_text[3])
      self._date_label.set_position(version_pos.x + self._version_label.text_width + 10, version_pos.y)
      self._date_label.render()

      self._branch_label.set_max_width(gui_app.width - self._version_label.text_width - self._date_label.text_width - 32)
      self._branch_label.set_text(" " + ("release" if release_branch else self._version_text[1]))
      self._branch_label.set_position(version_pos.x + self._version_label.text_width + self._date_label.text_width + 20, version_pos.y)
      self._branch_label.render()

      if not release_branch:
        # 2nd line
        commit_font_size = 26 if trip_summary else 36
        commit_y_offset = 32 if trip_summary else (self._date_label.font_size + 7)
        self._version_commit_label.set_font_size(commit_font_size)
        self._version_commit_label.set_text(self._version_text[2])
        self._version_commit_label.set_position(version_pos.x, version_pos.y + commit_y_offset)
        self._version_commit_label.render()

      version_h = self._date_label.font_size + (commit_font_size + 4 if not release_branch else 7)
      self._fade_in(rl.Rectangle(self.rect.x, version_y, self.rect.width, version_h), version_progress)

    if trip_summary:
      trip_progress = self._wake_progress(*WAKE_TRIP_SUMMARY[:2])
      trip_base_y = self.rect.y + self.rect.height - 48 - 30
      trip_y = trip_base_y + WAKE_TRIP_SUMMARY[2] * (1.0 - trip_progress) ** 3
      self._trip_summary_label.set_max_width(int(max(120, self.rect.width - 2 * HOME_PADDING)))
      self._trip_summary_label.set_text(trip_summary)
      self._trip_summary_label.set_position(text_pos.x, trip_y)
      self._trip_summary_label.render()
      self._fade_in(rl.Rectangle(self.rect.x, trip_y, self.rect.width, self._trip_summary_label.font_size + 4), trip_progress)

    # ***** Center-aligned bottom section icons *****
    usb_connected = ui_state.usb_connected
    usb_unknown = ui_state.usb_unknown
    chestnut_state = ui_state.chestnut_state
    chestnut_failed = chestnut_state in (ChestnutState.UNCOMPILED, ChestnutState.FAILED)
    self._usb_icon.set_visible(usb_connected and usb_unknown and not chestnut_failed)
    self._chestnut_icon.set_visible(not usb_unknown and chestnut_state not in
                                    (ChestnutState.LOADING, ChestnutState.UNCOMPILED, ChestnutState.FAILED) and
                                    (usb_connected or chestnut_state in (ChestnutState.READY, ChestnutState.ACTIVE)))
    self._chestnut_loading_icon.set_visible(not usb_unknown and chestnut_state == ChestnutState.LOADING)
    self._chestnut_loading_icon.set_opacity(0.35 + 0.65 * (0.5 - 0.5 * math.cos(rl.get_time() * 6.0)))
    self._chestnut_failed_icon.set_visible(chestnut_failed)
    self._mic_icon.set_visible(ui_state.recording_audio)
    self._body_icon.set_visible(bool(ui_state.is_body))

    footer_rect = rl.Rectangle(self.rect.x + HOME_PADDING, self.rect.y + self.rect.height - 48, self.rect.width - HOME_PADDING, 48)
    self._status_bar_layout.render(footer_rect)

    # TODO: add alignment to hboxlayout and add to there
    self._alerts_pill.set_position(self.rect.x + self.rect.width - self._alerts_pill.rect.width - HOME_PADDING,
                                   self.rect.y + self.rect.height - self._alerts_pill.rect.height)
    self._alerts_pill.render()

    self._profile_pill.set_visible(ui_state.is_offroad())
    if self._profile_pill.is_visible:
      self._profile_pill.set_position(
        self.rect.x + self.rect.width - self._profile_pill.rect.width - HOME_PADDING,
        self.rect.y + 132,
      )
      self._profile_pill.render()

    # status icons fade in one after another, alerts pill last
    if self._wake_start is not None:
      icons = [w.rect for w in self._status_bar_layout.widgets if w.is_visible] + [self._alerts_pill.rect]
      for i, rect in enumerate(icons):
        self._fade_in(rect, self._wake_progress(WAKE_ICONS_START + i * WAKE_ICON_STAGGER, WAKE_ICON_DURATION))
      if self._wake_progress(WAKE_ICONS_START + len(icons) * WAKE_ICON_STAGGER, WAKE_ICON_DURATION) >= 1.0:
        self._wake_start = None
