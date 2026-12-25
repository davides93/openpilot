import dataclasses
import datetime
import unittest
from typing import Any, cast
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.selfdrive.ui.layouts.settings.common import (
  SoftwareParamsRefreshGuard,
  UPDATER_CHECK_SIGNAL,
  UPDATER_DOWNLOAD_SIGNAL,
  UPDATER_PROC,
  get_sorted_branches,
  signal_updater,
)
from openpilot.selfdrive.ui.layouts.settings.software import SoftwareLayout, UPDATED_TIMEOUT
from openpilot.selfdrive.ui.mici.layouts.settings.software import (
  BranchSelectPage,
  CheckUpdateButton,
  InstallUpdateButton,
  MiciReleaseNotesModal,
  ReleaseNotesButton,
  SoftwareInfoLayoutMici,
  SoftwareLayoutMici,
  TargetBranchButton,
  UPDATER_TIMEOUT,
  UpdaterState,
)
from openpilot.selfdrive.ui.mici.widgets.button import BigButton
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog, BigDialog
from openpilot.selfdrive.ui.ui_state import SoftwareParamsSnapshot, ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets import DialogResult
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog

SOFTWARE_PARAM_KEYS = {
  "UpdaterCurrentDescription",
  "UpdaterCurrentReleaseNotes",
  "UpdaterState",
  "UpdateFailedCount",
  "UpdaterFetchAvailable",
  "UpdateAvailable",
  "LastUpdateTime",
  "UpdaterTargetBranch",
  "UpdaterNewDescription",
  "UpdaterNewReleaseNotes",
  "Version",
  "GitBranch",
}


class FakeParams:
  def __init__(self, values: dict | None = None):
    self.values: dict = dict(values or {})
    self.get_calls: list[str] = []
    self.get_bool_calls: list[str] = []
    self.put_calls: list[tuple[str, object, bool]] = []

  def reset_counts(self):
    self.get_calls.clear()
    self.get_bool_calls.clear()
    self.put_calls.clear()

  def get(self, key, block=False, return_default=False):
    self.get_calls.append(key)
    return self.values.get(key)

  def get_bool(self, key, block=False):
    self.get_bool_calls.append(key)
    return bool(self.values.get(key, False))

  def put(self, key, dat, block=False):
    self.put_calls.append((key, dat, block))
    self.values[key] = dat

  def put_bool(self, key, val, block=False):
    self.put_calls.append((key, bool(val), block))
    self.values[key] = bool(val)


def _patch_ui_resources(test_case: unittest.TestCase) -> None:
  mock_font = MagicMock()
  mock_texture = MagicMock()
  mock_texture.width = 64
  mock_texture.height = 64
  for patcher in (
    patch.object(gui_app, "font", return_value=mock_font),
    patch.object(gui_app, "texture", return_value=mock_texture),
    patch.object(rl, "measure_text_ex", return_value=rl.Vector2(100, 50)),
  ):
    patcher.start()
    test_case.addCleanup(patcher.stop)


