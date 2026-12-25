import types
import unittest
from typing import cast
from unittest.mock import MagicMock, patch

import requests

from openpilot.common.params import Params
from openpilot.selfdrive.ui.layouts.settings.common import (
  UPDATER_CHECK_SIGNAL,
  UPDATER_DOWNLOAD_SIGNAL,
  classify_update_exception,
)
from openpilot.selfdrive.ui.layouts.settings.software import SoftwareLayout, UPDATED_TIMEOUT
from openpilot.selfdrive.ui.mici.layouts.settings.software import CheckUpdateButton, UpdaterState
from openpilot.selfdrive.ui.ui_state import SoftwareParamsSnapshot
from openpilot.selfdrive.ui.widgets.ssh_key import SshKeyAction, SshKeyActionState, SshKeyFetcher
from openpilot.system.ui.lib.application import MousePos
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from openpilot.system.ui.widgets.option_dialog import MultiOptionDialog


class _FakeParams:
  def __init__(self, initial: dict | None = None):
    self._store: dict = dict(initial or {})

  def get(self, key: str, return_default: bool = False):
    return self._store.get(key)

  def get_bool(self, key: str, default: bool = False) -> bool:
    return bool(self._store.get(key, default))

  def put(self, key: str, value, block: bool = False):
    self._store[key] = value

  def put_bool(self, key: str, value: bool, block: bool = False):
    self._store[key] = bool(value)

  def remove(self, key: str):
    self._store.pop(key, None)


def _snapshot_from_params(params: "_FakeParams") -> SoftwareParamsSnapshot:
  return SoftwareParamsSnapshot(
    updater_current_description=params.get("UpdaterCurrentDescription") or "",
    updater_current_release_notes=params.get("UpdaterCurrentReleaseNotes") or "",
    updater_state=params.get("UpdaterState") or "",
    update_failed_count=int(params.get("UpdateFailedCount") or 0),
    updater_fetch_available=params.get_bool("UpdaterFetchAvailable"),
    update_available=params.get_bool("UpdateAvailable"),
    last_update_time=params.get("LastUpdateTime"),
    updater_target_branch=params.get("UpdaterTargetBranch") or "",
    updater_new_description=params.get("UpdaterNewDescription") or "",
    updater_new_release_notes=params.get("UpdaterNewReleaseNotes") or "",
    version=params.get("Version") or "",
    git_branch=params.get("GitBranch") or "",
    last_update_exception=params.get("LastUpdateException") or "",
  )


def _make_fake_ui_state(params: "_FakeParams") -> MagicMock:
  fake_ui_state = MagicMock()
  fake_ui_state.params = params
  # snapshot mirrors the params store so tests can keep mutating params between _update_state() calls
  type(fake_ui_state).software_params = property(lambda self: _snapshot_from_params(self.params))
  return fake_ui_state


def _fake_texture(*_args, **_kwargs):
  return types.SimpleNamespace(width=64, height=64)


