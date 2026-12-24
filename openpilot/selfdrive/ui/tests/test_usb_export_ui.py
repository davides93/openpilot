import ast
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.selfdrive.ui.lib.usb_export import (
  UsbExportBlockReason,
  UsbExportSession,
  UsbExportUpdateResult,
)
from openpilot.selfdrive.ui.mici.layouts.settings.device.usb_export import UsbExportScroller
from openpilot.selfdrive.ui.widgets.usb_export_dialog import (
  STATUS_BLOCKED_COLOR,
  STATUS_CONNECTED_COLOR,
  STATUS_WAITING_COLOR,
  UsbExportDialog,
)
from openpilot.system.hardware.usb_export import DashcamFile, DashcamSegment


class FakeParams:
  def __init__(self, initial: dict[str, bool] | None = None):
    self.data: dict[str, bool] = dict(initial or {})
    self.put_calls: list[tuple[str, bool, bool]] = []

  def get_bool(self, key: str, block: bool = False) -> bool:
    return bool(self.data.get(key, False))

  def put_bool(self, key: str, val: bool, block: bool = False) -> None:
    self.put_calls.append((key, bool(val), block))
    self.data[key] = bool(val)


class FakeUIState:
  def __init__(
    self,
    *,
    offroad: bool = True,
    ignition: bool = False,
    chestnut_present: bool = False,
    params: FakeParams | None = None,
  ):
    self._offroad = offroad
    self.ignition = ignition
    self.chestnut_present = chestnut_present
    self.params = params if params is not None else FakeParams()

  def is_offroad(self) -> bool:
    return self._offroad

  def set_offroad(self, offroad: bool) -> None:
    self._offroad = offroad


class FakeDevice:
  def __init__(self):
    self.timeout_calls: list[int | None] = []

  def set_override_interactive_timeout(self, timeout: int | None) -> None:
    self.timeout_calls.append(timeout)


def _sample_segments() -> list[DashcamSegment]:
  return [
    DashcamSegment(
      name="2026-01-01--00-00-00--0",
      route="2026-01-01--00-00-00",
      segment_num=0,
      date="2026-01-01",
      path=Path("/data/media/0/realdata/2026-01-01--00-00-00--0"),
      bookmarked=True,
      files=(
        DashcamFile("fcamera.hevc", Path("/tmp/f0"), 1024, 1.0),
        DashcamFile("qcamera.ts", Path("/tmp/q0"), 256, 1.0),
      ),
    ),
    DashcamSegment(
      name="2026-01-01--00-00-00--1",
      route="2026-01-01--00-00-00",
      segment_num=1,
      date="2026-01-01",
      path=Path("/data/media/0/realdata/2026-01-01--00-00-00--1"),
      bookmarked=False,
      files=(DashcamFile("fcamera.hevc", Path("/tmp/f1"), 2048, 2.0),),
    ),
  ]


