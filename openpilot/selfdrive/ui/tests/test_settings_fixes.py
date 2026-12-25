import types
import unittest
from typing import Any, cast
from unittest.mock import MagicMock, patch

import raylib_nb as rl
import requests

from openpilot.selfdrive.ui.layouts.settings.device import DeviceLayout
from openpilot.selfdrive.ui.layouts.settings.software import SoftwareLayout
from openpilot.selfdrive.ui.layouts.settings.toggles import TogglesLayout
from openpilot.selfdrive.ui.mici.layouts.settings.developer import DeveloperLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import (
  DeviceInfoLayoutMici,
  _engaged_confirmation_click,
)
from openpilot.selfdrive.ui.mici.layouts.settings.firehose import (
  FirehoseFetchStatus,
  FirehoseLayout,
  FirehoseLayoutBase,
)
from openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout import (
  NetworkLayoutMici,
  SETTINGS_TIMEOUT,
)
from openpilot.selfdrive.ui.mici.layouts.settings.software import CheckUpdateButton, UpdaterState
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog, BigDialog
from openpilot.selfdrive.ui.ui_state import SoftwareParamsSnapshot
from openpilot.selfdrive.ui.widgets.settings_backup_dialog import UninstallConfirmDialog
from openpilot.system.athena.registration import UNREGISTERED_DONGLE_ID
from openpilot.system.ui.lib.application import MousePos, gui_app
from openpilot.system.ui.lib.wifi_manager import MeteredType
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog


class _FakeParams:
  def __init__(self, initial: dict[str, Any] | None = None):
    self._store: dict[str, Any] = dict(initial or {})

  def get(self, key: str, block: bool = False, return_default: bool = False):
    return self._store.get(key)

  def get_bool(self, key: str, block: bool = False) -> bool:
    return bool(self._store.get(key, False))

  def put(self, key: str, value: Any, block: bool = False):
    self._store[key] = value

  def put_bool(self, key: str, value: bool, block: bool = False):
    self._store[key] = bool(value)

  def remove(self, key: str):
    self._store.pop(key, None)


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


class TestNetworkLayoutMici(unittest.TestCase):
  def setUp(self):
    _patch_ui_resources(self)
    self.callbacks: dict[str, Any] = {}
    self.fake_wm = MagicMock()
    self.fake_wm.tethering_ssid = "weedle-1234"
    self.fake_wm.tethering_password = "password123"
    self.fake_wm.ipv4_address = "192.168.1.50"
    self.fake_wm.current_network_metered = MeteredType.UNKNOWN
    self.fake_wm.is_tethering_active.return_value = False

    def add_callbacks(**kwargs):
      self.callbacks.update({k: v for k, v in kwargs.items() if v is not None})

    self.fake_wm.add_callbacks.side_effect = add_callbacks

    self.fake_cm = MagicMock()
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout.WifiManager", return_value=self.fake_wm),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout.CellularManager", return_value=self.fake_cm),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout.WifiUIMici", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout.EsimUI", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout.WifiNetworkButton", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout.EsimNetworkButton", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.widgets.button.Params", return_value=_FakeParams()),
    ):
      self.layout = NetworkLayoutMici()

  def test_network_switch_updates_metered_on_first_sync(self):
    self.fake_wm.current_network_metered = MeteredType.YES
    self.callbacks["activated"]()
    assert self.layout._network_metered_btn.get_value() == "metered"
    assert self.layout._network_metered_btn.enabled

  def test_network_metered_enabled_reads_tethering_dynamically(self):
    self.fake_wm.is_tethering_active.return_value = False
    self.layout._sync_controls()
    assert self.layout._network_metered_btn.enabled

    # Without re-calling _sync_controls(), flipping tethering disables metered toggle live
    self.fake_wm.is_tethering_active.return_value = True
    assert not self.layout._network_metered_btn.enabled

  def test_dbus_error_reenables_controls_and_shows_big_dialog(self):
    assert self.layout._tethering_toggle_btn._toggle_callback is not None
    self.layout._tethering_toggle_btn._toggle_callback(True)
    assert not self.layout._tethering_toggle_btn.enabled
    assert self.layout._tethering_toggle_btn.get_value() == "loading..."

    with patch("openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout.gui_app.push_widget") as mock_push:
      self.callbacks["settings_error"]("tethering_active")
      self.callbacks["settings_updated"]()

    assert self.layout._tethering_toggle_btn.enabled
    assert self.layout._tethering_password_btn.enabled
    mock_push.assert_called_once()
    dlg = mock_push.call_args[0][0]
    assert isinstance(dlg, BigDialog)
    assert dlg._card.get_value() == "Failed to update tethering."

  def test_dbus_timeout_recovers_and_shows_big_dialog(self):
    assert self.layout._network_metered_btn._select_callback is not None
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout.time.monotonic", return_value=100.0):
      self.layout._network_metered_btn._select_callback("metered")
    assert not self.layout._network_metered_btn.enabled
    assert self.layout._network_metered_btn.get_value() == "loading..."

    # Before timeout, stays pending
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout.time.monotonic", return_value=105.0),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout.gui_app.push_widget") as mock_push,
    ):
      self.layout._update_state()
      mock_push.assert_not_called()
      assert not self.layout._network_metered_btn.enabled

    # After timeout, recovers and shows error dialog
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout.time.monotonic", return_value=100.0 + SETTINGS_TIMEOUT + 1.0),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout.gui_app.push_widget") as mock_push,
    ):
      self.layout._update_state()
      mock_push.assert_called_once()
      dlg = mock_push.call_args[0][0]
      assert isinstance(dlg, BigDialog)
      assert dlg._card.get_value() == "Timed out updating network settings."
      assert self.layout._network_metered_btn.enabled
      assert self.layout._network_metered_btn.get_value() == "default"