class TestClassifyUpdateException(unittest.TestCase):
  def test_empty_or_unknown_returns_none(self):
    assert classify_update_exception(None) is None
    assert classify_update_exception("") is None
    assert classify_update_exception("some unrelated failure details") is None

  def test_network_and_dns_errors(self):
    for exc in (
      "command failed: ['git', 'fetch']\nfatal: unable to access 'https://github.com/commaai/openpilot.git/': Could not resolve host: github.com",
      "fatal: unable to access 'https://github.com/commaai/openpilot.git/': Failed to connect to github.com port 443: Network is unreachable",
      "Temporary failure in name resolution",
      "Connection refused",
    ):
      result = classify_update_exception(exc)
      assert result == "update failed: no internet", f"unexpected classification for {exc!r}: {result!r}"

  def test_ssl_and_tls_errors_take_precedence_over_unable_to_access(self):
    for exc in (
      "fatal: unable to access 'https://github.com/commaai/openpilot.git/': SSL certificate problem: certificate is not yet valid",
      "server certificate verification failed. CAfile: none CRLfile: none",
      "GnuTLS recv error (-110): The TLS connection was non-properly terminated.",
    ):
      result = classify_update_exception(exc)
      assert result == "update failed: SSL error", f"unexpected classification for {exc!r}: {result!r}"

  def test_timeout_takes_precedence_over_failed_to_connect(self):
    exc = "fatal: unable to access 'https://github.com/commaai/openpilot.git/': Failed to connect to github.com port 443: Operation timed out"
    assert classify_update_exception(exc) == "update failed: timed out"

  def test_server_errors_take_precedence_over_unable_to_access(self):
    for exc in (
      "fatal: unable to access 'https://github.com/commaai/openpilot.git/': The requested URL returned error: 503",
      "error: RPC failed; HTTP 502 curl 22 The requested URL returned error: 502",
      "fatal: the remote end hung up unexpectedly",
    ):
      result = classify_update_exception(exc)
      assert result == "update failed: server error", f"unexpected classification for {exc!r}: {result!r}"

  def test_disk_full(self):
    assert classify_update_exception("OSError: [Errno 28] No space left on device") == "update failed: no space left"


class TestSshKeyFetcher(unittest.TestCase):
  def _run_fetch(self, username: str, mock_get_side_effect=None, mock_response=None):
    params = _FakeParams()
    fetcher = SshKeyFetcher(cast(Params, params))
    results: list[str | None] = []
    fetcher._on_response = results.append

    with patch("openpilot.selfdrive.ui.widgets.ssh_key.requests.get") as mock_get:
      if mock_get_side_effect is not None:
        mock_get.side_effect = mock_get_side_effect
      else:
        mock_get.return_value = mock_response
      fetcher._fetch_thread(username)

    fetcher.update()
    assert len(results) == 1
    return results[0], params

  def test_success_stores_keys(self):
    resp = MagicMock(status_code=200, text="ssh-ed25519 AAAAC3Nza user@host\n")
    err, params = self._run_fetch("octocat", mock_response=resp)
    assert err is None
    assert params.get("GithubUsername") == "octocat"
    assert params.get("GithubSshKeys") == "ssh-ed25519 AAAAC3Nza user@host"

  def test_http_404_reports_no_keys(self):
    resp = MagicMock(status_code=404, text="Not Found")
    err, params = self._run_fetch("nobody", mock_response=resp)
    assert err == "No SSH keys found for user 'nobody'"
    assert params.get("GithubSshKeys") is None

  def test_http_404_exception_reports_no_keys(self):
    resp = MagicMock(status_code=404)
    http_err = requests.exceptions.HTTPError("404 Client Error", response=resp)
    err, _ = self._run_fetch("nobody", mock_get_side_effect=http_err)
    assert err == "No SSH keys found for user 'nobody'"

  def test_empty_body_reports_no_keys(self):
    resp = MagicMock(status_code=200, text="   \n")
    err, params = self._run_fetch("emptyuser", mock_response=resp)
    assert err == "No SSH keys found for user 'emptyuser'"
    assert params.get("GithubSshKeys") is None

  def test_timeout_error(self):
    err, _ = self._run_fetch("octocat", mock_get_side_effect=requests.exceptions.Timeout("timed out"))
    assert err == "Request timed out"

  def test_ssl_error_distinct_from_connection_error(self):
    err, _ = self._run_fetch("octocat", mock_get_side_effect=requests.exceptions.SSLError("certificate verify failed"))
    assert err is not None
    assert "SSL" in err
    assert "system time" in err
    assert "No SSH keys" not in err

  def test_connection_error_reports_connectivity(self):
    err, _ = self._run_fetch("octocat", mock_get_side_effect=requests.exceptions.ConnectionError("NameResolutionError"))
    assert err is not None
    assert "internet connection" in err
    assert "No SSH keys" not in err

  def test_http_5xx_reports_github_service_error(self):
    resp = MagicMock(status_code=503)
    resp.raise_for_status.side_effect = requests.exceptions.HTTPError("503 Server Error", response=resp)
    err, _ = self._run_fetch("octocat", mock_response=resp)
    assert err is not None
    assert "GitHub" in err
    assert "No SSH keys" not in err

  def test_unexpected_exception_reports_github_service_error(self):
    err, _ = self._run_fetch("octocat", mock_get_side_effect=RuntimeError("boom"))
    assert err is not None
    assert "GitHub" in err
    assert "No SSH keys" not in err


