import datetime
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.common.settings_backup import SettingsBackupError, create_settings_backup, load_settings_backup
from openpilot.selfdrive.ui.layouts.settings.device import DeviceLayout
from openpilot.selfdrive.ui.layouts.settings.software import SoftwareLayout
from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import DeviceLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.device.settings_backup import SettingsBackupScroller
from openpilot.selfdrive.ui.mici.layouts.settings.software import SoftwareLayoutMici, UninstallOptionsScroller
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog, BigDialog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.widgets.settings_backup_dialog import SettingsBackupDialog, UninstallConfirmDialog
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets import DialogResult
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog


class FakeParams:
  def __init__(self, values: dict[str, Any] | None = None):
    self.values: dict[str, Any] = dict(values or {})
    self.put_calls: list[tuple[str, object, bool]] = []

  def get(self, key: str, block: bool = False, return_default: bool = False):
    return self.values.get(key)

  def get_bool(self, key: str, block: bool = False) -> bool:
    return bool(self.values.get(key, False))

  def put(self, key: str, dat: Any, block: bool = False) -> None:
    self.put_calls.append((key, dat, block))
    self.values[key] = dat

  def put_bool(self, key: str, val: bool, block: bool = False) -> None:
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
    patch.object(rl, "measure_text_ex", return_value=rl.Vector2(100, 40)),
  ):
    patcher.start()
    test_case.addCleanup(patcher.stop)


def _write_corrupt_backup(persist_root: Path) -> None:
  path = persist_root / "comma" / "settings_backup.json"
  path.parent.mkdir(parents=True)
  path.write_text("{corrupt", encoding="utf-8")