class TestUsbExportSession(unittest.TestCase):
  def test_module_has_zero_raylib_imports(self):
    module_path = Path(__file__).resolve().parents[1] / "lib" / "usb_export.py"
    tree = ast.parse(module_path.read_text())
    imported_modules: set[str] = set()
    for node in ast.walk(tree):
      if isinstance(node, ast.Import):
        for alias in node.names:
          imported_modules.add(alias.name)
      elif isinstance(node, ast.ImportFrom) and node.module:
        imported_modules.add(node.module)
    assert not any("raylib" in name for name in imported_modules)

  def test_start_blocked_when_not_offroad_or_ignition_on(self):
    for offroad, ignition in ((False, False), (True, True), (False, True)):
      ui_state = FakeUIState(offroad=offroad, ignition=ignition)
      device = FakeDevice()
      scan_mock = MagicMock()
      session = UsbExportSession(
        ui_state=ui_state,
        device=device,
        chestnut_on_primary_usb=lambda: False,
        usb_host_connected=lambda: False,
        scan_dashcam_segments=scan_mock,
        log_root_provider=lambda: "/tmp/logs",
        clock=lambda: 10.0,
      )

      assert session.start() is False
      assert device.timeout_calls == [300]
      assert not session.active
      assert session.blocked_reason == UsbExportBlockReason.NOT_OFFROAD
      assert ui_state.params.put_calls == []
      scan_mock.assert_not_called()

  def test_start_blocked_when_chestnut_present(self):
    # Case 1: ui_state.chestnut_present is True (short-circuits primary USB probe)
    ui_state = FakeUIState(offroad=True, ignition=False, chestnut_present=True)
    device = FakeDevice()
    chestnut_probe = MagicMock(return_value=False)
    session = UsbExportSession(
      ui_state=ui_state,
      device=device,
      chestnut_on_primary_usb=chestnut_probe,
      usb_host_connected=lambda: False,
      scan_dashcam_segments=lambda _root: [],
      log_root_provider=lambda: "/tmp/logs",
      clock=lambda: 10.0,
    )

    assert session.start() is False
    assert device.timeout_calls == [300]
    assert not session.active
    assert session.blocked_reason == UsbExportBlockReason.CHESTNUT_PRESENT
    assert ui_state.params.put_calls == []
    chestnut_probe.assert_not_called()

    # Case 2: chestnut_on_primary_usb() returns True
    ui_state2 = FakeUIState(offroad=True, ignition=False, chestnut_present=False)
    device2 = FakeDevice()
    session2 = UsbExportSession(
      ui_state=ui_state2,
      device=device2,
      chestnut_on_primary_usb=lambda: True,
      usb_host_connected=lambda: False,
      scan_dashcam_segments=lambda _root: [],
      log_root_provider=lambda: "/tmp/logs",
      clock=lambda: 10.0,
    )

    assert session2.start() is False
    assert device2.timeout_calls == [300]
    assert not session2.active
    assert session2.blocked_reason == UsbExportBlockReason.CHESTNUT_PRESENT
    assert ui_state2.params.put_calls == []

  def test_start_snapshots_adb_scans_segments_and_enables_export(self):
    for adb_enabled in (False, True):
      params = FakeParams({"AdbEnabled": adb_enabled})
      ui_state = FakeUIState(offroad=True, ignition=False, params=params)
      device = FakeDevice()
      scan_mock = MagicMock(return_value=_sample_segments())
      session = UsbExportSession(
        ui_state=ui_state,
        device=device,
        chestnut_on_primary_usb=lambda: False,
        usb_host_connected=lambda: True,
        scan_dashcam_segments=scan_mock,
        log_root_provider=lambda: "/custom/log/root",
        clock=lambda: 42.0,
      )

      assert session.start() is True
      assert device.timeout_calls == [300]
      assert session.active is True
      assert session.blocked_reason is None
      assert session.adb_was_enabled is adb_enabled
      assert session.host_connected is True
      assert session.summary.segment_count == 2
      assert session.summary.bookmarked_count == 1
      assert session.summary.file_count == 3
      assert session.summary.total_bytes == 3328
      scan_mock.assert_called_once_with("/custom/log/root")
      assert params.put_calls == [("UsbExportMode", True, True)]

  def test_stop_teardown_behavior_and_timeout_reset(self):
    # Active session -> clears UsbExportMode with block=True and resets timeout to None
    params = FakeParams()
    ui_state = FakeUIState(params=params)
    device = FakeDevice()
    session = UsbExportSession(
      ui_state=ui_state,
      device=device,
      chestnut_on_primary_usb=lambda: False,
      usb_host_connected=lambda: False,
      scan_dashcam_segments=lambda _root: [],
      log_root_provider=lambda: "/tmp/logs",
      clock=lambda: 1.0,
    )
    assert session.start() is True
    session.stop()
    assert session.active is False
    assert params.put_calls == [
      ("UsbExportMode", True, True),
      ("UsbExportMode", False, True),
    ]
    assert device.timeout_calls == [300, None]

    # Calling stop() again when inactive and param already False does not write param again
    session.stop()
    assert len(params.put_calls) == 2
    assert device.timeout_calls == [300, None, None]

    # Inactive session with stale UsbExportMode=True still clears param with block=True
    stale_params = FakeParams({"UsbExportMode": True})
    stale_ui_state = FakeUIState(params=stale_params)
    stale_device = FakeDevice()
    stale_session = UsbExportSession(
      ui_state=stale_ui_state,
      device=stale_device,
      chestnut_on_primary_usb=lambda: False,
      usb_host_connected=lambda: False,
      scan_dashcam_segments=lambda _root: [],
      log_root_provider=lambda: "/tmp/logs",
      clock=lambda: 1.0,
    )
    stale_session.stop()
    assert stale_params.put_calls == [("UsbExportMode", False, True)]
    assert stale_device.timeout_calls == [None]

  def test_update_dismisses_and_disables_on_ignition_or_onroad(self):
    for trigger in ("ignition", "onroad"):
      params = FakeParams()
      ui_state = FakeUIState(params=params)
      device = FakeDevice()
      session = UsbExportSession(
        ui_state=ui_state,
        device=device,
        chestnut_on_primary_usb=lambda: False,
        usb_host_connected=lambda: False,
        scan_dashcam_segments=lambda _root: [],
        log_root_provider=lambda: "/tmp/logs",
        clock=lambda: 5.0,
      )
      assert session.start() is True

      if trigger == "ignition":
        ui_state.ignition = True
      else:
        ui_state.set_offroad(False)

      result = session.update()
      assert result == UsbExportUpdateResult(should_dismiss=True, state_changed=True)
      assert session.active is False
      assert params.put_calls == [
        ("UsbExportMode", True, True),
        ("UsbExportMode", False, True),
      ]

    # Blocked (inactive) session also signals dismiss when ignition turns on
    blocked_ui_state = FakeUIState(chestnut_present=True)
    blocked_session = UsbExportSession(
      ui_state=blocked_ui_state,
      device=FakeDevice(),
      chestnut_on_primary_usb=lambda: False,
      usb_host_connected=lambda: False,
      scan_dashcam_segments=lambda _root: [],
      log_root_provider=lambda: "/tmp/logs",
      clock=lambda: 5.0,
    )
    assert blocked_session.start() is False
    blocked_ui_state.ignition = True
    assert blocked_session.update() == UsbExportUpdateResult(should_dismiss=True, state_changed=False)

  def test_update_aborts_on_mid_session_chestnut(self):
    for source in ("ui_state", "primary_usb"):
      params = FakeParams()
      ui_state = FakeUIState(params=params)
      device = FakeDevice()
      chestnut_usb = [False]
      host_probe = MagicMock(return_value=False)
      now = [10.0]

      session = UsbExportSession(
        ui_state=ui_state,
        device=device,
        chestnut_on_primary_usb=lambda c=chestnut_usb: c[0],
        usb_host_connected=host_probe,
        scan_dashcam_segments=lambda _root: [],
        log_root_provider=lambda: "/tmp/logs",
        clock=lambda n=now: n[0],
      )
      assert session.start() is True
      assert host_probe.call_count == 1

      if source == "ui_state":
        ui_state.chestnut_present = True
      else:
        chestnut_usb[0] = True

      result = session.update()
      assert result == UsbExportUpdateResult(should_dismiss=False, state_changed=True)
      assert session.active is False
      assert session.blocked_reason == UsbExportBlockReason.CHESTNUT_PRESENT
      assert params.put_calls == [
        ("UsbExportMode", True, True),
        ("UsbExportMode", False, True),
      ]

      # Once inactive, subsequent updates do not poll USB host
      now[0] += 1.0
      assert session.update() == UsbExportUpdateResult(should_dismiss=False, state_changed=False)
      assert host_probe.call_count == 1

  def test_update_polls_host_every_quarter_second_and_renews_timeout(self):
    params = FakeParams()
    ui_state = FakeUIState(params=params)
    device = FakeDevice()
    now = [100.0]
    host_states = iter([False, True, True, False])
    host_probe = MagicMock(side_effect=lambda: next(host_states))

    session = UsbExportSession(
      ui_state=ui_state,
      device=device,
      chestnut_on_primary_usb=lambda: False,
      usb_host_connected=host_probe,
      scan_dashcam_segments=lambda _root: [],
      log_root_provider=lambda: "/tmp/logs",
      clock=lambda: now[0],
    )
    assert session.start() is True
    assert session.host_connected is False
    assert host_probe.call_count == 1
    assert device.timeout_calls == [300]

    # Before 0.25s elapsed: no poll
    now[0] += 0.24
    assert session.update() == UsbExportUpdateResult(should_dismiss=False, state_changed=False)
    assert host_probe.call_count == 1
    assert device.timeout_calls == [300]

    # At 0.25s elapsed: transitions False -> True, renews 300s timeout
    now[0] += 0.01
    assert session.update() == UsbExportUpdateResult(should_dismiss=False, state_changed=True)
    assert session.host_connected is True
    assert host_probe.call_count == 2
    assert device.timeout_calls == [300, 300]

    # Next 0.25s elapsed: stays True -> state_changed=False, still renews 300s timeout
    now[0] += 0.25
    assert session.update() == UsbExportUpdateResult(should_dismiss=False, state_changed=False)
    assert session.host_connected is True
    assert host_probe.call_count == 3
    assert device.timeout_calls == [300, 300, 300]

    # Next 0.25s elapsed: transitions True -> False -> state_changed=True, no timeout renewal
    now[0] += 0.25
    assert session.update() == UsbExportUpdateResult(should_dismiss=False, state_changed=True)
    assert session.host_connected is False
    assert host_probe.call_count == 4
    assert device.timeout_calls == [300, 300, 300]


