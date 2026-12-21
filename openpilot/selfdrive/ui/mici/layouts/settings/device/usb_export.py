import time

from openpilot.common.hardware.usb import chestnut_on_primary_usb, usb_host_connected
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, GreyBigButton
from openpilot.selfdrive.ui.ui_state import device, ui_state
from openpilot.system.hardware.usb_export import (
  USB_EXPORT_STATUS_PARAM,
  USB_EXPORT_STATUS_STARTING,
  ExportSummary,
  parse_usb_export_status,
)
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets.scroller import NavScroller

HOST_POLL_INTERVAL = 0.25
USB_ACCESSORY_BLOCKED_TEXT = "disconnect USB accessory\nfrom primary USB-C port"
DEFAULT_ERROR_TEXT = "export failed\ntap retry or swipe down"


class UsbExportScroller(NavScroller):
  """Offroad read-only USB dashcam export modal for comma four (mici)."""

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

    info_icon = gui_app.texture("icons_mici/settings/device/info.png", 64, 64)
    cam_icon = gui_app.texture("icons_mici/settings/device/cameras.png", 64, 64)

    self._status_card = GreyBigButton("usb export mode", "starting...", info_icon)
    self._retry_btn = BigButton("retry", "restart export")
    self._retry_btn.set_click_callback(self._on_retry)
    self._retry_btn.set_visible(False)
    self._clips_card = GreyBigButton("recorded clips", "", cam_icon)
    self._eject_card = GreyBigButton(
      "safe disconnect",
      "eject OPENPILOT drive on your computer, then swipe down to exit.",
    )
    self._scroller.add_widgets([
      self._status_card,
      self._retry_btn,
      self._clips_card,
      self._eject_card,
    ])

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
      self._blocked_reason = "vehicle must be off"
      self._refresh_cards()
      return
    if ui_state.chestnut_present or chestnut_on_primary_usb():
      self._blocked_reason = USB_ACCESSORY_BLOCKED_TEXT
      self._refresh_cards()
      return

    self._blocked_reason = None
    self._adb_was_enabled = ui_state.params.get_bool("AdbEnabled")
    ui_state.params.put(USB_EXPORT_STATUS_PARAM, USB_EXPORT_STATUS_STARTING, block=True)
    ui_state.params.put_bool("UsbExportMode", True, block=True)
    self._active = True
    self._host_connected = usb_host_connected()
    self._refresh_cards()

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
    self._refresh_cards()

  def _on_retry(self) -> None:
    self._enable_export()

  def _refresh_cards(self) -> None:
    if self._error_message:
      self._status_card.set_value(self._error_message)
      self._retry_btn.set_visible(True)
      self._clips_card.set_visible(False)
      self._eject_card.set_visible(False)
      return

    self._retry_btn.set_visible(False)
    if self._blocked_reason:
      self._status_card.set_value(self._blocked_reason)
      self._clips_card.set_visible(False)
      self._eject_card.set_visible(False)
      return

    self._clips_card.set_visible(True)
    self._eject_card.set_visible(True)
    if not self._ready:
      self._status_card.set_value("preparing drive...\nscanning clips")
      self._clips_card.set_value("scanning recorded clips...")
    else:
      if self._host_connected:
        self._status_card.set_value("connected (read-only)\nswipe down to exit")
      else:
        self._status_card.set_value("connect USB-C to PC\n(read-only drive)")

      self._clips_card.set_value(
        f"{self._summary.segment_count} segments • {self._summary.bookmarked_count} bookmarked\n" +
        f"{self._summary.file_count} video files"
      )
    if self._adb_was_enabled:
      self._eject_card.set_value("eject OPENPILOT drive first. ADB resumes on exit.")
    else:
      self._eject_card.set_value("eject OPENPILOT drive on your computer, then swipe down to exit.")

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
        self._disable_export()
        self.dismiss()
        return
      if not self._error_message and self._blocked_reason != "vehicle must be off":
        self._blocked_reason = "vehicle must be off"
        self._refresh_cards()
      return

    if not self._active:
      if self._error_message:
        return
      now = time.monotonic()
      if now - self._last_host_poll >= HOST_POLL_INTERVAL:
        self._last_host_poll = now
        if ui_state.chestnut_present or chestnut_on_primary_usb():
          if self._blocked_reason != USB_ACCESSORY_BLOCKED_TEXT:
            self._blocked_reason = USB_ACCESSORY_BLOCKED_TEXT
            self._refresh_cards()
        else:
          self._enable_export()
      return

    if ui_state.chestnut_present:
      self._disable_export()
      self._blocked_reason = USB_ACCESSORY_BLOCKED_TEXT
      self._last_host_poll = time.monotonic()
      self._refresh_cards()
      return

    now = time.monotonic()
    if now - self._last_host_poll >= HOST_POLL_INTERVAL:
      self._last_host_poll = now
      if chestnut_on_primary_usb():
        self._disable_export()
        self._blocked_reason = USB_ACCESSORY_BLOCKED_TEXT
        self._refresh_cards()
        return

      status = parse_usb_export_status(ui_state.params.get(USB_EXPORT_STATUS_PARAM))
      export_mode = ui_state.params.get_bool("UsbExportMode")
      if status.state == "error":
        self._set_error(status.error or DEFAULT_ERROR_TEXT)
        return
      if not export_mode:
        self._set_error(DEFAULT_ERROR_TEXT)
        return

      changed = False
      if status.state == "ready" and status.summary is not None:
        if not self._ready or self._summary != status.summary:
          self._summary = status.summary
          self._ready = True
          changed = True

      connected = usb_host_connected()
      if connected != self._host_connected:
        self._host_connected = connected
        changed = True
      if changed:
        self._refresh_cards()
      if connected:
        device.set_override_interactive_timeout(300)