class TestDeveloperLayoutMiciGuards(unittest.TestCase):
  def setUp(self):
    _patch_ui_resources(self)

  def test_maneuver_toggles_update_live_with_engagement_and_offroad(self):
    fake_params = _FakeParams()
    fake_ui_state = MagicMock()
    fake_ui_state.params = fake_params
    fake_ui_state.is_release = False
    fake_ui_state.CP = types.SimpleNamespace(alphaLongitudinalAvailable=True)
    fake_ui_state.has_longitudinal_control = True
    fake_ui_state.engaged = False
    fake_ui_state.is_offroad.return_value = True

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.developer.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.mici.widgets.button.Params", return_value=fake_params),
    ):
      layout = DeveloperLayoutMici()
      layout._update_toggles()

      assert layout._long_maneuver_toggle.enabled
      assert layout._lat_maneuver_toggle.enabled

      # Engaging disables both live without calling _update_toggles() again
      fake_ui_state.engaged = True
      assert not layout._long_maneuver_toggle.enabled
      assert not layout._lat_maneuver_toggle.enabled

      # Disengaging re-enables both live
      fake_ui_state.engaged = False
      assert layout._long_maneuver_toggle.enabled
      assert layout._lat_maneuver_toggle.enabled

      # Losing longitudinal control disables only long maneuver toggle
      fake_ui_state.has_longitudinal_control = False
      assert not layout._long_maneuver_toggle.enabled
      assert layout._lat_maneuver_toggle.enabled

      # Going onroad disables both
      fake_ui_state.has_longitudinal_control = True
      fake_ui_state.is_offroad.return_value = False
      assert not layout._long_maneuver_toggle.enabled
      assert not layout._lat_maneuver_toggle.enabled

      # CP becoming None disables both
      fake_ui_state.is_offroad.return_value = True
      fake_ui_state.CP = None
      assert not layout._long_maneuver_toggle.enabled
      assert not layout._lat_maneuver_toggle.enabled