class TestSoftwareParamsSnapshot(unittest.TestCase):
  def setUp(self):
    self._orig_params = ui_state.params
    self._orig_snapshot = ui_state.software_params
    self._orig_initial_cruise_speed = ui_state.initial_cruise_speed
    self._orig_subscribers = ui_state._software_params_subscribers
    self._orig_refresh_req = ui_state._software_params_refresh_requested
    self._orig_cur_bytes = ui_state._current_release_notes_bytes
    self._orig_cur_text = ui_state._current_release_notes_text
    self._orig_new_bytes = ui_state._new_release_notes_bytes
    self._orig_new_text = ui_state._new_release_notes_text

    ui_state._software_params_subscribers = 0
    ui_state._software_params_refresh_requested = False
    ui_state._current_release_notes_bytes = None
    ui_state._current_release_notes_text = ""
    ui_state._new_release_notes_bytes = None
    ui_state._new_release_notes_text = ""
    ui_state._params_wakeup_event.clear()

  def tearDown(self):
    ui_state.params = self._orig_params
    ui_state.software_params = self._orig_snapshot
    ui_state.initial_cruise_speed = self._orig_initial_cruise_speed
    ui_state._software_params_subscribers = self._orig_subscribers
    ui_state._software_params_refresh_requested = self._orig_refresh_req
    ui_state._current_release_notes_bytes = self._orig_cur_bytes
    ui_state._current_release_notes_text = self._orig_cur_text
    ui_state._new_release_notes_bytes = self._orig_new_bytes
    ui_state._new_release_notes_text = self._orig_new_text
    ui_state._params_wakeup_event.clear()

  def test_snapshot_is_immutable(self):
    snap = SoftwareParamsSnapshot(updater_state="idle")
    with self.assertRaises(dataclasses.FrozenInstanceError):
      cast(Any, snap).updater_state = "checking..."

  def test_update_software_params_populates_snapshot_and_caches_release_notes(self):
    now = datetime.datetime(2026, 12, 17, 12, 0, tzinfo=datetime.UTC)
    fake_params = FakeParams({
      "UpdaterCurrentDescription": "0.9.9 / master / abc1234 / Dec 17",
      "UpdaterCurrentReleaseNotes": b"Current notes\xff",
      "UpdaterState": "checking...",
      "UpdateFailedCount": 2,
      "UpdaterFetchAvailable": True,
      "UpdateAvailable": True,
      "LastUpdateTime": now,
      "UpdaterTargetBranch": "nightly",
      "UpdaterNewDescription": "0.9.10 / nightly / def5678 / Dec 18",
      "UpdaterNewReleaseNotes": b"New notes",
      "Version": "0.9.9",
      "GitBranch": "master",
    })
    ui_state.params = cast(Any, fake_params)

    def _decode(raw):
      return raw.decode("utf-8", "replace") if isinstance(raw, bytes) else (raw or "")

    with patch("openpilot.selfdrive.ui.ui_state._decode_release_notes", side_effect=_decode) as mock_decode:
      ui_state.update_software_params()
      self.assertEqual(mock_decode.call_count, 2)

      snap = ui_state.software_params
      self.assertEqual(snap.updater_current_description, "0.9.9 / master / abc1234 / Dec 17")
      self.assertEqual(snap.updater_current_release_notes, "Current notes\ufffd")
      self.assertEqual(snap.updater_state, "checking...")
      self.assertEqual(snap.update_failed_count, 2)
      self.assertTrue(snap.updater_fetch_available)
      self.assertTrue(snap.update_available)
      self.assertEqual(snap.last_update_time, now)
      self.assertEqual(snap.updater_target_branch, "nightly")
      self.assertEqual(snap.updater_new_description, "0.9.10 / nightly / def5678 / Dec 18")
      self.assertEqual(snap.updater_new_release_notes, "New notes")
      self.assertEqual(snap.version, "0.9.9")
      self.assertEqual(snap.git_branch, "master")

      # Unchanged bytes must not re-decode UTF-8
      ui_state.update_software_params()
      self.assertEqual(mock_decode.call_count, 2)

      # Changing only one release note re-decodes only that one
      fake_params.values["UpdaterNewReleaseNotes"] = b"Updated new notes"
      ui_state.update_software_params()
      self.assertEqual(mock_decode.call_count, 3)
      self.assertEqual(ui_state.software_params.updater_new_release_notes, "Updated new notes")

  def test_update_params_skips_software_reads_when_hidden(self):
    fake_params = FakeParams({"UpdaterState": "checking..."})
    ui_state.params = cast(Any, fake_params)

    # Hidden: 0 software param reads
    with patch("openpilot.selfdrive.ui.ui_state.cable_connected", return_value=False):
      ui_state.update_params()
    touched = (set(fake_params.get_calls) | set(fake_params.get_bool_calls)) & SOFTWARE_PARAM_KEYS
    self.assertEqual(touched, set())

    # Visible: software params are read and wakeup event was signaled
    fake_params.reset_counts()
    ui_state.enable_software_params_refresh()
    self.assertTrue(ui_state.software_params_refresh_enabled)
    self.assertTrue(ui_state._params_wakeup_event.is_set())

    with patch("openpilot.selfdrive.ui.ui_state.cable_connected", return_value=False):
      ui_state.update_params()
    touched = (set(fake_params.get_calls) | set(fake_params.get_bool_calls)) & SOFTWARE_PARAM_KEYS
    self.assertEqual(touched, SOFTWARE_PARAM_KEYS)
    self.assertEqual(ui_state.software_params.updater_state, "checking...")

    # Disable again: 0 software param reads
    fake_params.reset_counts()
    ui_state.disable_software_params_refresh()
    self.assertFalse(ui_state.software_params_refresh_enabled)
    with patch("openpilot.selfdrive.ui.ui_state.cable_connected", return_value=False):
      ui_state.update_params()
    touched = (set(fake_params.get_calls) | set(fake_params.get_bool_calls)) & SOFTWARE_PARAM_KEYS
    self.assertEqual(touched, set())

  def test_request_refresh_updates_target_branch_and_wakes_worker(self):
    fake_params = FakeParams({"UpdaterTargetBranch": "devel"})
    ui_state.params = cast(Any, fake_params)
    ui_state.software_params = SoftwareParamsSnapshot(updater_target_branch="master")

    ui_state.request_software_params_refresh(updater_target_branch="devel")
    self.assertEqual(ui_state.software_params.updater_target_branch, "devel")
    self.assertTrue(ui_state._params_wakeup_event.is_set())
    self.assertTrue(ui_state._should_refresh_software_params())

    with patch("openpilot.selfdrive.ui.ui_state.cable_connected", return_value=False):
      ui_state.update_params()
    self.assertFalse(ui_state._should_refresh_software_params())
    self.assertEqual(ui_state.software_params.updater_target_branch, "devel")

  def test_disable_never_goes_negative(self):
    ui_state.disable_software_params_refresh()
    ui_state.disable_software_params_refresh()
    self.assertEqual(ui_state._software_params_subscribers, 0)
    self.assertFalse(ui_state.software_params_refresh_enabled)


