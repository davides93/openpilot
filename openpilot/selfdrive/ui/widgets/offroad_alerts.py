from __future__ import annotations

import raylib_nb as rl
from enum import IntEnum
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from openpilot.common.params import Params
from openpilot.common.hardware import HARDWARE
from openpilot.system.ui.lib.application import gui_app, FontWeight, FONT_SCALE
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.scroll_panel import GuiScrollPanel
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.wrap_text import wrap_text
from openpilot.system.ui.widgets import DialogResult, Widget
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog, alert_dialog
from openpilot.system.ui.widgets.html_render import HtmlRenderer
from openpilot.selfdrive.selfdrived.alertmanager import OFFROAD_ALERTS
from openpilot.selfdrive.selfdrived.offroad_alert_actions import (
  OffroadAlertAction,
  OffroadAlertActionId,
  parse_offroad_alert_actions,
)
from openpilot.selfdrive.ui.widgets.vehicle_diagnostics_dialog import VehicleDiagnosticsDialog

if TYPE_CHECKING:
  from openpilot.selfdrive.ui.layouts.settings.settings import PanelType


OFFROAD_ALERT_KEYS: tuple[str, ...] = tuple(
  key for key in OFFROAD_ALERTS if key != "Offroad_Pairing"
)


class AlertColors:
  HIGH_SEVERITY = rl.Color(226, 44, 44, 255)
  LOW_SEVERITY = rl.Color(41, 41, 41, 255)
  BACKGROUND = rl.Color(57, 57, 57, 255)
  BUTTON = rl.WHITE
  BUTTON_PRESSED = rl.Color(200, 200, 200, 255)
  SNOOZE_BG = rl.Color(79, 79, 79, 255)
  SNOOZE_BG_PRESSED = rl.Color(100, 100, 100, 255)
  TEXT = rl.WHITE


class AlertConstants:
  MIN_BUTTON_WIDTH = 400
  BUTTON_HEIGHT = 125
  INLINE_BUTTON_MIN_WIDTH = 280
  INLINE_BUTTON_HEIGHT = 100
  INLINE_BUTTON_SPACING = 24
  INLINE_BUTTON_TOP_MARGIN = 32
  MARGIN = 50
  SPACING = 30
  FONT_SIZE = 48
  BORDER_RADIUS = 30 * 2  # matches Qt's 30px
  ALERT_HEIGHT = 120
  ALERT_SPACING = 10
  ALERT_INSET = 60


@dataclass
class AlertData:
  key: str
  text: str
  severity: int
  visible: bool = False
  actions: tuple[OffroadAlertAction, ...] = ()
  buttons: list[ActionButton] = field(default_factory=list)


class ButtonStyle(IntEnum):
  LIGHT = 0
  DARK = 1