class TestMiciEngagedConfirmationDialog(unittest.TestCase):
  def setUp(self):
    _patch_ui_resources(self)

  def test_exit_on_confirm_false_dismisses_and_alerts_when_engaged_before_confirm(self):
    fake_ui_state = MagicMock()
    fake_ui_state.engaged = False
    action_cb = MagicMock()
    pushed: list[Any] = []

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.gui_app.push_widget", side_effect=pushed.append),
    ):
      _engaged_confirmation_click(action_cb, "reboot", gui_app.texture("icons_mici/settings/device/reboot.png", 64, 70), exit_on_confirm=False)
      assert len(pushed) == 1
      dlg = pushed[0]
      assert isinstance(dlg, BigConfirmationDialog)

      dismiss_callbacks: list[Any] = []
      with patch.object(dlg, "dismiss", side_effect=lambda cb=None: dismiss_callbacks.append(cb)) as mock_dismiss:
        fake_ui_state.engaged = True
        dlg._update_state()
        mock_dismiss.assert_called_once()
        assert len(dismiss_callbacks) == 1
        # Simulate dismiss animation finishing
        dismiss_callbacks[0]()

      action_cb.assert_not_called()
      assert len(pushed) == 2
      assert isinstance(pushed[1], BigDialog)
      assert pushed[1]._card.get_value() == "Disengage to reboot"

  def test_exit_on_confirm_false_runs_callback_without_dismiss_when_disengaged(self):
    fake_ui_state = MagicMock()
    fake_ui_state.engaged = False
    action_cb = MagicMock()
    pushed: list[Any] = []

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.gui_app.push_widget", side_effect=pushed.append),
    ):
      _engaged_confirmation_click(action_cb, "reboot", gui_app.texture("icons_mici/settings/device/reboot.png", 64, 70), exit_on_confirm=False)
      dlg = pushed[0]
      with patch.object(dlg, "dismiss") as mock_dismiss:
        dlg._on_confirm()
        mock_dismiss.assert_not_called()
      action_cb.assert_called_once()


class TestSoftwareUninstallAndTranslations(unittest.TestCase):
  def setUp(self):
    _patch_ui_resources(self)

  def test_tici_uninstall_disabled_onroad_and_blocked_when_engaged(self):
    fake_params = _FakeParams()
    fake_ui_state = MagicMock()
    fake_ui_state.params = fake_params
    fake_ui_state.software_params = SoftwareParamsSnapshot()
    fake_ui_state.is_offroad.return_value = False
    fake_ui_state.engaged = True

    with patch("openpilot.selfdrive.ui.layouts.settings.software.ui_state", fake_ui_state):
      layout = SoftwareLayout()
      assert not layout._uninstall_btn.action_item.enabled

      # Calling _on_uninstall while engaged pushes alert, not ConfirmDialog
      with patch("openpilot.selfdrive.ui.layouts.settings.software.gui_app.push_widget") as mock_push:
        layout._on_uninstall()
        mock_push.assert_called_once()
        pushed_dlg = mock_push.call_args[0][0]
        assert isinstance(pushed_dlg, ConfirmDialog)
        assert "Disengage" in pushed_dlg._label._text
        assert not fake_params.get_bool("DoUninstall")

      # Offroad & disengaged enables uninstall button
      fake_ui_state.is_offroad.return_value = True
      fake_ui_state.engaged = False
      assert layout._uninstall_btn.action_item.enabled

      # Going onroad while the uninstall dialog is open prevents DoUninstall on confirm
      with (
        patch("openpilot.selfdrive.ui.widgets.settings_backup_dialog.ui_state", fake_ui_state),
        patch("openpilot.selfdrive.ui.layouts.settings.software.gui_app.push_widget") as mock_push,
        patch("openpilot.selfdrive.ui.widgets.settings_backup_dialog.gui_app.pop_widget"),
      ):
        layout._on_uninstall()
        confirm_dlg = mock_push.call_args[0][0]
        assert isinstance(confirm_dlg, UninstallConfirmDialog)
        fake_ui_state.is_offroad.return_value = False
        fake_ui_state.engaged = True
        confirm_dlg._on_uninstall_without_backup()
        assert not fake_params.get_bool("DoUninstall")

        # Offroad confirm writes DoUninstall
        fake_ui_state.is_offroad.return_value = True
        fake_ui_state.engaged = False
        confirm_dlg._on_uninstall_without_backup()
        assert fake_params.get_bool("DoUninstall")

  def test_tici_software_state_translates_dynamically(self):
    fake_params = _FakeParams()
    fake_ui_state = MagicMock()
    fake_ui_state.params = fake_params
    fake_ui_state.software_params = SoftwareParamsSnapshot(updater_state="checking...")
    fake_ui_state.is_offroad.return_value = True
    fake_ui_state.is_onroad.return_value = False

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.software.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.layouts.settings.software.tr", side_effect=lambda s: f"[ES]{s}"),
      patch("openpilot.selfdrive.ui.layouts.settings.common.tr", side_effect=lambda s: f"[ES]{s}"),
    ):
      layout = SoftwareLayout()
      layout._update_state()
      assert layout._download_btn.action_item.value == "[ES]checking..."

  def test_mici_check_update_offline_alerts_immediately_and_translates_states(self):
    fake_params = _FakeParams()
    fake_ui_state = MagicMock()
    fake_ui_state.params = fake_params
    fake_ui_state.started = False
    fake_ui_state.is_offroad.return_value = True
    fake_ui_state.sm = {"deviceState": types.SimpleNamespace(networkType=0)}
    fake_ui_state.software_params = SoftwareParamsSnapshot(updater_state="idle")

    with patch("openpilot.selfdrive.ui.mici.layouts.settings.software.ui_state", fake_ui_state):
      btn = CheckUpdateButton()

      # Offline with valid RTC -> immediate BigDialog, no updater signal
      with (
        patch("openpilot.selfdrive.ui.mici.layouts.settings.software.system_time_valid", return_value=True),
        patch("openpilot.selfdrive.ui.mici.layouts.settings.software.gui_app.push_widget") as mock_push,
        patch.object(btn, "_signal_updater") as mock_signal,
      ):
        btn._handle_mouse_release(MousePos(0, 0))
        mock_push.assert_called_once()
        assert isinstance(mock_push.call_args[0][0], BigDialog)
        mock_signal.assert_not_called()

      # Translated updater_state still transitions from "checking..." to translated "up to date"
      btn._state = UpdaterState.UPDATER_RESPONDING
      fake_ui_state.software_params = SoftwareParamsSnapshot(updater_state="checking...")
      with (
        patch("openpilot.selfdrive.ui.mici.layouts.settings.software.tr", side_effect=lambda s: f"[FR]{s}"),
        patch("openpilot.selfdrive.ui.layouts.settings.common.tr", side_effect=lambda s: f"[FR]{s}"),
        patch.object(rl, "get_time", return_value=10.0),
      ):
        btn._update_state()
        assert btn.get_value() == "[FR]checking..."

        fake_ui_state.software_params = SoftwareParamsSnapshot(updater_state="idle")
        btn._update_state()  # transitions UPDATER_RESPONDING -> IDLE
        btn._update_state()  # processes IDLE with _hide_value_t
        assert btn.get_value() == "[FR]up to date"