class TestSshKeyActionGuard(unittest.TestCase):
  def _make_action(self, params: _FakeParams):
    with (
      patch("openpilot.selfdrive.ui.widgets.ssh_key.Params", return_value=params),
      patch("openpilot.selfdrive.ui.widgets.ssh_key.Keyboard", return_value=MagicMock()),
      patch("openpilot.system.ui.lib.application.gui_app.font", return_value=MagicMock()),
      patch("openpilot.system.ui.lib.application.gui_app.texture", side_effect=_fake_texture),
    ):
      return SshKeyAction()

  def test_add_blocks_with_alert_when_system_time_invalid(self):
    action = self._make_action(_FakeParams())
    assert action._state == SshKeyActionState.ADD

    with (
      patch("openpilot.selfdrive.ui.widgets.ssh_key.system_time_valid", return_value=False),
      patch("openpilot.selfdrive.ui.widgets.ssh_key.gui_app.push_widget") as mock_push,
      patch("openpilot.system.ui.lib.application.gui_app.font", return_value=MagicMock()),
    ):
      action._handle_button_click()

    mock_push.assert_called_once()
    pushed = mock_push.call_args[0][0]
    assert isinstance(pushed, ConfirmDialog)
    assert "Wi-Fi" in pushed._label._text

  def test_add_opens_keyboard_when_system_time_valid(self):
    action = self._make_action(_FakeParams())
    with (
      patch("openpilot.selfdrive.ui.widgets.ssh_key.system_time_valid", return_value=True),
      patch("openpilot.selfdrive.ui.widgets.ssh_key.gui_app.push_widget") as mock_push,
    ):
      action._handle_button_click()

    mock_push.assert_called_once_with(action._keyboard)

  def test_remove_works_even_when_system_time_invalid(self):
    params = _FakeParams({"GithubUsername": "octocat", "GithubSshKeys": "ssh-ed25519 AAAA"})
    action = self._make_action(params)
    assert action._state == SshKeyActionState.REMOVE

    with (
      patch("openpilot.selfdrive.ui.widgets.ssh_key.system_time_valid", return_value=False),
      patch("openpilot.selfdrive.ui.widgets.ssh_key.gui_app.push_widget") as mock_push,
    ):
      action._handle_button_click()

    mock_push.assert_not_called()
    assert params.get("GithubSshKeys") is None
    assert action._state == SshKeyActionState.ADD