class TestBigUISoftwareLayout(unittest.TestCase):
  def setUp(self):
    _patch_ui_resources(self)
    self._orig_params = ui_state.params
    self._orig_snapshot = ui_state.software_params
    self._orig_started = ui_state.started
    self._orig_subscribers = ui_state._software_params_subscribers
    self._orig_refresh_req = ui_state._software_params_refresh_requested

    ui_state._software_params_subscribers = 0
    ui_state._software_params_refresh_requested = False
    ui_state.started = False
    self.fake_params = FakeParams({
      "IsTestedBranch": False,
      "GitBranch": "master",
      "UpdaterAvailableBranches": "master,devel,nightly",
      "UpdaterTargetBranch": "master",
    })
    ui_state.params = cast(Any, self.fake_params)
    ui_state.software_params = SoftwareParamsSnapshot(
      updater_current_description="0.9.9 / master / abc1234 / Dec 17",
      updater_current_release_notes="Current notes",
      updater_state="idle",
      updater_target_branch="master",
    )
    self.layout = SoftwareLayout()
    self.fake_params.reset_counts()

  def tearDown(self):
    self.layout.hide_event()
    ui_state.params = self._orig_params
    ui_state.software_params = self._orig_snapshot
    ui_state.started = self._orig_started
    ui_state._software_params_subscribers = self._orig_subscribers
    ui_state._software_params_refresh_requested = self._orig_refresh_req

  def test_update_state_performs_zero_params_reads_across_states(self):
    now = datetime.datetime.now(datetime.UTC)
    snapshots = [
      SoftwareParamsSnapshot(
        updater_current_description="0.9.9 / master / abc1234 / Dec 17",
        updater_current_release_notes="Notes v1",
        updater_state="idle",
        last_update_time=now,
        updater_target_branch="master",
      ),
      SoftwareParamsSnapshot(
        updater_current_description="0.9.9 / master / abc1234 / Dec 17",
        updater_current_release_notes="Notes v1",
        updater_state="",
        last_update_time=None,
        updater_target_branch="master",
      ),
      SoftwareParamsSnapshot(updater_state="checking..."),
      SoftwareParamsSnapshot(updater_state="downloading..."),
      SoftwareParamsSnapshot(updater_state="finalizing update..."),
      SoftwareParamsSnapshot(updater_state="idle", update_failed_count=1),
      SoftwareParamsSnapshot(updater_state="idle", updater_fetch_available=True),
      SoftwareParamsSnapshot(
        updater_state="idle",
        update_available=True,
        updater_new_description="0.9.10 / master / def5678 / Dec 18",
        updater_new_release_notes="New notes v2",
        updater_target_branch="devel",
      ),
    ]

    for snap in snapshots:
      ui_state.software_params = snap
      self.layout._update_state()

    # Also verify onroad transition and UPDATED_TIMEOUT recovery
    ui_state.started = True
    self.layout._update_state()
    self.assertTrue(self.layout._onroad_label.is_visible)
    self.assertFalse(self.layout._download_btn.is_visible)
    self.assertFalse(self.layout._install_btn.is_visible)

    ui_state.started = False
    ui_state.software_params = SoftwareParamsSnapshot(updater_state="idle")
    self.layout._waiting_for_updater = True
    self.layout._waiting_start_ts = 0.0
    with patch("openpilot.selfdrive.ui.layouts.settings.software.time.monotonic", return_value=UPDATED_TIMEOUT + 1.0):
      self.layout._update_state()
    self.assertFalse(self.layout._waiting_for_updater)

    self.assertEqual(self.fake_params.get_calls, [])
    self.assertEqual(self.fake_params.get_bool_calls, [])

  def test_show_hide_event_refcounting_balanced(self):
    self.assertFalse(ui_state.software_params_refresh_enabled)
    self.layout.show_event()
    self.assertEqual(ui_state._software_params_subscribers, 1)
    # Repeated show_event must not double-increment
    self.layout.show_event()
    self.assertEqual(ui_state._software_params_subscribers, 1)
    self.layout.hide_event()
    self.assertEqual(ui_state._software_params_subscribers, 0)
    # Repeated hide_event must not underflow
    self.layout.hide_event()
    self.assertEqual(ui_state._software_params_subscribers, 0)

  def test_branch_selection_writes_param_and_requests_refresh(self):
    pushed = []
    with (
      patch("openpilot.selfdrive.ui.layouts.settings.software.gui_app.push_widget", side_effect=pushed.append),
      patch("openpilot.selfdrive.ui.layouts.settings.software.signal_updater") as mock_signal,
    ):
      self.layout._on_select_branch()
      self.assertEqual(len(pushed), 1)
      dialog = pushed[0]
      dialog.selection = "devel"
      ui_state._params_wakeup_event.clear()
      dialog._callback(DialogResult.CONFIRM)

    assert ("UpdaterTargetBranch", "devel", True) in self.fake_params.put_calls
    self.assertEqual(ui_state.software_params.updater_target_branch, "devel")
    self.assertTrue(ui_state._params_wakeup_event.is_set())
    mock_signal.assert_called_once_with(UPDATER_CHECK_SIGNAL)

  def test_install_update_requires_confirmation_dialog(self):
    ui_state.software_params = SoftwareParamsSnapshot(
      updater_state="idle",
      update_available=True,
      updater_new_description="0.9.10 / release3 / def5678 / Dec 18",
      updater_new_release_notes="<h1>0.9.10</h1>",
    )
    self.layout._update_state()
    self.assertTrue(self.layout._install_btn.is_visible)

    pushed: list[Any] = []
    with (
      patch("openpilot.selfdrive.ui.layouts.settings.software.gui_app.push_widget", side_effect=pushed.append),
      patch.object(type(ui_state), "engaged", new_callable=lambda: property(lambda _self: False)),
    ):
      self.layout._on_install_update()
      self.assertEqual(len(pushed), 1)
      dialog = pushed[0]
      self.assertIsInstance(dialog, ConfirmDialog)
      assert "0.9.10 / release3 / def5678 / Dec 18" in dialog._label._text
      assert "reboot" in dialog._label._text.lower()
      self.assertEqual(dialog._confirm_button._label._text, "Install")
      self.assertEqual(dialog._cancel_button._label._text, "Cancel")

      # Cancel must not set DoReboot
      dialog._callback(DialogResult.CANCEL)
      assert ("DoReboot", True, True) not in self.fake_params.put_calls

      # Confirm sets DoReboot and disables button
      dialog._callback(DialogResult.CONFIRM)
      assert ("DoReboot", True, True) in self.fake_params.put_calls
      self.assertFalse(self.layout._install_btn.action_item.enabled)

    # Blocked while onroad or engaged
    self.fake_params.reset_counts()
    pushed.clear()
    ui_state.started = True
    with patch("openpilot.selfdrive.ui.layouts.settings.software.gui_app.push_widget", side_effect=pushed.append):
      self.layout._on_install_update()
    self.assertEqual(pushed, [])
    self.assertEqual(self.fake_params.put_calls, [])

  def test_live_download_percentage_and_return_to_idle(self):
    ui_state.software_params = SoftwareParamsSnapshot(updater_state="downloading... 64%")
    self.layout._update_state()
    self.assertEqual(self.layout._download_btn.action_item.value, "downloading... 64%")
    self.assertFalse(self.layout._download_btn.action_item.enabled)

    ui_state.software_params = SoftwareParamsSnapshot(
      updater_state="idle",
      update_available=True,
      updater_new_description="0.9.10 / release3 / def5678 / Dec 18",
      last_update_time=datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=5),
    )
    self.layout._update_state()
    self.assertTrue(self.layout._download_btn.action_item.enabled)
    assert "up to date, last checked" in self.layout._download_btn.action_item.value
    self.assertTrue(self.layout._install_btn.is_visible)