class TestDynamicDeviceInfoAndTogglesTranslations(unittest.TestCase):
  def setUp(self):
    _patch_ui_resources(self)

  def test_tici_device_info_refreshes_dongle_id_and_serial_dynamically(self):
    fake_params = _FakeParams()
    fake_ui_state = MagicMock()
    fake_ui_state.prime_state = MagicMock()
    fake_ui_state.prime_state.is_paired.return_value = False
    fake_ui_state.is_offroad.return_value = True

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.device.Params", return_value=fake_params),
      patch("openpilot.selfdrive.ui.layouts.settings.device.ui_state", fake_ui_state),
    ):
      layout = DeviceLayout()
      dongle_item = cast(Any, layout._scroller._items[0])
      serial_item = cast(Any, layout._scroller._items[1])
      assert dongle_item.action_item.text == "N/A"
      assert serial_item.action_item.text == "N/A"

      fake_params.put("DongleId", "abcd1234ef567890")
      fake_params.put("HardwareSerial", "SER999")
      assert dongle_item.action_item.text == "abcd1234ef567890"
      assert serial_item.action_item.text == "SER999"

  def test_mici_device_info_refreshes_dongle_id_and_serial_dynamically(self):
    fake_params = _FakeParams()
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.Params", return_value=fake_params):
      info = DeviceInfoLayoutMici()
      assert info.subtext1.text == "N/A"
      assert info.subtext2.text == "N/A"

      fake_params.put("DongleId", "deadbeef00112233")
      fake_params.put("HardwareSerial", "SN123456")
      info.show_event()
      assert info.subtext1.text == "deadbeef00112233"
      assert info.subtext2.text == "SN123456"

  def test_toggles_restart_hint_translates_live_without_double_translation(self):
    fake_params = _FakeParams()
    fake_ui_state = MagicMock()
    fake_ui_state.CP = None
    fake_ui_state.engaged = False

    lang = {"prefix": "[DE]"}

    def fake_tr(s: str) -> str:
      return f"{lang['prefix']}{s}"

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.toggles.Params", return_value=fake_params),
      patch("openpilot.selfdrive.ui.layouts.settings.toggles.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.layouts.settings.toggles.tr", side_effect=fake_tr),
    ):
      layout = TogglesLayout()
      toggle = layout._toggles["OpenpilotEnabledToggle"]
      desc_de = toggle.description
      assert "[DE]Changing this setting will restart openpilot" in desc_de
      assert "[DE][DE]" not in desc_de

      # Switching language updates description live
      lang["prefix"] = "[JA]"
      desc_ja = toggle.description
      assert "[JA]Changing this setting will restart openpilot" in desc_ja
      assert "[DE]" not in desc_ja


