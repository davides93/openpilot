import unittest
from unittest.mock import MagicMock, patch
import raylib_nb as rl

from openpilot.selfdrive.ui.mici.layouts.settings.device import usb_export as mici_usb_export
from openpilot.selfdrive.ui.mici.layouts.settings.device.usb_export import UsbExportScroller
from openpilot.selfdrive.ui.widgets import usb_export_dialog
from openpilot.selfdrive.ui.widgets.usb_export_dialog import HOST_POLL_INTERVAL, UsbExportDialog
from openpilot.system.hardware import usb_export as usb_export_mod
from openpilot.system.hardware.usb_export import USB_EXPORT_STATUS_PARAM, USB_EXPORT_STATUS_STARTING


class _FakeParams:
  def __init__(self, initial: dict[str, object] | None = None):
    self.data: dict[str, object] = dict(initial or {})

  def get(self, key: str, block: bool = False):
    return self.data.get(key)

  def put(self, key: str, dat: object, block: bool = False) -> None:
    self.data[key] = dat

  def remove(self, key: str) -> None:
    self.data.pop(key, None)

  def get_bool(self, key: str, block: bool = False) -> bool:
    return bool(self.data.get(key, False))

  def put_bool(self, key: str, val: bool, block: bool = False) -> None:
    self.data[key] = bool(val)


class _FakeUIState:
  def __init__(self, *, offroad: bool = True, ignition: bool = False, chestnut_present: bool = False):
    self._offroad = offroad
    self.ignition = ignition
    self.chestnut_present = chestnut_present
    self.params = _FakeParams()

  def is_offroad(self) -> bool:
    return self._offroad


def _fake_texture(width: int = 64, height: int = 64) -> rl.Texture:
  tex = MagicMock(spec=rl.Texture)
  tex.width = width
  tex.height = height
  return tex


def _fake_font() -> rl.Font:
  font = MagicMock(spec=rl.Font)
  font.texture = MagicMock()
  font.texture.id = 1
  return font