class TestMiciUISoftwareLayout(unittest.TestCase):
  def setUp(self):
    _patch_ui_resources(self)
    self._orig_params = ui_state.params
    self._orig_snapshot = ui_state.software_params
    self._orig_started = ui_state.started
    self._orig_subscribers = ui_state._software_params_subscribers
    self._orig_refresh_req = ui_state._software_params_refresh_requested

    ui_state._software_params_subscribers = 0
    ui_state._software_params_refresh_requested = False
    ui_state.started = False
    self.fake_params = FakeParams({"IsTestedBranch": False})
    ui_state.params = cast(Any, self.fake_params)
    ui_state.software_params = SoftwareParamsSnapshot(
      updater_current_description="0.9.9 / master / abc1234 / Dec 17",
      updater_state="idle",
      updater_target_branch="master",
      version="0.9.9",
      git_branch="master",
    )
    self.layout = SoftwareLayoutMici()
    self.info_widget = self.layout._scroller._items[0]
    self.check_btn = self.layout._scroller._items[1]
    self.install_btn = self.layout._scroller._items[2]
    self.branch_btn = self.layout._scroller._items[3]
    self.new_notes_btn = self.layout._scroller._items[4]
    self.current_notes_btn = self.layout._scroller._items[5]
    self.fake_params.reset_counts()

  def tearDown(self):
    self.layout.hide_event()
    ui_state.params = self._orig_params
    ui_state.software_params = self._orig_snapshot
    ui_state.started = self._orig_started
    ui_state._software_params_subscribers = self._orig_subscribers
    ui_state._software_params_refresh_requested = self._orig_refresh_req

  def test_mici_widgets_perform_zero_params_reads_per_frame(self):
    assert isinstance(self.info_widget, SoftwareInfoLayoutMici)
    assert isinstance(self.check_btn, CheckUpdateButton)
    assert isinstance(self.install_btn, InstallUpdateButton)
    assert isinstance(self.branch_btn, TargetBranchButton)

    # 1. Valid description + update available
    ui_state.software_params = SoftwareParamsSnapshot(
      updater_current_description="0.9.9 / master / abc1234 / Dec 17",
      updater_state="idle",
      updater_fetch_available=True,
      update_available=True,
      updater_new_description="0.9.10 / nightly / def5678 / Dec 18",
      updater_target_branch="nightly",
    )
    self.info_widget._update_state()
    self.check_btn._update_state()
    self.assertTrue(self.install_btn.is_visible)
    self.install_btn._update_state()
    self.branch_btn._update_state()

    self.assertEqual(self.info_widget.subtext1._text, "0.9.9 (Dec 17)")
    self.assertEqual(self.info_widget.subtext2._text, "master (abc1234)")
    self.assertEqual(self.check_btn.get_value(), "download update")
    self.assertEqual(self.install_btn.get_value(), "0.9.10 (nightly)")
    self.assertEqual(self.branch_btn.get_value(), "nightly")

    # 2. Fallback to Version / GitBranch when UpdaterCurrentDescription is invalid/empty
    ui_state.software_params = SoftwareParamsSnapshot(
      updater_current_description="",
      updater_state="idle",
      update_failed_count=1,
      update_available=False,
      version="0.9.9-dev",
      git_branch="my-branch",
    )
    self.info_widget._update_state()
    self.check_btn._update_state()
    self.assertFalse(self.install_btn.is_visible)
    self.install_btn._update_state()
    self.branch_btn._update_state()

    self.assertEqual(self.info_widget.subtext1._text, "0.9.9-dev")
    self.assertEqual(self.info_widget.subtext2._text, "my-branch")
    self.assertEqual(self.check_btn.get_value(), "failed to update")

    # 3. WAITING_FOR_UPDATER -> UPDATER_TIMEOUT recovery
    self.check_btn._state = UpdaterState.WAITING_FOR_UPDATER
    self.check_btn._waiting_for_updater_t = 0.0
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.software.rl.get_time", return_value=UPDATER_TIMEOUT + 1.0):
      self.check_btn._update_state()
    self.assertEqual(self.check_btn._state, UpdaterState.IDLE)

    self.assertEqual(self.fake_params.get_calls, [])
    self.assertEqual(self.fake_params.get_bool_calls, [])

  def test_mici_and_big_ui_shared_refcounting_balanced(self):
    big_layout = SoftwareLayout()
    try:
      self.layout.show_event()
      self.assertEqual(ui_state._software_params_subscribers, 1)
      big_layout.show_event()
      self.assertEqual(ui_state._software_params_subscribers, 2)
      self.layout.hide_event()
      self.assertEqual(ui_state._software_params_subscribers, 1)
      self.assertTrue(ui_state.software_params_refresh_enabled)
      big_layout.hide_event()
      self.assertEqual(ui_state._software_params_subscribers, 0)
      self.assertFalse(ui_state.software_params_refresh_enabled)
    finally:
      big_layout.hide_event()

  def test_mici_branch_selection_requests_refresh(self):
    assert isinstance(self.branch_btn, TargetBranchButton)
    ui_state._params_wakeup_event.clear()
    with patch.object(self.branch_btn._check_update_btn, "check_for_update") as mock_check:
      self.branch_btn._on_select("devel")

    assert ("UpdaterTargetBranch", "devel", True) in self.fake_params.put_calls
    self.assertEqual(ui_state.software_params.updater_target_branch, "devel")
    self.assertTrue(ui_state._params_wakeup_event.is_set())
    mock_check.assert_called_once()

  def test_mici_check_button_shows_relative_last_checked_time(self):
    assert isinstance(self.check_btn, CheckUpdateButton)
    ui_state.software_params = SoftwareParamsSnapshot(
      updater_state="idle",
      last_update_time=datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=12),
    )
    with patch("openpilot.selfdrive.ui.layouts.settings.common.system_time_valid", return_value=True):
      self.check_btn._update_state()
    self.assertEqual(self.check_btn.text, "check for update")
    self.assertEqual(self.check_btn.get_value(), "last checked 12 minutes ago")

    # Never checked fallback
    ui_state.software_params = SoftwareParamsSnapshot(updater_state="idle", last_update_time=None)
    self.check_btn._update_state()
    self.assertEqual(self.check_btn.get_value(), "last checked never")

  def test_mici_live_download_percentage_and_clean_finish(self):
    assert isinstance(self.check_btn, CheckUpdateButton)
    ui_state.software_params = SoftwareParamsSnapshot(updater_state="downloading... 64%")
    self.check_btn._update_state()
    self.assertEqual(self.check_btn._state, UpdaterState.UPDATER_RESPONDING)
    self.assertEqual(self.check_btn.get_value(), "downloading... 64%")
    self.assertFalse(self.check_btn.enabled)

    ui_state.software_params = SoftwareParamsSnapshot(updater_state="downloading... 99%")
    self.check_btn._update_state()
    self.assertEqual(self.check_btn.get_value(), "downloading... 99%")

    ui_state.software_params = SoftwareParamsSnapshot(
      updater_state="idle",
      update_available=True,
      last_update_time=datetime.datetime.now(datetime.UTC),
    )
    with patch("openpilot.selfdrive.ui.layouts.settings.common.system_time_valid", return_value=True):
      self.check_btn._update_state()
      self.check_btn._update_state()
    self.assertEqual(self.check_btn._state, UpdaterState.IDLE)
    self.assertTrue(self.check_btn.enabled)
    self.assertEqual(self.check_btn.get_value(), "last checked now")

  def test_mici_install_update_requires_slide_confirmation_and_blocks_engaged(self):
    assert isinstance(self.install_btn, InstallUpdateButton)
    ui_state.software_params = SoftwareParamsSnapshot(
      updater_state="idle",
      update_available=True,
      updater_new_description="0.9.10 / nightly / def5678 / Dec 18",
    )
    self.install_btn._update_state()

    pushed: list[Any] = []
    # 1. Disengaged: opens BigConfirmationDialog and only sets DoReboot on confirm
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.software.gui_app.push_widget", side_effect=pushed.append),
      patch.object(type(ui_state), "engaged", new_callable=lambda: property(lambda _self: False)),
    ):
      self.install_btn._on_click()
      self.assertEqual(len(pushed), 1)
      dialog = pushed[0]
      self.assertIsInstance(dialog, BigConfirmationDialog)
      assert ("DoReboot", True, True) not in self.fake_params.put_calls

      dialog._confirm_callback()
      assert ("DoReboot", True, True) in self.fake_params.put_calls
      self.assertFalse(self.install_btn.enabled)

    # 2. Engaged: blocks confirmation with BigDialog and never sets DoReboot
    self.fake_params.reset_counts()
    pushed.clear()
    self.install_btn.set_enabled(True)
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.software.gui_app.push_widget", side_effect=pushed.append),
      patch.object(type(ui_state), "engaged", new_callable=lambda: property(lambda _self: True)),
    ):
      self.install_btn._on_click()
      self.assertEqual(len(pushed), 1)
      self.assertIsInstance(pushed[0], BigDialog)
      self.assertEqual(self.fake_params.put_calls, [])

  def test_mici_release_notes_buttons_and_modals(self):
    assert isinstance(self.new_notes_btn, ReleaseNotesButton)
    assert isinstance(self.current_notes_btn, ReleaseNotesButton)

    # Hidden when release notes are empty
    ui_state.software_params = SoftwareParamsSnapshot(
      updater_current_release_notes="",
      updater_new_release_notes="",
    )
    self.assertFalse(self.current_notes_btn.is_visible)
    self.assertFalse(self.new_notes_btn.is_visible)

    # Visible when populated and push MiciReleaseNotesModal on click
    ui_state.software_params = SoftwareParamsSnapshot(
      updater_current_description="0.9.9 / master / abc1234 / Dec 17",
      updater_current_release_notes="<h1>Version 0.9.9</h1><ul><li>Current fix</li></ul>",
      updater_new_description="0.9.10 / nightly / def5678 / Dec 18",
      updater_new_release_notes="<h1>Version 0.9.10</h1><ul><li>New feature</li></ul>",
    )
    self.current_notes_btn._update_state()
    self.new_notes_btn._update_state()
    self.assertTrue(self.current_notes_btn.is_visible)
    self.assertTrue(self.new_notes_btn.is_visible)
    self.assertEqual(self.current_notes_btn.get_value(), "0.9.9")
    self.assertEqual(self.new_notes_btn.get_value(), "0.9.10")

    pushed: list[Any] = []
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.software.gui_app.push_widget", side_effect=pushed.append):
      self.current_notes_btn._on_click()
      self.new_notes_btn._on_click()
    self.assertEqual(len(pushed), 2)
    self.assertIsInstance(pushed[0], MiciReleaseNotesModal)
    self.assertIsInstance(pushed[1], MiciReleaseNotesModal)

    # Zero per-frame Params reads
    self.assertEqual(self.fake_params.get_calls, [])
    self.assertEqual(self.fake_params.get_bool_calls, [])

  def test_mici_branch_select_page_uses_shared_branch_ordering(self):
    self.fake_params.values["GitBranch"] = "custom-branch"
    self.fake_params.values["UpdaterAvailableBranches"] = "zeta,devel,custom-branch,master,alpha,nightly-dev,nightly,devel-staging"
    self.fake_params.values["UpdaterTargetBranch"] = "master"

    page = BranchSelectPage(lambda _: None)
    labels = [btn.text for btn in page._scroller._items if isinstance(btn, BigButton)]
    self.assertEqual(
      labels,
      ["master", "nightly-dev", "nightly", "devel", "devel-staging", "custom-branch", "zeta", "alpha"],
    )

  def test_mici_check_update_button_signals_updater_via_shared_helper(self):
    assert isinstance(self.check_btn, CheckUpdateButton)
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.software.signal_updater") as mock_signal:
      self.check_btn.check_for_update()
    mock_signal.assert_called_once_with(UPDATER_CHECK_SIGNAL)
    self.assertEqual(self.check_btn._state, UpdaterState.WAITING_FOR_UPDATER)
    self.assertFalse(self.check_btn.enabled)

    with patch("openpilot.selfdrive.ui.mici.layouts.settings.software.signal_updater") as mock_signal:
      self.check_btn._signal_updater(UPDATER_DOWNLOAD_SIGNAL)
    mock_signal.assert_called_once_with(UPDATER_DOWNLOAD_SIGNAL)