class TestFirehoseFetchStatusMici(unittest.TestCase):
  def setUp(self):
    _patch_ui_resources(self)

  def _make_layout(self, params: _FakeParams, network_type: int = 1, network_metered: bool = False):
    fake_ui_state = MagicMock()
    fake_ui_state.started = False
    fake_ui_state.sm = {"deviceState": types.SimpleNamespace(networkType=network_type, networkMetered=network_metered)}
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.firehose.Params", return_value=params),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.firehose.ui_state", fake_ui_state),
      patch.object(FirehoseLayoutBase, "_update_loop"),
    ):
      layout = FirehoseLayout()
    return layout, fake_ui_state

  def test_firehose_tracks_all_statuses_and_keeps_segment_card_visible(self):
    params = _FakeParams()
    layout, fake_ui_state = self._make_layout(params, network_type=0)

    # Initial state without cache -> loading, card stays visible
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.firehose.ui_state", fake_ui_state):
      layout._update_state()
      assert layout._fetch_status == FirehoseFetchStatus.LOADING
      assert layout._segments_card.is_visible
      assert layout._segments_card.get_value() == "loading..."

      # Unregistered device
      params.put("DongleId", UNREGISTERED_DONGLE_ID)
      layout._fetch_firehose_stats()
      layout._update_state()
      assert layout._fetch_status == FirehoseFetchStatus.UNREGISTERED
      assert layout._segments_card.is_visible
      assert layout._segments_card.get_value() == "unregistered"

      # Offline registered device
      params.put("DongleId", "1234567890abcdef")
      layout._fetch_firehose_stats()
      layout._update_state()
      assert layout._fetch_status == FirehoseFetchStatus.OFFLINE
      assert layout._segments_card.is_visible
      assert layout._segments_card.get_value() == "offline"

      # Online API error
      fake_ui_state.sm["deviceState"].networkType = 1
      with (
        patch("openpilot.selfdrive.ui.mici.layouts.settings.firehose.get_token", return_value="tok"),
        patch("openpilot.selfdrive.ui.mici.layouts.settings.firehose.api_get", side_effect=requests.Timeout("timeout")),
      ):
        layout._fetch_firehose_stats()
      layout._update_state()
      assert layout._fetch_status == FirehoseFetchStatus.ERROR
      assert layout._segments_card.is_visible
      assert layout._segments_card.get_value() == "failed to load"

      # Online success with 0 segments still shows "0" and stays visible
      ok_resp = MagicMock(status_code=200)
      ok_resp.json.return_value = {"firehose": 0}
      with (
        patch("openpilot.selfdrive.ui.mici.layouts.settings.firehose.get_token", return_value="tok"),
        patch("openpilot.selfdrive.ui.mici.layouts.settings.firehose.api_get", return_value=ok_resp),
      ):
        layout._fetch_firehose_stats()
      layout._update_state()
      assert layout._fetch_status == FirehoseFetchStatus.OK
      assert layout._segments_card.is_visible
      assert layout._segments_card.get_value() == "0"

      # Online success with >0 segments formats count
      ok_resp.json.return_value = {"firehose": 1234}
      with (
        patch("openpilot.selfdrive.ui.mici.layouts.settings.firehose.get_token", return_value="tok"),
        patch("openpilot.selfdrive.ui.mici.layouts.settings.firehose.api_get", return_value=ok_resp),
      ):
        layout._fetch_firehose_stats()
      layout._update_state()
      assert layout._segments_card.get_value() == "1,234"
      assert cast(Any, params.get(FirehoseLayoutBase.PARAM_KEY)) == {"firehose": 1234}