class TestUsbExportDialog(unittest.TestCase):
  def _make_dialog(self) -> UsbExportDialog:
    with patch("openpilot.system.ui.widgets.label.gui_app.font", side_effect=lambda *a, **kw: _fake_font()):
      return UsbExportDialog()

  def test_no_ui_thread_log_scan_and_async_ready_transition(self):
    state = _FakeUIState(offroad=True, ignition=False)
    now = [100.0]
    dialog = self._make_dialog()

    with (
      patch.object(usb_export_dialog, "ui_state", state),
      patch.object(usb_export_dialog, "device", MagicMock()),
      patch.object(usb_export_dialog, "chestnut_on_primary_usb", return_value=False),
      patch.object(usb_export_dialog, "usb_host_connected", return_value=False),
      patch.object(usb_export_dialog.time, "monotonic", side_effect=lambda: now[0]),
      patch.object(usb_export_mod, "scan_dashcam_segments", side_effect=AssertionError("must not scan on UI thread")),
    ):
      dialog.show_event()
      assert dialog.active is True
      assert dialog.ready is False
      assert state.params.get(USB_EXPORT_STATUS_PARAM) == USB_EXPORT_STATUS_STARTING
      assert state.params.get_bool("UsbExportMode") is True

      status_text, _ = dialog._status_text_and_color()
      assert "Preparing" in status_text

      # Daemon finishes background scan and publishes ready counts
      state.params.put(USB_EXPORT_STATUS_PARAM, "ready:14:4:32")
      now[0] += HOST_POLL_INTERVAL
      dialog._update_state()
      assert dialog.active is True
      assert dialog.ready is True
      assert dialog._summary.segment_count == 14
      assert dialog._summary.bookmarked_count == 4
      assert dialog._summary.file_count == 32

  def test_ignition_on_does_not_dismiss_on_frame_one_and_auto_starts_when_off(self):
    state = _FakeUIState(offroad=True, ignition=True)
    now = [100.0]
    dialog = self._make_dialog()

    with (
      patch.object(usb_export_dialog, "ui_state", state),
      patch.object(usb_export_dialog, "device", MagicMock()),
      patch.object(usb_export_dialog, "chestnut_on_primary_usb", return_value=False),
      patch.object(usb_export_dialog, "usb_host_connected", return_value=False),
      patch.object(usb_export_dialog.gui_app, "pop_widget") as mock_pop,
      patch.object(usb_export_dialog.time, "monotonic", side_effect=lambda: now[0]),
    ):
      dialog.show_event()
      assert dialog.active is False
      assert dialog.blocked_reason is not None
      assert "vehicle is off" in dialog.blocked_reason

      # Frame 1 update must NOT auto-dismiss
      dialog._update_state()
      mock_pop.assert_not_called()
      assert dialog.active is False
      assert state.params.get_bool("UsbExportMode") is False

      # Turn ignition off -> auto-starts on next poll interval
      state.ignition = False
      now[0] += HOST_POLL_INTERVAL
      dialog._update_state()
      mock_pop.assert_not_called()
      assert dialog.active is True
      assert dialog.blocked_reason is None
      assert state.params.get_bool("UsbExportMode") is True

  def test_ignition_on_during_active_export_tears_down_and_dismisses(self):
    state = _FakeUIState(offroad=True, ignition=False)
    now = [100.0]
    dialog = self._make_dialog()

    with (
      patch.object(usb_export_dialog, "ui_state", state),
      patch.object(usb_export_dialog, "device", MagicMock()),
      patch.object(usb_export_dialog, "chestnut_on_primary_usb", return_value=False),
      patch.object(usb_export_dialog, "usb_host_connected", return_value=False),
      patch.object(usb_export_dialog.gui_app, "pop_widget") as mock_pop,
      patch.object(usb_export_dialog.time, "monotonic", side_effect=lambda: now[0]),
    ):
      dialog.show_event()
      assert dialog.active is True
      assert state.params.get_bool("UsbExportMode") is True

      state.ignition = True
      dialog._update_state()
      assert dialog.active is False
      assert state.params.get_bool("UsbExportMode") is False
      mock_pop.assert_called_once()

  def test_usb_accessory_block_uses_plain_language_and_recovers_on_unplug(self):
    state = _FakeUIState(offroad=True, ignition=False)
    accessory_attached = [True]
    now = [100.0]
    dialog = self._make_dialog()

    with (
      patch.object(usb_export_dialog, "ui_state", state),
      patch.object(usb_export_dialog, "device", MagicMock()),
      patch.object(usb_export_dialog, "chestnut_on_primary_usb", side_effect=lambda: accessory_attached[0]),
      patch.object(usb_export_dialog, "usb_host_connected", return_value=False),
      patch.object(usb_export_dialog.time, "monotonic", side_effect=lambda: now[0]),
    ):
      dialog.show_event()
      assert dialog.active is False
      assert dialog.blocked_reason is not None
      assert "USB accessory" in dialog.blocked_reason
      assert "Chestnut" not in dialog.blocked_reason

      accessory_attached[0] = False
      now[0] += HOST_POLL_INTERVAL
      dialog._update_state()
      assert dialog.active is True
      assert dialog.blocked_reason is None
      assert state.params.get_bool("UsbExportMode") is True

  def test_daemon_error_surfaces_and_retry_restarts_export(self):
    state = _FakeUIState(offroad=True, ignition=False)
    now = [100.0]
    dialog = self._make_dialog()

    with (
      patch.object(usb_export_dialog, "ui_state", state),
      patch.object(usb_export_dialog, "device", MagicMock()),
      patch.object(usb_export_dialog, "chestnut_on_primary_usb", return_value=False),
      patch.object(usb_export_dialog, "usb_host_connected", return_value=False),
      patch.object(usb_export_dialog.time, "monotonic", side_effect=lambda: now[0]),
    ):
      dialog.show_event()
      assert dialog.active is True

      # Daemon fails and writes error status before clearing UsbExportMode
      state.params.put(USB_EXPORT_STATUS_PARAM, "error:UDC busy")
      state.params.put_bool("UsbExportMode", False)
      now[0] += HOST_POLL_INTERVAL
      dialog._update_state()
      assert dialog.active is False
      assert dialog.error_message == "UDC busy"

      # Clicking Retry restarts export and resets status to starting
      dialog._on_retry()
      assert dialog.active is True
      assert dialog.error_message is None
      assert state.params.get(USB_EXPORT_STATUS_PARAM) == USB_EXPORT_STATUS_STARTING
      assert state.params.get_bool("UsbExportMode") is True

      # Unexpected UsbExportMode reset without error status also surfaces error
      state.params.put_bool("UsbExportMode", False)
      now[0] += HOST_POLL_INTERVAL
      dialog._update_state()
      assert dialog.active is False
      assert dialog.error_message is not None