class TestSharedUpdaterHelpers(unittest.TestCase):
  def setUp(self):
    self._orig_subscribers = ui_state._software_params_subscribers
    self._orig_refresh_req = ui_state._software_params_refresh_requested
    ui_state._software_params_subscribers = 0
    ui_state._software_params_refresh_requested = False
    ui_state._params_wakeup_event.clear()

  def tearDown(self):
    ui_state._software_params_subscribers = self._orig_subscribers
    ui_state._software_params_refresh_requested = self._orig_refresh_req
    ui_state._params_wakeup_event.clear()

  def test_get_sorted_branches_priority_order(self):
    self.assertEqual(get_sorted_branches(None), [])
    self.assertEqual(get_sorted_branches(""), [])
    self.assertEqual(get_sorted_branches(",,"), [])

    raw = "zeta,devel,custom-branch,master,alpha,nightly-dev,nightly,devel-staging"
    self.assertEqual(
      get_sorted_branches(raw, "custom-branch"),
      ["master", "nightly-dev", "nightly", "devel", "devel-staging", "custom-branch", "zeta", "alpha"],
    )
    self.assertEqual(
      get_sorted_branches("beta,master,devel", "master"),
      ["master", "devel", "beta"],
    )
    self.assertEqual(
      get_sorted_branches("beta,,alpha,", None),
      ["beta", "alpha"],
    )

  def test_signal_updater_runs_pkill_on_daemon_thread(self):
    for sig in (UPDATER_CHECK_SIGNAL, UPDATER_DOWNLOAD_SIGNAL):
      with patch("openpilot.selfdrive.ui.layouts.settings.common.subprocess.run") as mock_run:
        thread = signal_updater(sig)
        self.assertTrue(thread.daemon)
        thread.join(timeout=2.0)
        self.assertFalse(thread.is_alive())
        mock_run.assert_called_once_with(["pkill", f"-{sig}", "-f", UPDATER_PROC], check=False)

  def test_software_params_refresh_guard_lifecycle(self):
    guard = SoftwareParamsRefreshGuard()
    self.assertEqual(ui_state._software_params_subscribers, 0)

    # First show enables refresh
    guard.on_show()
    self.assertEqual(ui_state._software_params_subscribers, 1)
    self.assertTrue(ui_state._params_wakeup_event.is_set())

    # Repeated show requests immediate refresh without double-incrementing
    ui_state._params_wakeup_event.clear()
    guard.on_show()
    self.assertEqual(ui_state._software_params_subscribers, 1)
    self.assertTrue(ui_state._params_wakeup_event.is_set())

    # Hide disables once; repeated hide does not underflow
    guard.on_hide()
    self.assertEqual(ui_state._software_params_subscribers, 0)
    guard.on_hide()
    self.assertEqual(ui_state._software_params_subscribers, 0)

    # Showing again after hide re-enables
    guard.on_show()
    self.assertEqual(ui_state._software_params_subscribers, 1)
    guard.on_hide()
    self.assertEqual(ui_state._software_params_subscribers, 0)


if __name__ == "__main__":
  unittest.main()
