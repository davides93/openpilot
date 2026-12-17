import time

from openpilot.common.hardware.hw import Paths
from openpilot.common.hardware.usb import chestnut_on_primary_usb, usb_host_connected
from openpilot.selfdrive.ui.mici.widgets.button import GreyBigButton
from openpilot.selfdrive.ui.ui_state import device, ui_state
from openpilot.system.hardware.usb_export import ExportSummary, scan_dashcam_segments, summarize_segments
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets.scroller import NavScroller

HOST_POLL_INTERVAL = 0.25


class UsbExportScroller(NavScroller):
  """Offroad read-only USB dashcam export modal for comma four (mici)."""

  def __init__(self):
    super().__init__()
    self._active = False
    self._blocked_reason: str | None = None
    self._host_connected = False
    self._last_host_poll = 0.0
    self._summary = ExportSummary(0, 0, 0, 0)
    self._adb_was_enabled = False

    info_icon = gui_app.texture("icons_mici/settings/device/info.png", 64, 64)
    cam_icon = gui_app.texture("icons_mici/settings/device/cameras.png", 64, 64)

    self._status_card = GreyBigButton("usb export mode", "starting...", info_icon)
    self._clips_card = GreyBigButton("recorded clips", "", cam_icon)
    self._eject_card = GreyBigButton(
      "safe disconnect",
      "eject OPENPILOT drive on your computer, then swipe down to exit.",
    )
    self._scroller.add_widgets([
      self._status_card,
      self._clips_card,
      self._eject_card,
    ])

  @property
  def active(self) -> bool:
    return self._active

  @property
  def host_connected(self) -> bool:
    return self._host_connected

  @property
  def blocked_reason(self) -> str | None:
    return self._blocked_reason

  def _enable_export(self) -> None:
    if not ui_state.is_offroad() or ui_state.ignition:
      self._blocked_reason = "vehicle must be off"
      self._refresh_cards()
      return
    if ui_state.chestnut_present or chestnut_on_primary_usb():
      self._blocked_reason = "disconnect chestnut\nfrom primary USB"
      self._refresh_cards()
      return

    self._blocked_reason = None
    self._adb_was_enabled = ui_state.params.get_bool("AdbEnabled")
    segments = scan_dashcam_segments(Paths.log_root())
    self._summary = summarize_segments(segments)
    ui_state.params.put_bool("UsbExportMode", True, block=True)
    self._active = True
    self._host_connected = usb_host_connected()
    self._last_host_poll = time.monotonic()
    self._refresh_cards()

  def _disable_export(self) -> None:
    if self._active or ui_state.params.get_bool("UsbExportMode"):
      ui_state.params.put_bool("UsbExportMode", False, block=True)
    self._active = False

  def _refresh_cards(self) -> None:
    if self._blocked_reason:
      self._status_card.set_value(self._blocked_reason)
      self._clips_card.set_visible(False)
      self._eject_card.set_visible(False)
      return

    self._clips_card.set_visible(True)
    self._eject_card.set_visible(True)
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
      self._disable_export()
      self.dismiss()
      return

    if not self._active:
      return

    if ui_state.chestnut_present or chestnut_on_primary_usb():
      self._disable_export()
      self._blocked_reason = "disconnect chestnut\nfrom primary USB"
      self._refresh_cards()
      return

    now = time.monotonic()
    if now - self._last_host_poll >= HOST_POLL_INTERVAL:
      connected = usb_host_connected()
      self._last_host_poll = now
      if connected != self._host_connected:
        self._host_connected = connected
        self._refresh_cards()
      if connected:
        device.set_override_interactive_timeout(300)