class TestSettingsBackupUI3X(unittest.TestCase):
  def setUp(self):
    _patch_ui_resources(self)
    self._tmpdir = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmpdir.cleanup)
    self._persist_root = Path(self._tmpdir.name) / "persist"
    self._orig_params = ui_state.params
    self._orig_started = ui_state.started
    ui_state.started = False
    self.fake_params = FakeParams({
      "IsMetric": True,
      "QuietMode": True,
      "GsmApn": "internet.example",
      "DongleId": "1122334455667788",
      "HardwareSerial": "SER12345",
      "DisplayBrightnessMode": 0,
      "IsTestedBranch": False,
    })
    ui_state.params = cast(Any, self.fake_params)

    persist_patch = patch("openpilot.common.settings_backup.Paths.persist_root", return_value=str(self._persist_root))
    persist_patch.start()
    self.addCleanup(persist_patch.stop)

  def tearDown(self):
    ui_state.params = self._orig_params
    ui_state.started = self._orig_started

  def test_device_layout_shows_settings_backup_and_updates_summary(self):
    with patch("openpilot.selfdrive.ui.layouts.settings.device.Params", return_value=self.fake_params):
      layout = DeviceLayout()

    assert layout._settings_backup_summary == "No backup"
    assert layout._settings_backup_btn.action_item.enabled is True

    # Going onroad disables settings backup action
    ui_state.started = True
    assert layout._settings_backup_btn.action_item.enabled is False
    ui_state.started = False

    pushed: list[Any] = []
    with patch("openpilot.selfdrive.ui.layouts.settings.device.gui_app.push_widget", side_effect=pushed.append):
      layout._show_settings_backup()

    assert len(pushed) == 1
    dialog = pushed[0]
    assert isinstance(dialog, SettingsBackupDialog)
    assert dialog._restore_btn.enabled is False
    assert dialog._backup_btn.enabled is True

    # Perform backup
    dialog._on_backup_click()
    assert dialog.metadata is not None
    assert dialog.metadata.param_count == 4
    assert dialog._restore_btn.enabled is True
    assert layout._settings_backup_summary != "No backup"

    # Mutate params and restore with confirmation
    self.fake_params.values["IsMetric"] = False
    self.fake_params.values["GsmApn"] = ""
    confirm_widgets: list[Any] = []
    with (
      patch("openpilot.selfdrive.ui.widgets.settings_backup_dialog.gui_app.push_widget", side_effect=confirm_widgets.append),
      patch.object(ui_state, "update_params"),
    ):
      dialog._on_restore_click()
      assert len(confirm_widgets) == 1
      confirm = confirm_widgets[0]
      assert isinstance(confirm, ConfirmDialog)
      assert confirm._callback is not None
      confirm._callback(DialogResult.CONFIRM)

    assert self.fake_params.values["IsMetric"] is True
    assert self.fake_params.values["GsmApn"] == "internet.example"

  def test_unreadable_backup_is_not_shown_as_missing(self):
    _write_corrupt_backup(self._persist_root)
    with patch("openpilot.selfdrive.ui.layouts.settings.device.Params", return_value=self.fake_params):
      layout = DeviceLayout()
    dialog = SettingsBackupDialog()

    assert layout._settings_backup_summary == "Backup unreadable"
    assert dialog._backup_summary_text() == "Backup unreadable"
    assert dialog._restore_btn.enabled is False

  def test_settings_backup_dialog_blocks_onroad_actions(self):
    create_settings_backup(
      self.fake_params,
      openpilot_version="0.9.9",
      device_type="tizi",
      now=datetime.datetime(2026, 12, 21, 10, 0, tzinfo=datetime.UTC),
    )
    dialog = SettingsBackupDialog()
    ui_state.started = True
    dialog._update_state()
    assert dialog._backup_btn.enabled is False
    assert dialog._restore_btn.enabled is False

    dialog._on_backup_click()
    assert dialog.status_message is not None
    assert "vehicle must be off" in dialog.status_message.lower()

  def test_software_uninstall_dialog_backup_and_uninstall_vs_without_backup(self):
    layout = SoftwareLayout()
    pushed: list[Any] = []
    with patch("openpilot.selfdrive.ui.layouts.settings.software.gui_app.push_widget", side_effect=pushed.append):
      layout._on_uninstall()

    assert len(pushed) == 1
    dialog = pushed[0]
    assert isinstance(dialog, UninstallConfirmDialog)

    # Back Up and Uninstall creates persistent backup and sets DoUninstall
    with patch("openpilot.selfdrive.ui.widgets.settings_backup_dialog.gui_app.pop_widget"):
      dialog._on_backup_and_uninstall()

    doc = load_settings_backup()
    assert doc.params["GsmApn"] == "internet.example"
    assert ("DoUninstall", True, True) in self.fake_params.put_calls

    # Uninstall Without Backup sets DoUninstall directly without writing a new backup
    self.fake_params.put_calls.clear()
    with (
      patch("openpilot.selfdrive.ui.widgets.settings_backup_dialog.gui_app.pop_widget"),
      patch("openpilot.selfdrive.ui.widgets.settings_backup_dialog.create_settings_backup") as mock_backup,
    ):
      dialog._on_uninstall_without_backup()
    mock_backup.assert_not_called()
    assert ("DoUninstall", True, True) in self.fake_params.put_calls

  def test_software_uninstall_aborts_if_backup_fails(self):
    dialog = UninstallConfirmDialog()
    pushed_alerts: list[Any] = []
    with (
      patch("openpilot.selfdrive.ui.widgets.settings_backup_dialog.create_settings_backup", side_effect=SettingsBackupError("disk full")),
      patch("openpilot.selfdrive.ui.widgets.settings_backup_dialog.gui_app.pop_widget"),
      patch("openpilot.selfdrive.ui.widgets.settings_backup_dialog.gui_app.push_widget", side_effect=pushed_alerts.append),
    ):
      dialog._on_backup_and_uninstall()

    assert ("DoUninstall", True, True) not in self.fake_params.put_calls
    assert len(pushed_alerts) == 1