class TestSoftwareLayoutTici(unittest.TestCase):
  def _make_layout(self, params: _FakeParams, network_type: int = 1):
    fake_ui_state = _make_fake_ui_state(params)
    fake_ui_state.is_onroad.return_value = False
    fake_ui_state.is_offroad.return_value = True
    fake_ui_state.sm = {"deviceState": types.SimpleNamespace(networkType=network_type)}

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.software.ui_state", fake_ui_state),
      patch("openpilot.system.ui.lib.application.gui_app.font", return_value=MagicMock()),
      patch("openpilot.system.ui.widgets.list_view.measure_text_cached", return_value=types.SimpleNamespace(x=100, y=50)),
    ):
      layout = SoftwareLayout()
    return layout, fake_ui_state

  def test_download_guard_when_offline(self):
    layout, fake_ui_state = self._make_layout(_FakeParams(), network_type=0)
    with (
      patch("openpilot.selfdrive.ui.layouts.settings.software.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.layouts.settings.software.system_time_valid", return_value=True),
      patch("openpilot.selfdrive.ui.layouts.settings.software.gui_app.push_widget") as mock_push,
      patch("openpilot.selfdrive.ui.layouts.settings.software.signal_updater") as mock_signal,
      patch("openpilot.system.ui.lib.application.gui_app.font", return_value=MagicMock()),
    ):
      layout._on_download_update()

    mock_push.assert_called_once()
    pushed = mock_push.call_args[0][0]
    assert isinstance(pushed, ConfirmDialog)
    assert "Wi-Fi" in pushed._label._text
    mock_signal.assert_not_called()
    assert not layout._waiting_for_updater
    assert layout._download_btn.action_item.enabled

  def test_download_guard_when_time_invalid(self):
    layout, fake_ui_state = self._make_layout(_FakeParams(), network_type=1)
    with (
      patch("openpilot.selfdrive.ui.layouts.settings.software.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.layouts.settings.software.system_time_valid", return_value=False),
      patch("openpilot.selfdrive.ui.layouts.settings.software.gui_app.push_widget") as mock_push,
      patch("openpilot.selfdrive.ui.layouts.settings.software.signal_updater") as mock_signal,
      patch("openpilot.system.ui.lib.application.gui_app.font", return_value=MagicMock()),
    ):
      layout._on_download_update()

    mock_push.assert_called_once()
    assert isinstance(mock_push.call_args[0][0], ConfirmDialog)
    mock_signal.assert_not_called()
    assert not layout._waiting_for_updater

  def test_immediate_loading_text_and_timeout_feedback(self):
    params = _FakeParams({"UpdaterState": "idle", "UpdateFailedCount": 0})
    layout, fake_ui_state = self._make_layout(params, network_type=1)

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.software.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.layouts.settings.software.system_time_valid", return_value=True),
      patch("openpilot.selfdrive.ui.layouts.settings.software.signal_updater") as mock_signal,
      patch("openpilot.selfdrive.ui.layouts.settings.software.time.monotonic", return_value=100.0),
    ):
      layout._on_download_update()
      assert layout._waiting_for_updater
      assert layout._download_btn.action_item.value == "checking..."
      assert not layout._download_btn.action_item.enabled
      mock_signal.assert_called_once_with(UPDATER_CHECK_SIGNAL)

      # Still waiting before timeout -> keeps "checking..."
      layout._update_state()
      assert layout._download_btn.action_item.value == "checking..."
      assert not layout._download_btn.action_item.enabled

    # Past UPDATED_TIMEOUT while still idle -> re-enables button and shows timeout message
    with (
      patch("openpilot.selfdrive.ui.layouts.settings.software.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.layouts.settings.software.time.monotonic", return_value=100.0 + UPDATED_TIMEOUT + 1.0),
    ):
      layout._update_state()
      assert not layout._waiting_for_updater
      assert layout._updater_timed_out
      assert layout._download_btn.action_item.enabled
      assert layout._download_btn.action_item.value == "updater failed to respond"

  def test_immediate_downloading_text_when_button_is_download(self):
    params = _FakeParams({"UpdaterState": "idle", "UpdaterFetchAvailable": True})
    layout, fake_ui_state = self._make_layout(params, network_type=1)

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.software.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.layouts.settings.software.system_time_valid", return_value=True),
      patch("openpilot.selfdrive.ui.layouts.settings.software.signal_updater") as mock_signal,
      patch("openpilot.selfdrive.ui.layouts.settings.software.time.monotonic", return_value=50.0),
    ):
      layout._update_state()
      assert layout._download_btn.action_item.text == "DOWNLOAD"
      layout._on_download_update()
      assert layout._download_btn.action_item.value == "downloading..."
      mock_signal.assert_called_once_with(UPDATER_DOWNLOAD_SIGNAL)

  def test_update_state_surfaces_classified_last_update_exception(self):
    params = _FakeParams({
      "UpdaterState": "idle",
      "UpdateFailedCount": 2,
      "LastUpdateException": "fatal: unable to access 'https://github.com/commaai/openpilot.git/': Could not resolve host: github.com",
    })
    layout, fake_ui_state = self._make_layout(params)

    with patch("openpilot.selfdrive.ui.layouts.settings.software.ui_state", fake_ui_state):
      layout._update_state()
    assert layout._download_btn.action_item.value == "update failed: no internet"

    # Fallback when LastUpdateException is absent or unrecognized
    params.put("LastUpdateException", "")
    with patch("openpilot.selfdrive.ui.layouts.settings.software.ui_state", fake_ui_state):
      layout._update_state()
    assert layout._download_btn.action_item.value == "failed to check for update"

  def test_select_branch_empty_pushes_alert_dialog(self):
    params = _FakeParams({"UpdaterAvailableBranches": ""})
    layout, fake_ui_state = self._make_layout(params)

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.software.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.layouts.settings.software.gui_app.push_widget") as mock_push,
      patch("openpilot.system.ui.lib.application.gui_app.font", return_value=MagicMock()),
    ):
      layout._on_select_branch()

    mock_push.assert_called_once()
    pushed = mock_push.call_args[0][0]
    assert isinstance(pushed, ConfirmDialog)
    assert not isinstance(pushed, MultiOptionDialog)
    assert "internet" in pushed._label._text

  def test_select_branch_non_empty_pushes_multi_option_dialog(self):
    params = _FakeParams({"UpdaterAvailableBranches": "master,nightly", "GitBranch": "master", "UpdaterTargetBranch": "master"})
    layout, fake_ui_state = self._make_layout(params)

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.software.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.layouts.settings.software.gui_app.push_widget") as mock_push,
      patch("openpilot.system.ui.lib.application.gui_app.font", return_value=MagicMock()),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=types.SimpleNamespace(x=100, y=50)),
    ):
      layout._on_select_branch()

    mock_push.assert_called_once()
    assert isinstance(mock_push.call_args[0][0], MultiOptionDialog)


