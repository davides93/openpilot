import time
import raylib_nb as rl

from openpilot.common.hardware.usb import chestnut_on_primary_usb, usb_host_connected
from openpilot.selfdrive.ui.ui_state import device, ui_state
from openpilot.system.hardware.usb_export import (
  USB_EXPORT_STATUS_PARAM,
  USB_EXPORT_STATUS_STARTING,
  ExportSummary,
  parse_usb_export_status,
)
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.wrap_text import wrap_text
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.button import Button, ButtonStyle

OUTER_MARGIN = 120
INNER_MARGIN = 60
BUTTON_HEIGHT = 140
BUTTON_GAP = 30
BACKGROUND_COLOR = rl.Color(27, 27, 27, 255)
STATUS_CONNECTED_COLOR = rl.Color(48, 209, 88, 255)
STATUS_WAITING_COLOR = rl.Color(255, 195, 0, 255)
STATUS_BLOCKED_COLOR = rl.Color(226, 44, 44, 255)
TEXT_PRIMARY = rl.Color(240, 240, 240, 255)
TEXT_SECONDARY = rl.Color(190, 190, 190, 255)
HOST_POLL_INTERVAL = 0.25


class UsbExportDialog(Widget):
  """Offroad modal dialog for read-only USB dashcam export on comma 3X."""

  def __init__(self):
    super().__init__()
    self._active = False
    self._ready = False
    self._blocked_reason: str | None = None
    self._error_message: str | None = None
    self._host_connected = False
    self._last_host_poll = 0.0
    self._summary = ExportSummary(0, 0, 0, 0)
    self._adb_was_enabled = False
    self._retry_btn = Button(tr("Retry"), self._on_retry, button_style=ButtonStyle.PRIMARY)
    self._exit_btn = Button(tr("Exit USB Export Mode"), self._on_exit, button_style=ButtonStyle.PRIMARY)

  @property
  def active(self) -> bool:
    return self._active

  @property
  def ready(self) -> bool:
    return self._ready

  @property
  def host_connected(self) -> bool:
    return self._host_connected

  @property
  def blocked_reason(self) -> str | None:
    return self._blocked_reason

  @property
  def error_message(self) -> str | None:
    return self._error_message

  def _enable_export(self) -> None:
    self._error_message = None
    self._ready = False
    self._host_connected = False
    self._summary = ExportSummary(0, 0, 0, 0)
    self._last_host_poll = time.monotonic()

    if not ui_state.is_offroad() or ui_state.ignition:
      self._blocked_reason = tr("USB Export Mode is only available while the vehicle is off.")
      return
    if ui_state.chestnut_present or chestnut_on_primary_usb():
      self._blocked_reason = tr("Disconnect the USB accessory from the primary USB-C port before using USB Export Mode.")
      return

    self._blocked_reason = None
    self._adb_was_enabled = ui_state.params.get_bool("AdbEnabled")
    ui_state.params.put(USB_EXPORT_STATUS_PARAM, USB_EXPORT_STATUS_STARTING, block=True)
    ui_state.params.put_bool("UsbExportMode", True, block=True)
    self._active = True
    self._host_connected = usb_host_connected()

  def _disable_export(self, clear_status: bool = True) -> None:
    if self._active or ui_state.params.get_bool("UsbExportMode"):
      ui_state.params.put_bool("UsbExportMode", False, block=True)
    if clear_status:
      ui_state.params.remove(USB_EXPORT_STATUS_PARAM)
    self._active = False
    self._ready = False
    self._host_connected = False

  def _set_error(self, message: str) -> None:
    self._disable_export(clear_status=False)
    self._blocked_reason = None
    self._error_message = message

  def _on_retry(self) -> None:
    self._enable_export()

  def _on_exit(self) -> None:
    self._disable_export()
    gui_app.pop_widget()

  def show_event(self) -> None:
    super().show_event()
    device.set_override_interactive_timeout(300)
    self._enable_export()

  def hide_event(self) -> None:
    super().hide_event()
    self._disable_export()
    device.set_override_interactive_timeout(None)

  def _update_state(self) -> None:
    super()._update_state()
    if ui_state.ignition or not ui_state.is_offroad():
      if self._active:
        self._on_exit()
        return
      if not self._error_message:
        self._blocked_reason = tr("USB Export Mode is only available while the vehicle is off.")
      return

    if not self._active:
      if self._error_message:
        return
      now = time.monotonic()
      if now - self._last_host_poll >= HOST_POLL_INTERVAL:
        self._last_host_poll = now
        if ui_state.chestnut_present or chestnut_on_primary_usb():
          self._blocked_reason = tr("Disconnect the USB accessory from the primary USB-C port before using USB Export Mode.")
        else:
          self._enable_export()
      return

    if ui_state.chestnut_present:
      self._disable_export()
      self._blocked_reason = tr("Disconnect the USB accessory from the primary USB-C port before using USB Export Mode.")
      self._last_host_poll = time.monotonic()
      return

    now = time.monotonic()
    if now - self._last_host_poll >= HOST_POLL_INTERVAL:
      self._last_host_poll = now
      if chestnut_on_primary_usb():
        self._disable_export()
        self._blocked_reason = tr("Disconnect the USB accessory from the primary USB-C port before using USB Export Mode.")
        return

      status = parse_usb_export_status(ui_state.params.get(USB_EXPORT_STATUS_PARAM))
      export_mode = ui_state.params.get_bool("UsbExportMode")
      if status.state == "error":
        self._set_error(status.error or tr("USB Export Mode failed to start. Check the USB connection and try again."))
        return
      if not export_mode:
        self._set_error(tr("USB Export Mode failed to start. Check the USB connection and try again."))
        return
      if status.state == "ready" and status.summary is not None:
        self._summary = status.summary
        self._ready = True

      self._host_connected = usb_host_connected()
      if self._host_connected:
        device.set_override_interactive_timeout(300)

  def _status_text_and_color(self) -> tuple[str, rl.Color]:
    if self._error_message:
      return tr("Export Failed"), STATUS_BLOCKED_COLOR
    if self._blocked_reason:
      return tr("Unavailable"), STATUS_BLOCKED_COLOR
    if not self._ready:
      return tr("Preparing USB Export Mode..."), STATUS_WAITING_COLOR
    if self._host_connected:
      return tr("Connected to computer (Read-Only)"), STATUS_CONNECTED_COLOR
    return tr("Waiting for USB-C computer connection..."), STATUS_WAITING_COLOR

  def _render(self, rect: rl.Rectangle) -> int:
    dialog_rect = rl.Rectangle(
      OUTER_MARGIN,
      OUTER_MARGIN,
      gui_app.width - 2 * OUTER_MARGIN,
      gui_app.height - 2 * OUTER_MARGIN,
    )
    rl.draw_rectangle_rounded(dialog_rect, 0.04, 10, BACKGROUND_COLOR)

    x = dialog_rect.x + INNER_MARGIN
    y = dialog_rect.y + INNER_MARGIN
    max_width = int(dialog_rect.width - 2 * INNER_MARGIN)

    title_font = gui_app.font(FontWeight.BOLD)
    body_font = gui_app.font(FontWeight.NORMAL)

    # Title
    rl.draw_text_ex(title_font, tr("USB Export Mode"), rl.Vector2(x, y), 68, 0.0, TEXT_PRIMARY)
    y += 90

    # Connection status indicator
    status_text, status_color = self._status_text_and_color()
    rl.draw_circle(int(x + 14), int(y + 24), 14, status_color)
    rl.draw_text_ex(title_font, status_text, rl.Vector2(x + 44, y), 46, 0.0, status_color)
    y += 74

    if self._error_message:
      for line in wrap_text(body_font, self._error_message, 42, max_width):
        rl.draw_text_ex(body_font, line, rl.Vector2(x, y), 42, 0.0, TEXT_SECONDARY)
        y += 54
    elif self._blocked_reason:
      for line in wrap_text(body_font, self._blocked_reason, 42, max_width):
        rl.draw_text_ex(body_font, line, rl.Vector2(x, y), 42, 0.0, TEXT_SECONDARY)
        y += 54
    else:
      if self._ready:
        summary_line = tr("{} segments ({} bookmarked) • {} video files • Read-Only").format(
          self._summary.segment_count,
          self._summary.bookmarked_count,
          self._summary.file_count,
        )
      else:
        summary_line = tr("Scanning recorded clips in the background...")
      rl.draw_text_ex(body_font, summary_line, rl.Vector2(x, y), 38, 0.0, TEXT_PRIMARY)
      y += 66

      instructions = [
        tr("1. Connect a USB-C cable between this device and your Windows, macOS, or Linux computer."),
        tr("2. Open the OPENPILOT drive to copy clips from Bookmarked/ or Routes/."),
        tr("3. Safely eject the drive on your computer before exiting USB Export Mode."),
      ]
      if self._adb_was_enabled:
        instructions.append(tr("ADB over USB is temporarily paused and will be restored when you exit."))

      for item in instructions:
        for line in wrap_text(body_font, item, 36, max_width):
          rl.draw_text_ex(body_font, line, rl.Vector2(x, y), 36, 0.0, TEXT_SECONDARY)
          y += 46
        y += 14

    if rl.is_key_pressed(rl.KeyboardKey.KEY_ESCAPE):
      self._on_exit()

    button_y = dialog_rect.y + dialog_rect.height - BUTTON_HEIGHT - INNER_MARGIN
    full_width = dialog_rect.width - 2 * INNER_MARGIN
    if self._error_message:
      half_width = (full_width - BUTTON_GAP) / 2
      exit_rect = rl.Rectangle(dialog_rect.x + INNER_MARGIN, button_y, half_width, BUTTON_HEIGHT)
      retry_rect = rl.Rectangle(dialog_rect.x + INNER_MARGIN + half_width + BUTTON_GAP, button_y, half_width, BUTTON_HEIGHT)
      self._exit_btn.render(exit_rect)
      self._retry_btn.render(retry_rect)
    else:
      button_rect = rl.Rectangle(dialog_rect.x + INNER_MARGIN, button_y, full_width, BUTTON_HEIGHT)
      self._exit_btn.render(button_rect)
    return -1