class TestSettingsBackupUIMici(unittest.TestCase):
  def setUp(self):
    _patch_ui_resources(self)
    self._tmpdir = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmpdir.cleanup)
    self._persist_root = Path(self._tmpdir.name) / "persist"
    self._orig_params = ui_state.params
    self._orig_started = ui_state.started
    ui_state.started = False
    self.fake_params = FakeParams({
      "IsMetric": True,
      "QuietMode": False,
      "GsmApn": "mici.apn",
      "DisplayBrightnessMode": 0,
      "IsTestedBranch": False,
    })
    ui_state.params = cast(Any, self.fake_params)

    persist_patch = patch("openpilot.common.settings_backup.Paths.persist_root", return_value=str(self._persist_root))
    persist_patch.start()
    self.addCleanup(persist_patch.stop)

  def tearDown(self):
    ui_state.params = self._orig_params
    ui_state.started = self._orig_started

  def test_mici_device_layout_and_settings_backup_scroller(self):
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.Params", return_value=self.fake_params):
      layout = DeviceLayoutMici()

    assert layout._settings_backup_btn.get_value() == "No backup"
    assert layout._settings_backup_btn.enabled is True

    scroller = SettingsBackupScroller(on_change=layout._settings_backup_btn.refresh_summary)
    assert scroller._restore_btn.enabled is False

    pushed: list[Any] = []
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.device.settings_backup.gui_app.push_widget", side_effect=pushed.append):
      scroller._on_backup_click()
    assert len(pushed) == 1
    assert isinstance(pushed[0], BigDialog)
    assert scroller.metadata is not None
    assert scroller._restore_btn.enabled is True
    assert layout._settings_backup_btn.get_value() != "No backup"

    # Mutate param and restore via confirmation dialog
    self.fake_params.values["GsmApn"] = ""
    pushed.clear()
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.settings_backup.gui_app.push_widget", side_effect=pushed.append),
      patch.object(ui_state, "update_params"),
    ):
      scroller._on_restore_click()
      assert len(pushed) == 1
      confirm = pushed[0]
      assert isinstance(confirm, BigConfirmationDialog)
      confirm._confirm_callback()

    assert self.fake_params.values["GsmApn"] == "mici.apn"

  def test_mici_unreadable_backup_is_not_shown_as_missing(self):
    _write_corrupt_backup(self._persist_root)
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.Params", return_value=self.fake_params):
      layout = DeviceLayoutMici()
    scroller = SettingsBackupScroller()

    assert layout._settings_backup_btn.get_value() == "Backup unreadable"
    assert scroller._status_card.get_value() == "Backup unreadable"
    assert scroller._restore_btn.get_value() == "Backup unreadable"
    assert scroller._restore_btn.enabled is False

  def test_mici_software_uninstall_options(self):
    layout = SoftwareLayoutMici()
    pushed: list[Any] = []
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.software.gui_app.push_widget", side_effect=pushed.append):
      layout._on_uninstall_click()

    assert len(pushed) == 1
    options = pushed[0]
    assert isinstance(options, UninstallOptionsScroller)

    # Back Up and Uninstall
    pushed.clear()
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.software.gui_app.push_widget", side_effect=pushed.append):
      options._on_backup_and_uninstall()
      assert len(pushed) == 1
      confirm = pushed[0]
      assert isinstance(confirm, BigConfirmationDialog)
      confirm._confirm_callback()

    doc = load_settings_backup()
    assert doc.params["GsmApn"] == "mici.apn"
    assert ("DoUninstall", True, True) in self.fake_params.put_calls

    # Uninstall Without Backup
    self.fake_params.put_calls.clear()
    pushed.clear()
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.software.gui_app.push_widget", side_effect=pushed.append),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.software.create_settings_backup") as mock_backup,
    ):
      options._on_uninstall_without_backup()
      confirm = pushed[0]
      assert isinstance(confirm, BigConfirmationDialog)
      confirm._confirm_callback()
    mock_backup.assert_not_called()
    assert ("DoUninstall", True, True) in self.fake_params.put_calls


if __name__ == "__main__":
  unittest.main()