class TestUsbExportScroller(unittest.TestCase):
  def _make_scroller(self) -> UsbExportScroller:
    with (
      patch.object(mici_usb_export.gui_app, "texture", side_effect=lambda *a, **kw: _fake_texture()),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", side_effect=lambda *a, **kw: _fake_texture()),
      patch("openpilot.system.ui.widgets.label.gui_app.font", side_effect=lambda *a, **kw: _fake_font()),
    ):
      return UsbExportScroller()

  def test_no_ui_thread_log_scan_and_async_ready_transition(self):
    state = _FakeUIState(offroad=True, ignition=False)
    now = [100.0]
    scroller = self._make_scroller()

    with (
      patch.object(mici_usb_export, "ui_state", state),
      patch.object(mici_usb_export, "device", MagicMock()),
      patch.object(mici_usb_export, "chestnut_on_primary_usb", return_value=False),
      patch.object(mici_usb_export, "usb_host_connected", return_value=False),
      patch.object(mici_usb_export.time, "monotonic", side_effect=lambda: now[0]),
      patch.object(usb_export_mod, "scan_dashcam_segments", side_effect=AssertionError("must not scan on UI thread")),
    ):
      scroller.show_event()
      assert scroller.active is True
      assert scroller.ready is False
      assert "preparing" in scroller._status_card.get_value()

      state.params.put(USB_EXPORT_STATUS_PARAM, "ready:8:2:16")
      now[0] += HOST_POLL_INTERVAL
      scroller._update_state()
      assert scroller.active is True
      assert scroller.ready is True
      assert "8 segments • 2 bookmarked" in scroller._clips_card.get_value()
      assert "16 video files" in scroller._clips_card.get_value()

  def test_ignition_on_does_not_dismiss_on_frame_one_and_auto_starts_when_off(self):
    state = _FakeUIState(offroad=True, ignition=True)
    now = [100.0]
    scroller = self._make_scroller()

    with (
      patch.object(mici_usb_export, "ui_state", state),
      patch.object(mici_usb_export, "device", MagicMock()),
      patch.object(mici_usb_export, "chestnut_on_primary_usb", return_value=False),
      patch.object(mici_usb_export, "usb_host_connected", return_value=False),
      patch.object(scroller, "dismiss") as mock_dismiss,
      patch.object(mici_usb_export.time, "monotonic", side_effect=lambda: now[0]),
    ):
      scroller.show_event()
      assert scroller.active is False
      assert scroller.blocked_reason == "vehicle must be off"

      scroller._update_state()
      mock_dismiss.assert_not_called()

      state.ignition = False
      now[0] += HOST_POLL_INTERVAL
      scroller._update_state()
      mock_dismiss.assert_not_called()
      assert scroller.active is True
      assert state.params.get_bool("UsbExportMode") is True

  def test_ignition_on_during_active_export_tears_down_and_dismisses(self):
    state = _FakeUIState(offroad=True, ignition=False)
    now = [100.0]
    scroller = self._make_scroller()

    with (
      patch.object(mici_usb_export, "ui_state", state),
      patch.object(mici_usb_export, "device", MagicMock()),
      patch.object(mici_usb_export, "chestnut_on_primary_usb", return_value=False),
      patch.object(mici_usb_export, "usb_host_connected", return_value=False),
      patch.object(scroller, "dismiss") as mock_dismiss,
      patch.object(mici_usb_export.time, "monotonic", side_effect=lambda: now[0]),
    ):
      scroller.show_event()
      assert scroller.active is True

      state.ignition = True
      scroller._update_state()
      assert scroller.active is False
      assert state.params.get_bool("UsbExportMode") is False
      mock_dismiss.assert_called_once()

  def test_usb_accessory_block_uses_plain_language_and_recovers_on_unplug(self):
    state = _FakeUIState(offroad=True, ignition=False)
    accessory_attached = [True]
    now = [100.0]
    scroller = self._make_scroller()

    with (
      patch.object(mici_usb_export, "ui_state", state),
      patch.object(mici_usb_export, "device", MagicMock()),
      patch.object(mici_usb_export, "chestnut_on_primary_usb", side_effect=lambda: accessory_attached[0]),
      patch.object(mici_usb_export, "usb_host_connected", return_value=False),
      patch.object(mici_usb_export.time, "monotonic", side_effect=lambda: now[0]),
    ):
      scroller.show_event()
      assert scroller.active is False
      assert scroller.blocked_reason is not None
      assert "USB accessory" in scroller.blocked_reason
      assert "chestnut" not in scroller.blocked_reason.lower()

      accessory_attached[0] = False
      now[0] += HOST_POLL_INTERVAL
      scroller._update_state()
      assert scroller.active is True
      assert scroller.blocked_reason is None

  def test_daemon_error_shows_retry_button_and_restarts_on_click(self):
    state = _FakeUIState(offroad=True, ignition=False)
    now = [100.0]
    scroller = self._make_scroller()

    with (
      patch.object(mici_usb_export, "ui_state", state),
      patch.object(mici_usb_export, "device", MagicMock()),
      patch.object(mici_usb_export, "chestnut_on_primary_usb", return_value=False),
      patch.object(mici_usb_export, "usb_host_connected", return_value=False),
      patch.object(mici_usb_export.time, "monotonic", side_effect=lambda: now[0]),
    ):
      scroller.show_event()
      assert scroller._retry_btn.is_visible is False

      state.params.put(USB_EXPORT_STATUS_PARAM, "error:NBD unavailable")
      state.params.put_bool("UsbExportMode", False)
      now[0] += HOST_POLL_INTERVAL
      scroller._update_state()
      assert scroller.active is False
      assert scroller.error_message == "NBD unavailable"
      assert scroller._retry_btn.is_visible is True
      assert scroller._clips_card.is_visible is False

      assert scroller._retry_btn._click_callback is not None
      scroller._retry_btn._click_callback()
      assert scroller.active is True
      assert scroller.error_message is None
      assert scroller._retry_btn.is_visible is False
      assert state.params.get(USB_EXPORT_STATUS_PARAM) == USB_EXPORT_STATUS_STARTING
      assert state.params.get_bool("UsbExportMode") is True


if __name__ == "__main__":
  unittest.main()