class ActionButton(Widget):
  def __init__(self, text: str | Callable[[], str], style: ButtonStyle = ButtonStyle.LIGHT,
               min_width: int = AlertConstants.MIN_BUTTON_WIDTH,
               height: int = AlertConstants.BUTTON_HEIGHT):
    super().__init__()
    self._text = text
    self._style = style
    self._min_width = min_width
    self._height = height
    self._font = gui_app.font(FontWeight.MEDIUM)

  @property
  def text(self) -> str:
    return self._text if isinstance(self._text, str) else self._text()

  def measure_width(self) -> float:
    text_size = measure_text_cached(self._font, self.text, AlertConstants.FONT_SIZE)
    return max(text_size.x + 60 * 2, self._min_width)

  def _render(self, _):
    text_size = measure_text_cached(self._font, self.text, AlertConstants.FONT_SIZE)
    self._rect.width = max(text_size.x + 60 * 2, self._min_width)
    self._rect.height = self._height

    roundness = AlertConstants.BORDER_RADIUS / self._rect.height
    bg_color = AlertColors.BUTTON if self._style == ButtonStyle.LIGHT else AlertColors.SNOOZE_BG
    if self.is_pressed:
      bg_color = AlertColors.BUTTON_PRESSED if self._style == ButtonStyle.LIGHT else AlertColors.SNOOZE_BG_PRESSED

    rl.draw_rectangle_rounded(self._rect, roundness, 10, bg_color)

    # center text
    color = rl.WHITE if self._style == ButtonStyle.DARK else rl.BLACK
    text_x = int(self._rect.x + (self._rect.width - text_size.x) // 2)
    text_y = int(self._rect.y + (self._rect.height - text_size.y) // 2)
    rl.draw_text_ex(self._font, self.text, rl.Vector2(text_x, text_y), AlertConstants.FONT_SIZE, 0, color)


class AbstractAlert(Widget, ABC):
  def __init__(self, has_reboot_btn: bool = False):
    super().__init__()
    self.params = Params()
    self.has_reboot_btn = has_reboot_btn
    self.dismiss_callback: Callable | None = None

    self.dismiss_btn = ActionButton(lambda: tr("Close"))

    self.vehicle_diagnostics_btn = ActionButton(lambda: tr("Vehicle Diagnostics"), style=ButtonStyle.DARK, min_width=520)
    self.vehicle_diagnostics_btn.set_visible(False)
    self.reboot_btn = ActionButton(lambda: tr("Reboot and Update"), min_width=600)
    self.reboot_btn.set_click_callback(lambda: HARDWARE.reboot())

    # TODO: just use a Scroller?
    self.content_rect = rl.Rectangle(0, 0, 0, 0)
    self.scroll_panel_rect = rl.Rectangle(0, 0, 0, 0)
    self.scroll_panel = GuiScrollPanel()

  def show_event(self):
    super().show_event()
    self.scroll_panel.set_offset(0)

  def set_dismiss_callback(self, callback: Callable):
    self.dismiss_callback = callback
    self.dismiss_btn.set_click_callback(self.dismiss_callback)

  @abstractmethod
  def refresh(self) -> int | bool:
    pass

  @abstractmethod
  def get_content_height(self) -> float:
    pass

  def _render(self, rect: rl.Rectangle):
    rl.draw_rectangle_rounded(rect, AlertConstants.BORDER_RADIUS / rect.height, 10, AlertColors.BACKGROUND)

    footer_height = AlertConstants.BUTTON_HEIGHT + AlertConstants.SPACING
    content_height = rect.height - 2 * AlertConstants.MARGIN - footer_height

    self.content_rect = rl.Rectangle(
      rect.x + AlertConstants.MARGIN,
      rect.y + AlertConstants.MARGIN,
      rect.width - 2 * AlertConstants.MARGIN,
      content_height,
    )
    self.scroll_panel_rect = rl.Rectangle(
      self.content_rect.x, self.content_rect.y, self.content_rect.width, self.content_rect.height
    )

    self._render_scrollable_content()
    self._render_footer(rect)

  def _render_scrollable_content(self):
    content_total_height = self.get_content_height()
    content_bounds = rl.Rectangle(0, 0, self.scroll_panel_rect.width, content_total_height)
    scroll_offset = self.scroll_panel.update(self.scroll_panel_rect, content_bounds)

    rl.begin_scissor_mode(
      int(self.scroll_panel_rect.x),
      int(self.scroll_panel_rect.y),
      int(self.scroll_panel_rect.width),
      int(self.scroll_panel_rect.height),
    )

    content_rect_with_scroll = rl.Rectangle(
      self.scroll_panel_rect.x,
      self.scroll_panel_rect.y + scroll_offset,
      self.scroll_panel_rect.width,
      content_total_height,
    )

    self._render_content(content_rect_with_scroll)
    rl.end_scissor_mode()

  @abstractmethod
  def _render_content(self, content_rect: rl.Rectangle):
    pass

  def _render_footer(self, rect: rl.Rectangle):
    footer_y = rect.y + rect.height - AlertConstants.MARGIN - AlertConstants.BUTTON_HEIGHT

    dismiss_x = rect.x + AlertConstants.MARGIN
    self.dismiss_btn.set_position(dismiss_x, footer_y)
    self.dismiss_btn.render()

    if self.has_reboot_btn:
      reboot_x = rect.x + rect.width - AlertConstants.MARGIN - self.reboot_btn.measure_width()
      self.reboot_btn.set_position(reboot_x, footer_y)
      self.reboot_btn.render()
      return

    if self.vehicle_diagnostics_btn.is_visible:
      btn_x = rect.x + rect.width - AlertConstants.MARGIN - self.vehicle_diagnostics_btn.measure_width()
      self.vehicle_diagnostics_btn.set_position(btn_x, footer_y)
      self.vehicle_diagnostics_btn.render()

class OffroadAlert(AbstractAlert):
  def __init__(self):
    super().__init__(has_reboot_btn=False)
    self.sorted_alerts: list[AlertData] = []
    self._open_settings_callback: Callable[[PanelType], None] | None = None
    self._on_alert_dismissed_callback: Callable | None = None
    self.vehicle_diagnostics_btn.set_click_callback(self._open_vehicle_diagnostics)

  def set_open_settings_callback(self, callback: Callable[[PanelType], None] | None):
    self._open_settings_callback = callback

  def set_on_alert_dismissed_callback(self, callback: Callable):
    self._on_alert_dismissed_callback = callback

  def _open_vehicle_diagnostics(self):
    gui_app.push_widget(VehicleDiagnosticsDialog(on_alert_dismissed=self._on_vehicle_diagnostics_dismissed))

  def _on_vehicle_diagnostics_dismissed(self):
    if self._on_alert_dismissed_callback:
      self._on_alert_dismissed_callback()
      return
    active_count = self.refresh()
    if active_count == 0 and self.dismiss_callback:
      self.dismiss_callback()

  def handle_action(self, action_id: OffroadAlertActionId):
    if action_id == OffroadAlertActionId.SNOOZE_UPDATE:
      self.params.put_bool("SnoozeUpdate", True)
      if self.dismiss_callback:
        self.dismiss_callback()
    elif action_id == OffroadAlertActionId.OPEN_NETWORK:
      if self._open_settings_callback:
        from openpilot.selfdrive.ui.layouts.settings.settings import PanelType
        self._open_settings_callback(PanelType.NETWORK)
    elif action_id == OffroadAlertActionId.OPEN_DEVICE:
      if self._open_settings_callback:
        from openpilot.selfdrive.ui.layouts.settings.settings import PanelType
        self._open_settings_callback(PanelType.DEVICE)
    elif action_id == OffroadAlertActionId.OPEN_DRIVER_VIEW:
      from openpilot.selfdrive.ui.onroad.cabin_camera_dialog import CabinCameraDialog
      gui_app.push_widget(CabinCameraDialog())
    elif action_id == OffroadAlertActionId.OPEN_SOFTWARE:
      if self._open_settings_callback:
        from openpilot.selfdrive.ui.layouts.settings.settings import PanelType
        self._open_settings_callback(PanelType.SOFTWARE)
    elif action_id == OffroadAlertActionId.SHOW_DONGLE_ID:
      if self._open_settings_callback:
        from openpilot.selfdrive.ui.layouts.settings.settings import PanelType
        self._open_settings_callback(PanelType.DEVICE)
      else:
        dongle_id = self.params.get("DongleId") or tr("N/A")
        serial = self.params.get("HardwareSerial") or tr("N/A")
        gui_app.push_widget(alert_dialog(f"{tr('Dongle ID')}: {dongle_id}\n{tr('Serial')}: {serial}"))
    elif action_id == OffroadAlertActionId.CONFIRM_UNINSTALL:
      def handle_uninstall(result: DialogResult):
        if result == DialogResult.CONFIRM:
          self.params.put_bool("DoUninstall", True, block=True)

      dialog = ConfirmDialog(tr("Are you sure you want to uninstall?"), tr("Uninstall"), callback=handle_uninstall)
      gui_app.push_widget(dialog)
    elif action_id == OffroadAlertActionId.ACKNOWLEDGE_EXCESSIVE_ACTUATION:
      self.params.remove("Offroad_ExcessiveActuation")
      remaining = self.refresh()
      if self._on_alert_dismissed_callback:
        self._on_alert_dismissed_callback()
      if remaining == 0 and self.dismiss_callback:
        self.dismiss_callback()
    elif action_id == OffroadAlertActionId.OPEN_PAIRING:
      from openpilot.selfdrive.ui.widgets.pairing_dialog import PairingDialog
      gui_app.push_widget(PairingDialog())

  def refresh(self, alert_values: Mapping[str, dict | None] | None = None) -> int:
    if not self.sorted_alerts:
      self._build_alerts()

    active_count = 0
    car_unrecognized = False

    for alert_data in self.sorted_alerts:
      text = ""
      alert_json = self.params.get(alert_data.key) if alert_values is None else alert_values.get(alert_data.key)

      if alert_json:
        text = alert_json.get("text", "").replace("%1", alert_json.get("extra", ""))

      alert_data.text = text
      alert_data.visible = bool(text)
      for button in alert_data.buttons:
        button.set_visible(alert_data.visible)

      if alert_data.visible:
        active_count += 1

      if alert_data.key == "Offroad_CarUnrecognized" and alert_data.visible:
        car_unrecognized = True

    self.vehicle_diagnostics_btn.set_visible(car_unrecognized)
    return active_count

  def _layout_button_rows(self, buttons: list[ActionButton], max_width: float) -> list[list[tuple[ActionButton, float]]]:
    if not buttons:
      return []

    rows: list[list[tuple[ActionButton, float]]] = []
    current_row: list[tuple[ActionButton, float]] = []
    current_width = 0.0

    for button in buttons:
      btn_width = button.measure_width()
      needed = btn_width if not current_row else AlertConstants.INLINE_BUTTON_SPACING + btn_width
      if current_row and current_width + needed > max_width:
        rows.append(current_row)
        current_row = [(button, btn_width)]
        current_width = btn_width
      else:
        current_row.append((button, btn_width))
        current_width += needed

    if current_row:
      rows.append(current_row)
    return rows

  def _buttons_block_height(self, rows: list[list[tuple[ActionButton, float]]]) -> float:
    if not rows:
      return 0.0
    row_count = len(rows)
    return (AlertConstants.INLINE_BUTTON_TOP_MARGIN
            + row_count * AlertConstants.INLINE_BUTTON_HEIGHT
            + (row_count - 1) * AlertConstants.INLINE_BUTTON_SPACING)

  def get_content_height(self) -> float:
    if not self.sorted_alerts:
      return 0

    total_height = 20
    font = gui_app.font(FontWeight.NORMAL)

    for alert_data in self.sorted_alerts:
      if not alert_data.visible:
        continue

      card_width = max(self.content_rect.width - 30, 0)
      text_width = int(card_width - (AlertConstants.ALERT_INSET * 2))
      wrapped_lines = wrap_text(font, alert_data.text, AlertConstants.FONT_SIZE, text_width)
      line_count = len(wrapped_lines)
      text_height = line_count * (AlertConstants.FONT_SIZE * FONT_SCALE)
      button_rows = self._layout_button_rows(alert_data.buttons, text_width)
      buttons_height = self._buttons_block_height(button_rows)
      alert_item_height = max(text_height + buttons_height + (AlertConstants.ALERT_INSET * 2), AlertConstants.ALERT_HEIGHT)
      total_height += round(alert_item_height + AlertConstants.ALERT_SPACING)

    if total_height > 20:
      total_height = total_height - AlertConstants.ALERT_SPACING + 20

    return total_height

  def _build_alerts(self):
    self.sorted_alerts = []
    for key, config in sorted(OFFROAD_ALERTS.items(), key=lambda x: x[1].get("severity", 0), reverse=True):
      if key == "Offroad_Pairing":
        continue
      severity = config.get("severity", 0)
      actions = parse_offroad_alert_actions(config)
      button_style = ButtonStyle.LIGHT if severity > 0 else ButtonStyle.DARK
      buttons: list[ActionButton] = []
      for action in actions:
        btn = ActionButton(
          lambda label=action.label: tr(label),
          style=button_style,
          min_width=AlertConstants.INLINE_BUTTON_MIN_WIDTH,
          height=AlertConstants.INLINE_BUTTON_HEIGHT,
        )
        btn.set_click_callback(lambda action_id=action.id: self.handle_action(action_id))
        btn.set_touch_valid_callback(self.scroll_panel.is_touch_valid)
        btn.set_visible(False)
        buttons.append(btn)
      alert_data = AlertData(key=key, text="", severity=severity, actions=actions, buttons=buttons)
      self.sorted_alerts.append(alert_data)

  def _render_content(self, content_rect: rl.Rectangle):
    y_offset = AlertConstants.ALERT_SPACING
    font = gui_app.font(FontWeight.NORMAL)

    for alert_data in self.sorted_alerts:
      if not alert_data.visible:
        continue

      bg_color = AlertColors.HIGH_SEVERITY if alert_data.severity > 0 else AlertColors.LOW_SEVERITY
      card_width = content_rect.width - 30
      text_width = int(card_width - (AlertConstants.ALERT_INSET * 2))
      wrapped_lines = wrap_text(font, alert_data.text, AlertConstants.FONT_SIZE, text_width)
      line_count = len(wrapped_lines)
      text_height = line_count * (AlertConstants.FONT_SIZE * FONT_SCALE)
      button_rows = self._layout_button_rows(alert_data.buttons, text_width)
      buttons_height = self._buttons_block_height(button_rows)
      alert_item_height = max(text_height + buttons_height + (AlertConstants.ALERT_INSET * 2), AlertConstants.ALERT_HEIGHT)

      alert_rect = rl.Rectangle(
        content_rect.x + 10,
        content_rect.y + y_offset,
        card_width,
        alert_item_height,
      )

      roundness = AlertConstants.BORDER_RADIUS / min(alert_rect.height, alert_rect.width)
      rl.draw_rectangle_rounded(alert_rect, roundness, 10, bg_color)

      text_x = alert_rect.x + AlertConstants.ALERT_INSET
      text_y = alert_rect.y + AlertConstants.ALERT_INSET

      for i, line in enumerate(wrapped_lines):
        rl.draw_text_ex(
          font,
          line,
          rl.Vector2(text_x, text_y + i * AlertConstants.FONT_SIZE * FONT_SCALE),
          AlertConstants.FONT_SIZE,
          0,
          AlertColors.TEXT,
        )

      if button_rows:
        btn_y = text_y + text_height + AlertConstants.INLINE_BUTTON_TOP_MARGIN
        for row in button_rows:
          btn_x = text_x
          for button, btn_width in row:
            button.set_parent_rect(self.scroll_panel_rect)
            button.set_position(btn_x, btn_y)
            button.render()
            btn_x += btn_width + AlertConstants.INLINE_BUTTON_SPACING
          btn_y += AlertConstants.INLINE_BUTTON_HEIGHT + AlertConstants.INLINE_BUTTON_SPACING

      y_offset += round(alert_item_height + AlertConstants.ALERT_SPACING)


class UpdateAlert(AbstractAlert):
  def __init__(self):
    super().__init__(has_reboot_btn=True)
    self.release_notes = ""
    self._last_html: str | None = None
    self._html_renderer = HtmlRenderer(text="")

  def refresh(self, update_available: bool | None = None, release_notes: bytes | str | None = None) -> bool:
    if update_available is None:
      update_available = self.params.get_bool("UpdateAvailable")
      if update_available:
        release_notes = self.params.get("UpdaterNewReleaseNotes")

    no_release_notes = "<h2>" + tr("No release notes available.") + "</h2>"

    if update_available:
      if isinstance(release_notes, bytes):
        self.release_notes = release_notes.decode("utf8").strip()
      elif isinstance(release_notes, str):
        self.release_notes = release_notes.strip()
      else:
        self.release_notes = ""
      target_html = self.release_notes or no_release_notes
    else:
      target_html = no_release_notes

    if target_html != self._last_html:
      self._html_renderer.parse_html_content(target_html)
      self._last_html = target_html

    return update_available

  def get_content_height(self) -> float:
    content_width = int(self.content_rect.width - 60)
    if content_width <= 0:
      return 100

    return max(self._html_renderer.get_total_height(content_width) + 60, 100)

  def _render_content(self, content_rect: rl.Rectangle):
    notes_rect = rl.Rectangle(content_rect.x + 30, content_rect.y + 30, content_rect.width - 60, content_rect.height - 60)
    self._html_renderer.render(notes_rect)