class TestCheckUpdateButtonMici(unittest.TestCase):
  def _make_button(self, params: _FakeParams):
    fake_ui_state = _make_fake_ui_state(params)
    fake_ui_state.started = False
    fake_ui_state.is_offroad.return_value = True

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.software.ui_state", fake_ui_state),
      patch("openpilot.system.ui.lib.application.gui_app.font", return_value=MagicMock()),
      patch("openpilot.system.ui.lib.application.gui_app.texture", side_effect=_fake_texture),
    ):
      btn = CheckUpdateButton()
    return btn, fake_ui_state

  def test_failed_update_classifies_last_update_exception(self):
    params = _FakeParams({
      "UpdaterState": "idle",
      "UpdateFailedCount": 1,
      "LastUpdateException": "fatal: unable to access 'https://github.com/commaai/openpilot.git/': Could not resolve host: github.com",
    })
    btn, fake_ui_state = self._make_button(params)
    btn._state = UpdaterState.IDLE

    with patch("openpilot.selfdrive.ui.mici.layouts.settings.software.ui_state", fake_ui_state):
      btn._update_state()
    assert btn.get_value() == "update failed: no internet"
    assert btn.enabled

    # Fallback when LastUpdateException is missing
    params.remove("LastUpdateException")
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.software.ui_state", fake_ui_state):
      btn._update_state()
    assert btn.get_value() == "failed to update"