class TestUsbExportDialog(unittest.TestCase):
  def _build_dialog(self, session: UsbExportSession) -> UsbExportDialog:
    with (
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=MagicMock()),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(100, 40)),
      patch("openpilot.system.ui.widgets.label.wrap_text", return_value=["Exit USB Export Mode"]),
    ):
      return UsbExportDialog(session=session)

  def test_delegates_lifecycle_properties_and_localized_copy(self):
    params = FakeParams()
    ui_state = FakeUIState(offroad=True, ignition=False, params=params)
    device = FakeDevice()
    host_connected = [False]
    now = [10.0]
    session = UsbExportSession(
      ui_state=ui_state,
      device=device,
      chestnut_on_primary_usb=lambda: False,
      usb_host_connected=lambda: host_connected[0],
      scan_dashcam_segments=lambda _root: _sample_segments(),
      log_root_provider=lambda: "/tmp/logs",
      clock=lambda: now[0],
    )
    dialog = self._build_dialog(session)

    dialog.show_event()
    assert dialog.active is True
    assert dialog.host_connected is False
    assert dialog.blocked_reason is None
    assert dialog._status_text_and_color()[1] == STATUS_WAITING_COLOR

    host_connected[0] = True
    now[0] += 0.25
    dialog._update_state()
    assert dialog.host_connected is True
    assert dialog._status_text_and_color()[1] == STATUS_CONNECTED_COLOR

    # Mid-session Chestnut abort maps to comma 3X copy and blocked status color
    ui_state.chestnut_present = True
    dialog._update_state()
    assert dialog.active is False
    assert dialog.blocked_reason == "Disconnect Chestnut from the primary USB-C port before using USB Export Mode."
    assert dialog._status_text_and_color()[1] == STATUS_BLOCKED_COLOR

    # Ignition dismisses dialog and stops session
    ui_state.ignition = True
    with patch("openpilot.selfdrive.ui.widgets.usb_export_dialog.gui_app.pop_widget") as mock_pop:
      dialog._update_state()
    mock_pop.assert_called_once()
    assert device.timeout_calls[-1] is None

    dialog.hide_event()
    assert device.timeout_calls[-1] is None

  def test_not_offroad_copy_mapping(self):
    ui_state = FakeUIState(offroad=False)
    session = UsbExportSession(
      ui_state=ui_state,
      device=FakeDevice(),
      chestnut_on_primary_usb=lambda: False,
      usb_host_connected=lambda: False,
      scan_dashcam_segments=lambda _root: [],
      log_root_provider=lambda: "/tmp/logs",
      clock=lambda: 0.0,
    )
    dialog = self._build_dialog(session)
    dialog.show_event()
    assert dialog.active is False
    assert dialog.blocked_reason == "USB Export Mode is only available while the vehicle is off."


