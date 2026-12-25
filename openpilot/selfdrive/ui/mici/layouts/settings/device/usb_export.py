from openpilot.selfdrive.ui.lib.usb_export import UsbExportBlockReason, UsbExportSession
from openpilot.selfdrive.ui.mici.widgets.button import GreyBigButton
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets.scroller import NavScroller


class UsbExportScroller(NavScroller):
  """Offroad read-only USB dashcam export modal for comma four (mici)."""

  def __init__(self, session: UsbExportSession | None = None):
    super().__init__()
    self._session = session if session is not None else UsbExportSession()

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
    return self._session.active

  @property
  def host_connected(self) -> bool:
    return self._session.host_connected

  @property
  def blocked_reason(self) -> str | None:
    if self._session.blocked_reason == UsbExportBlockReason.NOT_OFFROAD:
      return "vehicle must be off"
    if self._session.blocked_reason == UsbExportBlockReason.CHESTNUT_PRESENT:
      return "disconnect chestnut\nfrom primary USB"
    return None

  def _refresh_cards(self) -> None:
    blocked_reason = self.blocked_reason
    if blocked_reason:
      self._status_card.set_value(blocked_reason)
      self._clips_card.set_visible(False)
      self._eject_card.set_visible(False)
      return

    self._clips_card.set_visible(True)
    self._eject_card.set_visible(True)
    if self.host_connected:
      self._status_card.set_value("connected (read-only)\nswipe down to exit")
    else:
      self._status_card.set_value("connect USB-C to PC\n(read-only drive)")

    summary = self._session.summary
    self._clips_card.set_value(
      f"{summary.segment_count} segments • {summary.bookmarked_count} bookmarked\n" +
      f"{summary.file_count} video files"
    )
    if self._session.adb_was_enabled:
      self._eject_card.set_value("eject OPENPILOT drive first. ADB resumes on exit.")
    else:
      self._eject_card.set_value("eject OPENPILOT drive on your computer, then swipe down to exit.")

  def show_event(self) -> None:
    super().show_event()
    self._session.start()
    self._refresh_cards()

  def hide_event(self) -> None:
    super().hide_event()
    self._session.stop()

  def _update_state(self) -> None:
    super()._update_state()
    result = self._session.update()
    if result.should_dismiss:
      self.dismiss()
      return
    if result.state_changed:
      self._refresh_cards()