class TestAutoLaneChangeSettingsToggles(unittest.TestCase):
  def test_param_default_is_off(self):
    params = Params()
    params.remove("AutoLaneChangeEnabled")
    self.assertFalse(params.get("AutoLaneChangeEnabled", return_default=True))
    self.assertFalse(params.get_bool("AutoLaneChangeEnabled"))

  def test_tici_toggles_layout_auto_lane_change_and_bsm_gating(self):
    from openpilot.selfdrive.ui.layouts.settings.toggles import TogglesLayout

    params = _FakeParams({"LongitudinalPersonality": 1, "SpeedLimitOffsetType": 0})
    fake_ui_state = _make_fake_ui_state(params)
    fake_ui_state.CP = types.SimpleNamespace(enableBsm=True, pcmCruise=True)
    fake_ui_state.has_longitudinal_control = True
    fake_ui_state.engaged = False
    fake_ui_state.started = False
    fake_ui_state.is_metric = False
    fake_ui_state.initial_cruise_speed = 40
    fake_ui_state.personality_param = 1

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.toggles.Params", return_value=params),
      patch("openpilot.selfdrive.ui.layouts.settings.toggles.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.layouts.settings.initial_cruise_speed.ui_state", fake_ui_state),
      patch("openpilot.system.ui.lib.application.gui_app.font", return_value=MagicMock()),
      patch("openpilot.system.ui.lib.application.gui_app.texture", side_effect=_fake_texture),
      patch("openpilot.system.ui.widgets.list_view.measure_text_cached", return_value=types.SimpleNamespace(x=100, y=50)),
    ):
      layout = TogglesLayout()
      layout._update_toggles()

      item = layout._toggles["AutoLaneChangeEnabled"]
      self.assertTrue(item.action_item.enabled)
      self.assertFalse(item.action_item.get_state())
      self.assertNotIn("does not report blindspot monitoring", item.description)

      # Toggle on and off cleanly
      layout._toggle_callback(True, "AutoLaneChangeEnabled")
      self.assertTrue(params.get_bool("AutoLaneChangeEnabled"))
      layout._update_toggles()
      self.assertTrue(item.action_item.get_state())

      layout._toggle_callback(False, "AutoLaneChangeEnabled")
      self.assertFalse(params.get_bool("AutoLaneChangeEnabled"))

      # Disable with explanatory note when BSM is unsupported
      fake_ui_state.CP = types.SimpleNamespace(enableBsm=False, pcmCruise=True)
      layout._update_toggles()
      self.assertFalse(item.action_item.enabled)
      assert "blindspot monitoring" in item.description.lower()

  def test_mici_driving_layout_auto_lane_change_and_bsm_gating(self):
    from openpilot.selfdrive.ui.mici.layouts.settings.driving import DrivingLayoutMici

    params = _FakeParams({"LongitudinalPersonality": 1})
    fake_ui_state = _make_fake_ui_state(params)
    fake_ui_state.CP = types.SimpleNamespace(enableBsm=True, pcmCruise=True)
    fake_ui_state.has_longitudinal_control = True
    fake_ui_state.engaged = False
    fake_ui_state.started = False
    fake_ui_state.is_metric = False
    fake_ui_state.initial_cruise_speed = 40

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.driving.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.initial_cruise_speed.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.mici.widgets.button.Params", return_value=params),
      patch("openpilot.system.ui.lib.application.gui_app.font", return_value=MagicMock()),
      patch("openpilot.system.ui.lib.application.gui_app.texture", side_effect=_fake_texture),
    ):
      layout = DrivingLayoutMici()
      layout._update_toggles()

      toggle = layout._auto_lane_change_toggle
      self.assertTrue(toggle.enabled)
      self.assertEqual(toggle.get_value(), "")
      self.assertFalse(toggle._checked)

      # Simulate toggle click
      toggle._handle_mouse_release(MousePos(0, 0))
      self.assertTrue(params.get_bool("AutoLaneChangeEnabled"))
      self.assertTrue(toggle._checked)

      # Disable with explanatory note when BSM is unsupported
      fake_ui_state.CP = types.SimpleNamespace(enableBsm=False, pcmCruise=True)
      layout._update_toggles()
      self.assertFalse(toggle.enabled)
      assert "blindspot monitoring" in toggle.get_value().lower()