class TestUsbExportScroller(unittest.TestCase):
  def _build_scroller(self, session: UsbExportSession) -> UsbExportScroller:
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.usb_export.gui_app.texture", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", return_value=MagicMock()),
      patch("openpilot.system.ui.widgets.scroller.gui_app.texture", return_value=MagicMock()),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=MagicMock()),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(50, 20)),
      patch("openpilot.system.ui.widgets.label.wrap_text", return_value=["text"]),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, _chars: (text, {})),
    ):
      return UsbExportScroller(session=session)

  def test_delegates_lifecycle_cards_and_compact_copy(self):
    params = FakeParams({"AdbEnabled": True})
    ui_state = FakeUIState(offroad=True, ignition=False, params=params)
    device = FakeDevice()
    host_connected = [False]
    now = [20.0]
    session = UsbExportSession(
      ui_state=ui_state,
      device=device,
      chestnut_on_primary_usb=lambda: False,
      usb_host_connected=lambda: host_connected[0],
      scan_dashcam_segments=lambda _root: _sample_segments(),
      log_root_provider=lambda: "/tmp/logs",
      clock=lambda: now[0],
    )
    scroller = self._build_scroller(session)

    scroller.show_event()
    assert scroller.active is True
    assert scroller.host_connected is False
    assert scroller.blocked_reason is None
    assert scroller._clips_card.is_visible
    assert scroller._eject_card.is_visible
    assert scroller._status_card.get_value() == "connect USB-C to PC\n(read-only drive)"
    assert scroller._eject_card.get_value() == "eject OPENPILOT drive first. ADB resumes on exit."

    # Host connection change refreshes cards
    host_connected[0] = True
    now[0] += 0.25
    with patch.object(scroller, "_refresh_cards", wraps=scroller._refresh_cards) as mock_refresh:
      scroller._update_state()
    mock_refresh.assert_called_once()
    assert scroller.host_connected is True
    assert scroller._status_card.get_value() == "connected (read-only)\nswipe down to exit"

    # Unchanged poll does not refresh cards
    now[0] += 0.25
    with patch.object(scroller, "_refresh_cards", wraps=scroller._refresh_cards) as mock_refresh:
      scroller._update_state()
    mock_refresh.assert_not_called()

    # Mid-session Chestnut abort refreshes cards with compact blocked message and hides clips/eject cards
    ui_state.chestnut_present = True
    scroller._update_state()
    assert scroller.active is False
    assert scroller.blocked_reason == "disconnect chestnut\nfrom primary USB"
    assert scroller._status_card.get_value() == "disconnect chestnut\nfrom primary USB"
    assert not scroller._clips_card.is_visible
    assert not scroller._eject_card.is_visible

    # Ignition dismisses scroller
    ui_state.ignition = True
    with patch.object(scroller, "dismiss") as mock_dismiss:
      scroller._update_state()
    mock_dismiss.assert_called_once()

    scroller.hide_event()
    assert device.timeout_calls[-1] is None

  def test_not_offroad_compact_copy(self):
    ui_state = FakeUIState(offroad=False)
    session = UsbExportSession(
      ui_state=ui_state,
      device=FakeDevice(),
      chestnut_on_primary_usb=lambda: False,
      usb_host_connected=lambda: False,
      scan_dashcam_segments=lambda _root: [],
      log_root_provider=lambda: "/tmp/logs",
      clock=lambda: 0.0,
    )
    scroller = self._build_scroller(session)
    scroller.show_event()
    assert scroller.active is False
    assert scroller.blocked_reason == "vehicle must be off"
    assert scroller._status_card.get_value() == "vehicle must be off"
    assert not scroller._clips_card.is_visible
    assert not scroller._eject_card.is_visible


if __name__ == "__main__":
  unittest.main()
