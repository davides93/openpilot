import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.cereal import log
from openpilot.common.params import ParamKeyFlag, Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.selfdrive.ui import ui_state as ui_state_mod
from openpilot.selfdrive.ui.layouts.home import HomeLayout
from openpilot.selfdrive.ui.layouts.settings.device import DeviceLayout
from openpilot.selfdrive.ui.layouts.settings.profiles import ProfilesLayout
from openpilot.selfdrive.ui.layouts.settings.settings import PanelType
from openpilot.selfdrive.ui.layouts.settings.toggles import TogglesLayout
from openpilot.selfdrive.ui.lib.driver_profiles import (
  ACTIVE_PROFILE_PARAM_KEY,
  DEFAULT_PROFILE_NAME,
  DriverProfileManager,
  MAX_PROFILES,
  MAX_PROFILE_NAME_LENGTH,
  PROFILES_PARAM_KEY,
  PROFILE_PARAM_KEYS,
  format_profile_summary,
)
from openpilot.selfdrive.ui.mici.layouts.home import MiciHomeLayout
from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import DeviceLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.driving import DrivingLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.profiles import MiciProfileSwitcherDialog, ProfilesLayoutMici
from openpilot.selfdrive.ui.ui_state import DisplayBrightnessMode
from openpilot.system.ui.lib.application import MousePos
from openpilot.system.ui.lib.multilang import multilang
from openpilot.system.ui.widgets import DialogResult
from openpilot.system.ui.widgets.option_dialog import MultiOptionDialog


class _FakeUIState:
  def __init__(self, params: Params, *, offroad: bool = True):
    self.params = params
    self.started = not offroad
    self.display_brightness_mode = DisplayBrightnessMode.AUTO
    self.prime_state = MagicMock()
    self.update_params_calls: list[bool] = []
    self.brightness_calls: list[DisplayBrightnessMode] = []
    self._offroad_callbacks: list = []

  def add_offroad_transition_callback(self, callback) -> None:
    self._offroad_callbacks.append(callback)

  def is_offroad(self) -> bool:
    return not self.started

  def is_onroad(self) -> bool:
    return self.started

  def update_params(self, force: bool = True) -> None:
    self.update_params_calls.append(force)

  def set_display_brightness_mode(self, mode: int | DisplayBrightnessMode) -> None:
    self.display_brightness_mode = DisplayBrightnessMode(int(mode))
    self.brightness_calls.append(self.display_brightness_mode)


class _FakeMultilang:
  def __init__(self):
    self.codes = dict(multilang.codes)
    self.languages = dict(multilang.languages)
    self.language = "en"
    self.change_calls: list[str] = []

  def change_language(self, language_code: str) -> None:
    self.language = language_code
    self.change_calls.append(language_code)


class TestDriverProfileManager(unittest.TestCase):
  def setUp(self):
    self._prefix = OpenpilotPrefix()
    self._prefix.__enter__()
    self._params = Params()
    self._ui_state = _FakeUIState(self._params, offroad=True)
    self._multilang = _FakeMultilang()
    self._manager = DriverProfileManager(
      self._params,
      ui_state_obj=self._ui_state,
      multilang_obj=self._multilang,
    )

  def tearDown(self):
    self._prefix.__exit__(None, None, None)

  def test_bootstrap_default_profile_from_existing_global_params(self):
    self._params.put("LongitudinalPersonality", int(log.LongitudinalPersonality.relaxed), block=True)
    self._params.put_bool("QuietMode", True, block=True)
    self._params.put("DisplayBrightnessMode", int(DisplayBrightnessMode.DIM), block=True)
    self._params.put_bool("IsMetric", True, block=True)
    self._params.put("LanguageSetting", "es", block=True)

    profiles, active = self._manager.ensure_initialized()
    assert active == DEFAULT_PROFILE_NAME
    assert len(profiles) == 1
    assert profiles[0].name == DEFAULT_PROFILE_NAME
    assert profiles[0].settings["LongitudinalPersonality"] == int(log.LongitudinalPersonality.relaxed)
    assert profiles[0].settings["QuietMode"] is True
    assert profiles[0].settings["DisplayBrightnessMode"] == int(DisplayBrightnessMode.DIM)
    assert profiles[0].settings["IsMetric"] is True
    assert profiles[0].settings["LanguageSetting"] == "es"
    assert self._params.get(ACTIVE_PROFILE_PARAM_KEY) == DEFAULT_PROFILE_NAME
    assert isinstance(self._params.get(PROFILES_PARAM_KEY), dict)

  def test_clear_all_non_persistent_preserves_driver_profiles(self):
    self._manager.create_profile("Alex", activate=True)
    self._params.put("CarParams", b"ephemeral", block=True)

    for flag in (
      ParamKeyFlag.CLEAR_ON_MANAGER_START,
      ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION,
      ParamKeyFlag.CLEAR_ON_OFFROAD_TRANSITION,
      ParamKeyFlag.CLEAR_ON_IGNITION_ON,
    ):
      self._params.clear_all(flag)

    assert self._params.get("CarParams") is None
    assert self._params.get(ACTIVE_PROFILE_PARAM_KEY) == "Alex"
    stored = self._params.get(PROFILES_PARAM_KEY)
    assert isinstance(stored, dict)
    assert [p["name"] for p in stored["profiles"]] == [DEFAULT_PROFILE_NAME, "Alex"]

  def test_switch_profiles_restores_allowlisted_values_and_applies_live(self):
    # Customize Default profile (Driver A)
    self._params.put("LongitudinalPersonality", int(log.LongitudinalPersonality.aggressive), block=True)
    self._params.put("InitialCruiseSpeedKph", 75, block=True)
    self._params.put_bool("DisengageOnAccelerator", True, block=True)
    self._params.put_bool("QuietMode", False, block=True)
    self._params.put("DisplayBrightnessMode", int(DisplayBrightnessMode.BRIGHT), block=True)
    self._params.put_bool("IsLdwEnabled", True, block=True)
    self._params.put_bool("AlwaysOnDM", True, block=True)
    self._params.put_bool("IsMetric", False, block=True)
    self._params.put("LanguageSetting", "en", block=True)
    self._params.put_bool("NavigationEnabled", True, block=True)

    # Create Driver B (auto-saves Driver A first, activates Driver B with defaults)
    self._manager.create_profile("Jordan", activate=True)
    self._params.put("LongitudinalPersonality", int(log.LongitudinalPersonality.relaxed), block=True)
    self._params.put("InitialCruiseSpeedKph", 55, block=True)
    self._params.put_bool("DisengageOnAccelerator", False, block=True)
    self._params.put_bool("QuietMode", True, block=True)
    self._params.put("DisplayBrightnessMode", int(DisplayBrightnessMode.DIM), block=True)
    self._params.put_bool("IsLdwEnabled", False, block=True)
    self._params.put_bool("AlwaysOnDM", False, block=True)
    self._params.put_bool("IsMetric", True, block=True)
    self._params.put("LanguageSetting", "es", block=True)
    self._params.put_bool("NavigationEnabled", False, block=True)

    self._ui_state.update_params_calls.clear()
    self._ui_state.brightness_calls.clear()
    self._multilang.change_calls.clear()

    # Switch back to Default -> saves Jordan and restores Default
    self._manager.switch_profile(DEFAULT_PROFILE_NAME)
    assert self._params.get("LongitudinalPersonality", return_default=True) == int(log.LongitudinalPersonality.aggressive)
    assert self._params.get("InitialCruiseSpeedKph", return_default=True) == 75
    assert self._params.get_bool("DisengageOnAccelerator") is True
    assert self._params.get_bool("QuietMode") is False
    assert self._params.get("DisplayBrightnessMode", return_default=True) == int(DisplayBrightnessMode.BRIGHT)
    assert self._params.get_bool("IsLdwEnabled") is True
    assert self._params.get_bool("AlwaysOnDM") is True
    assert self._params.get_bool("IsMetric") is False
    assert self._params.get("LanguageSetting", return_default=True) == "en"
    assert self._params.get_bool("NavigationEnabled") is True
    assert self._ui_state.update_params_calls == [True]
    assert self._ui_state.brightness_calls == [DisplayBrightnessMode.BRIGHT]
    assert self._multilang.change_calls == ["en"]

    # Switch back to Jordan -> restores Jordan's auto-saved settings
    self._manager.switch_profile("Jordan")
    assert self._params.get("LongitudinalPersonality", return_default=True) == int(log.LongitudinalPersonality.relaxed)
    assert self._params.get("InitialCruiseSpeedKph", return_default=True) == 55
    assert self._params.get_bool("DisengageOnAccelerator") is False
    assert self._params.get_bool("QuietMode") is True
    assert self._params.get("DisplayBrightnessMode", return_default=True) == int(DisplayBrightnessMode.DIM)
    assert self._params.get_bool("IsLdwEnabled") is False
    assert self._params.get_bool("AlwaysOnDM") is False
    assert self._params.get_bool("IsMetric") is True
    assert self._params.get("LanguageSetting", return_default=True) == "es"
    assert self._params.get_bool("NavigationEnabled") is False
    assert self._ui_state.brightness_calls[-1] == DisplayBrightnessMode.DIM
    assert self._multilang.change_calls[-1] == "es"

  def test_excluded_keys_are_never_captured_or_overwritten(self):
    self._params.put("CalibrationParams", b"calib-data", block=True)
    self._params.put("DongleId", "dongle-1234", block=True)
    self._params.put_bool("OpenpilotEnabledToggle", True, block=True)
    self._params.put_bool("RecordFront", True, block=True)
    self._params.put_bool("RecordAudio", True, block=True)
    self._params.put("HasAcceptedTerms", "2", block=True)
    self._params.put("CompletedTrainingVersion", "0.2.0", block=True)
    self._params.put("SecOCKey", "secret-key", block=True)
    self._params.put("GithubSshKeys", "ssh-ed25519 AAAA", block=True)
    self._params.put_bool("SshEnabled", True, block=True)
    self._params.put_bool("AdbEnabled", True, block=True)

    self._manager.ensure_initialized()
    stored = self._params.get(PROFILES_PARAM_KEY)
    assert isinstance(stored, dict)
    saved_keys = set(stored["profiles"][0]["settings"].keys())
    assert saved_keys == set(PROFILE_PARAM_KEYS)

    # Inject excluded keys into stored JSON and switch -> must be ignored
    stored["profiles"].append({
      "name": "Malicious",
      "settings": {
        "QuietMode": True,
        "CalibrationParams": "tampered",
        "DongleId": "hacked",
        "OpenpilotEnabledToggle": False,
        "RecordFront": False,
        "RecordAudio": False,
        "HasAcceptedTerms": "0",
        "CompletedTrainingVersion": "0",
        "SecOCKey": "zeroed",
        "GithubSshKeys": "evil",
        "SshEnabled": False,
        "AdbEnabled": False,
      },
    })
    self._params.put(PROFILES_PARAM_KEY, stored, block=True)

    self._manager.switch_profile("Malicious")
    assert self._params.get_bool("QuietMode") is True
    assert self._params.get("CalibrationParams") == b"calib-data"
    assert self._params.get("DongleId") == "dongle-1234"
    assert self._params.get_bool("OpenpilotEnabledToggle") is True
    assert self._params.get_bool("RecordFront") is True
    assert self._params.get_bool("RecordAudio") is True
    assert self._params.get("HasAcceptedTerms") == "2"
    assert self._params.get("CompletedTrainingVersion") == "0.2.0"
    assert self._params.get("SecOCKey") == "secret-key"
    assert self._params.get("GithubSshKeys") == "ssh-ed25519 AAAA"
    assert self._params.get_bool("SshEnabled") is True
    assert self._params.get_bool("AdbEnabled") is True

  def test_locked_always_on_dm_is_not_overwritten_on_switch_or_reset(self):
    self._params.put_bool("AlwaysOnDM", True, block=True)
    self._params.put_bool("AlwaysOnDMLock", True, block=True)

    self._manager.create_profile("Driver2", activate=True)
    assert self._params.get_bool("AlwaysOnDM") is True

    # Manually set Driver2 stored AlwaysOnDM to False and switch to it
    stored = self._params.get(PROFILES_PARAM_KEY)
    assert isinstance(stored, dict)
    stored["profiles"][1]["settings"]["AlwaysOnDM"] = False
    self._params.put(PROFILES_PARAM_KEY, stored, block=True)

    self._manager.switch_profile(DEFAULT_PROFILE_NAME)
    self._manager.switch_profile("Driver2")
    assert self._params.get_bool("AlwaysOnDM") is True

    # Resetting active profile also preserves locked AlwaysOnDM
    self._manager.reset_profile("Driver2")
    assert self._params.get_bool("AlwaysOnDM") is True

  def test_corrupted_json_falls_back_gracefully_to_global_params(self):
    self._params.put_bool("QuietMode", True, block=True)
    self._params.put_bool("IsMetric", True, block=True)

    # Write malformed raw JSON directly to param file
    param_path = Path(self._params.get_param_path(PROFILES_PARAM_KEY))
    param_path.write_text("{not valid json!!!", encoding="utf-8")

    profiles, active = self._manager.ensure_initialized()
    assert active == DEFAULT_PROFILE_NAME
    assert len(profiles) == 1
    assert profiles[0].settings["QuietMode"] is True
    assert profiles[0].settings["IsMetric"] is True

    # Also handle valid JSON with wrong structure
    self._params.put(PROFILES_PARAM_KEY, {"unexpected": "shape"}, block=True)
    profiles, active = self._manager.ensure_initialized()
    assert active == DEFAULT_PROFILE_NAME
    assert len(profiles) == 1

  def test_unreadable_store_is_never_overwritten(self):
    self._manager.create_profile("Alex", activate=True)
    path = Path(self._params.get_param_path(PROFILES_PARAM_KEY))
    self._params.put_bool("QuietMode", True, block=True)

    for broken in (b"{not valid json!!!", b'{"unexpected": "shape"}', b""):
      path.write_bytes(broken)

      profiles, active = self._manager.ensure_initialized()
      assert [p.name for p in profiles] == [DEFAULT_PROFILE_NAME]
      assert active == DEFAULT_PROFILE_NAME
      self._manager.sync_active_profile()

      for mutate in (
        lambda: self._manager.create_profile("Sam"),
        lambda: self._manager.switch_profile(DEFAULT_PROFILE_NAME),
        lambda: self._manager.rename_profile(DEFAULT_PROFILE_NAME, "Sam"),
        lambda: self._manager.reset_profile(DEFAULT_PROFILE_NAME),
        lambda: self._manager.delete_profile(DEFAULT_PROFILE_NAME),
      ):
        with self.assertRaises(RuntimeError):
          mutate()

      assert path.read_bytes() == broken
      assert self._params.get(ACTIVE_PROFILE_PARAM_KEY) == "Alex"
      assert self._params.get_bool("QuietMode") is True

  def test_transient_read_failure_keeps_the_stored_profiles(self):
    self._manager.create_profile("Alex", activate=True)
    path = Path(self._params.get_param_path(PROFILES_PARAM_KEY))
    stored = path.read_bytes()
    real_get = self._params.get

    def empty_read(key):
      return None  # what Params.get returns when the file cannot be read

    def raising_read(key):
      raise OSError("read failed")

    for failure in (empty_read, raising_read):
      def get(key, *args, failure=failure, **kwargs):
        return failure(key) if key == PROFILES_PARAM_KEY else real_get(key, *args, **kwargs)

      with patch.object(self._params, "get", side_effect=get):
        self._manager.ensure_initialized()
        self._manager.sync_active_profile()
      assert path.read_bytes() == stored

    assert [p.name for p in self._manager.list_profiles()] == [DEFAULT_PROFILE_NAME, "Alex"]
    assert self._manager.active_profile_name() == "Alex"

  def test_new_profile_copies_only_language_and_units(self):
    self._params.put_bool("IsMetric", True, block=True)
    self._params.put("LanguageSetting", "es", block=True)
    self._params.put_bool("QuietMode", True, block=True)
    self._params.put("InitialCruiseSpeedKph", 75, block=True)

    for name, activate in (("Sam", False), ("Alex", True)):
      settings = self._manager.create_profile(name, activate=activate).settings
      assert settings["IsMetric"] is True
      assert settings["LanguageSetting"] == "es"
      assert settings["QuietMode"] is False
      assert settings["InitialCruiseSpeedKph"] == 40

    assert self._params.get_bool("IsMetric") is True
    assert self._params.get("LanguageSetting") == "es"
    assert self._params.get_bool("QuietMode") is False

  def test_profile_limit_name_validation_rename_reset_and_delete(self):
    # Trimmed name validation
    with self.assertRaises(ValueError):
      self._manager.create_profile("   ")
    with self.assertRaises(ValueError):
      self._manager.create_profile("x" * (MAX_PROFILE_NAME_LENGTH + 1))

    created = self._manager.create_profile("  Alex  ", activate=False)
    assert created.name == "Alex"

    # Case-insensitive duplicate rejected
    with self.assertRaises(ValueError):
      self._manager.create_profile("alex")

    # Fill up to MAX_PROFILES (10)
    for i in range(2, MAX_PROFILES):
      self._manager.create_profile(f"Driver {i}", activate=False)
    assert len(self._manager.list_profiles()) == MAX_PROFILES

    with self.assertRaises(ValueError):
      self._manager.create_profile("Driver 11")

    # Rename active profile
    self._manager.switch_profile("Alex")
    renamed = self._manager.rename_profile("Alex", "Alexandra")
    assert renamed.name == "Alexandra"
    assert self._manager.active_profile_name() == "Alexandra"

    # Delete all except last profile
    for profile in list(self._manager.list_profiles()):
      if len(self._manager.list_profiles()) > 1:
        self._manager.delete_profile(profile.name)

    assert len(self._manager.list_profiles()) == 1
    with self.assertRaises(ValueError):
      self._manager.delete_profile(self._manager.active_profile_name())

  def test_onroad_blocks_all_profile_mutations(self):
    self._manager.create_profile("Alex", activate=False)
    self._ui_state.started = True

    with self.assertRaises(RuntimeError):
      self._manager.create_profile("Sam")
    with self.assertRaises(RuntimeError):
      self._manager.switch_profile("Alex")
    with self.assertRaises(RuntimeError):
      self._manager.rename_profile("Alex", "Alex2")
    with self.assertRaises(RuntimeError):
      self._manager.reset_profile("Alex")
    with self.assertRaises(RuntimeError):
      self._manager.delete_profile("Alex")

  def test_format_profile_summary(self):
    summary = format_profile_summary(
      {
        "LongitudinalPersonality": int(log.LongitudinalPersonality.relaxed),
        "QuietMode": True,
        "DisplayBrightnessMode": int(DisplayBrightnessMode.DIM),
        "IsMetric": True,
        "LanguageSetting": "es",
      },
      multilang_obj=self._multilang,
    )
    assert "Relaxed" in summary
    assert "Quiet Mode On" in summary
    assert "Dim Brightness" in summary
    assert "km/h" in summary
    assert "Español" in summary


class TestDriverProfilesUIIntegration(unittest.TestCase):
  def setUp(self):
    self._prefix = OpenpilotPrefix()
    self._prefix.__enter__()
    self._params = Params()
    self._orig_ui_params = ui_state_mod.ui_state.params
    self._orig_started = ui_state_mod.ui_state.started
    self._orig_mode = ui_state_mod.ui_state.display_brightness_mode
    self._orig_lang = multilang.language
    ui_state_mod.ui_state.params = self._params
    ui_state_mod.ui_state.started = False

  def tearDown(self):
    ui_state_mod.ui_state.params = self._orig_ui_params
    ui_state_mod.ui_state.started = self._orig_started
    ui_state_mod.ui_state.display_brightness_mode = self._orig_mode
    if multilang.language != self._orig_lang:
      multilang.change_language(self._orig_lang)
    self._prefix.__exit__(None, None, None)

  def test_tici_settings_edits_autosave_across_profile_switches(self):
    mock_font = MagicMock()
    mock_texture = MagicMock()
    mock_texture.width = 64
    mock_texture.height = 64
    fake_ui = _FakeUIState(self._params, offroad=True)
    fake_ml = _FakeMultilang()
    manager = DriverProfileManager(self._params, ui_state_obj=fake_ui, multilang_obj=fake_ml)
    manager.ensure_initialized()

    with (
      patch("openpilot.system.ui.widgets.list_view.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.list_view.gui_app.texture", return_value=mock_texture),
      patch("openpilot.system.ui.widgets.list_view.measure_text_cached", return_value=rl.Vector2(100, 50)),
      patch("openpilot.system.ui.widgets.button.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.html_render.gui_app.font", return_value=mock_font),
      patch("openpilot.selfdrive.ui.layouts.settings.device.ui_state", fake_ui),
    ):
      toggles = TogglesLayout()
      device_layout = DeviceLayout()

      # Edit settings while Default profile is active
      toggles._toggle_callback(True, "QuietMode")
      toggles._set_longitudinal_personality(int(log.LongitudinalPersonality.aggressive))
      device_layout._set_display_brightness(int(DisplayBrightnessMode.BRIGHT))

      # Create and switch to second profile with different settings
      manager.create_profile("Jordan", activate=True)
      toggles.show_event()
      device_layout.show_event()
      assert toggles._toggles["QuietMode"].action_item.get_state() is False
      assert toggles._long_personality_setting.action_item.selected_button == int(log.LongitudinalPersonality.standard)
      assert device_layout._brightness_setting.action_item.selected_button == int(DisplayBrightnessMode.AUTO)

      # Switch back to Default -> edits persisted and UI refreshes
      manager.switch_profile(DEFAULT_PROFILE_NAME)
      toggles.show_event()
      device_layout.show_event()
      assert toggles._toggles["QuietMode"].action_item.get_state() is True
      assert toggles._long_personality_setting.action_item.selected_button == int(log.LongitudinalPersonality.aggressive)
      assert device_layout._brightness_setting.action_item.selected_button == int(DisplayBrightnessMode.BRIGHT)

  def test_mici_settings_edits_autosave_across_profile_switches(self):
    mock_font = MagicMock()
    mock_texture = MagicMock()
    mock_texture.width = 64
    mock_texture.height = 64
    mock_ui_state = MagicMock()
    mock_ui_state.params = self._params
    mock_ui_state.prime_state = MagicMock()
    mock_ui_state.is_offroad.return_value = True
    mock_ui_state.engaged = False
    mock_ui_state.ignition = False
    mock_ui_state.CP = None

    fake_ml = _FakeMultilang()
    manager = DriverProfileManager(self._params, ui_state_obj=mock_ui_state, multilang_obj=fake_ml)
    manager.ensure_initialized()

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.driving.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.gui_app.texture", return_value=mock_texture),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", return_value=mock_texture),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(80, 30)),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, *args: (text, {})),
      patch("openpilot.system.ui.widgets.scroller.gui_app.texture", return_value=mock_texture),
    ):
      driving = DrivingLayoutMici()
      device_mici = DeviceLayoutMici()

      # Tap brightness (auto -> dim) and metric toggle on Default profile
      device_mici._brightness_toggle._handle_mouse_release(MousePos(0, 0))
      device_mici._on_metric_toggle(True)
      self._params.put("LongitudinalPersonality", int(log.LongitudinalPersonality.relaxed), block=True)

      # Switch to new profile
      manager.create_profile("Sam", activate=True)
      driving._update_toggles()
      device_mici._update_toggles()
      assert device_mici._brightness_toggle.value == "auto"
      assert self._params.get_bool("IsMetric") is True  # a new profile keeps the current units
      assert driving._personality_toggle.value == "standard"

      # Switch back to Default -> edits restored
      manager.switch_profile(DEFAULT_PROFILE_NAME)
      driving._update_toggles()
      device_mici._update_toggles()
      assert device_mici._brightness_toggle.value == "dim"
      assert self._params.get_bool("IsMetric") is True
      assert driving._personality_toggle.value == "relaxed"

  def test_tici_home_profile_pill_single_vs_multiple_and_onroad(self):
    mock_font = MagicMock()
    mock_texture = MagicMock()
    mock_texture.width = 64
    mock_texture.height = 64
    pushed_widgets: list[object] = []
    opened_panels: list[PanelType] = []

    with (
      patch("openpilot.selfdrive.ui.layouts.home.gui_app.font", return_value=mock_font),
      patch("openpilot.selfdrive.ui.layouts.home.measure_text_cached", return_value=rl.Vector2(120, 36)),
      patch("openpilot.selfdrive.ui.layouts.home.gui_app.push_widget", side_effect=pushed_widgets.append),
      patch("openpilot.system.ui.widgets.button.gui_app.font", return_value=mock_font),
      patch("openpilot.selfdrive.ui.widgets.setup.gui_app.font", return_value=mock_font),
      patch("openpilot.selfdrive.ui.widgets.setup.gui_app.texture", return_value=mock_texture),
      patch("openpilot.selfdrive.ui.widgets.prime.gui_app.font", return_value=mock_font),
      patch("openpilot.selfdrive.ui.widgets.prime.gui_app.texture", return_value=mock_texture),
      patch("openpilot.selfdrive.ui.widgets.offroad_alerts.gui_app.font", return_value=mock_font),
      patch("openpilot.selfdrive.ui.widgets.notification.gui_app.font", return_value=mock_font),
    ):
      home = HomeLayout()
      home.set_open_settings_callback(opened_panels.append)

      # With only 1 profile, tapping pill opens Profiles settings
      home._on_profile_pill_clicked()
      assert opened_panels == [PanelType.PROFILES]
      assert not pushed_widgets

      # With 2 profiles, tapping pill opens MultiOptionDialog
      home._profile_manager.create_profile("Jordan", activate=False)
      home._on_profile_pill_clicked()
      assert len(pushed_widgets) == 1
      assert isinstance(pushed_widgets[0], MultiOptionDialog)
      dialog = pushed_widgets[0]
      assert dialog.options == [DEFAULT_PROFILE_NAME, "Jordan"]

      # Confirming selection switches profile
      dialog._on_option_clicked("Jordan")
      assert dialog._callback is not None
      dialog._callback(DialogResult.CONFIRM)
      assert home._profile_manager.active_profile_name() == "Jordan"
      assert home._active_profile_name == "Jordan"

      # While onroad, pill click does nothing
      ui_state_mod.ui_state.started = True
      pushed_widgets.clear()
      opened_panels.clear()
      home._on_profile_pill_clicked()
      assert not pushed_widgets
      assert not opened_panels

  def test_tici_home_switch_with_unreadable_store_does_not_crash(self):
    pushed_widgets: list[object] = []
    mock_texture = MagicMock(width=64, height=64)

    with (
      patch("openpilot.selfdrive.ui.layouts.home.gui_app.font", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.measure_text_cached", return_value=rl.Vector2(120, 36)),
      patch("openpilot.selfdrive.ui.layouts.home.gui_app.push_widget", side_effect=pushed_widgets.append),
      patch("openpilot.system.ui.widgets.button.gui_app.font", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.widgets.setup.gui_app.font", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.widgets.setup.gui_app.texture", return_value=mock_texture),
      patch("openpilot.selfdrive.ui.widgets.prime.gui_app.font", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.widgets.prime.gui_app.texture", return_value=mock_texture),
      patch("openpilot.selfdrive.ui.widgets.offroad_alerts.gui_app.font", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.widgets.notification.gui_app.font", return_value=MagicMock()),
    ):
      home = HomeLayout()
      home._profile_manager.create_profile("Jordan", activate=False)
      home._on_profile_pill_clicked()
      dialog = pushed_widgets[0]
      assert isinstance(dialog, MultiOptionDialog)
      dialog._on_option_clicked("Jordan")

      # The store becomes unreadable while the dialog is open
      path = Path(self._params.get_param_path(PROFILES_PARAM_KEY))
      path.write_bytes(b"{not valid json!!!")
      assert dialog._callback is not None
      dialog._callback(DialogResult.CONFIRM)

      assert path.read_bytes() == b"{not valid json!!!"
      assert home._active_profile_name == DEFAULT_PROFILE_NAME

  def test_mici_home_profile_pill_and_profiles_panel(self):
    mock_font = MagicMock()
    mock_texture = MagicMock()
    mock_texture.width = 64
    mock_texture.height = 64
    profile_clicks: list[bool] = []
    settings_clicks: list[bool] = []

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.home.gui_app.texture", return_value=mock_texture),
      patch("openpilot.selfdrive.ui.mici.layouts.home.gui_app.font", return_value=mock_font),
      patch("openpilot.selfdrive.ui.mici.layouts.home.measure_text_cached", return_value=rl.Vector2(80, 24)),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.profiles.gui_app.texture", return_value=mock_texture),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", return_value=mock_texture),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.icon_widget.gui_app.texture", return_value=mock_texture),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(80, 30)),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, *args: (text, {})),
      patch("openpilot.system.ui.widgets.scroller.gui_app.texture", return_value=mock_texture),
    ):
      mici_home = MiciHomeLayout()
      mici_home.set_rect(rl.Rectangle(0, 0, 536, 240))
      mici_home.set_callbacks(
        on_settings=lambda: settings_clicks.append(True),
        on_profile=lambda: profile_clicks.append(True),
      )
      mici_home._profile_pill.set_position(400, 8)

      # Offroad tap on profile pill invokes on_profile callback, not settings
      mici_home._handle_mouse_release(MousePos(420, 20))
      assert profile_clicks == [True]
      assert not settings_clicks

      # Onroad tap on same coords does NOT trigger profile callback
      ui_state_mod.ui_state.started = True
      mici_home._profile_pill.set_visible(False)
      mici_home._handle_mouse_release(MousePos(420, 20))
      assert len(profile_clicks) == 1

      # Verify ProfilesLayoutMici and MiciProfileSwitcherDialog
      ui_state_mod.ui_state.started = False
      fake_ui = _FakeUIState(self._params, offroad=True)
      fake_ml = _FakeMultilang()
      manager = DriverProfileManager(self._params, ui_state_obj=fake_ui, multilang_obj=fake_ml)
      manager.create_profile("Alex", activate=False)

      panel = ProfilesLayoutMici(manager=manager)
      assert len(panel._scroller.items) == 3  # Default, Alex, new profile

      switched: list[bool] = []
      switcher = MiciProfileSwitcherDialog(manager=manager, on_switched=lambda: switched.append(True))
      assert len(switcher._scroller.items) == 2
      with patch.object(switcher, "dismiss"):
        switcher._select_profile("Alex")
      assert manager.active_profile_name() == "Alex"
      assert switched == [True]

  def test_tici_profiles_layout_instantiation_and_switch(self):
    mock_font = MagicMock()
    fake_ui = _FakeUIState(self._params, offroad=True)
    fake_ml = _FakeMultilang()
    manager = DriverProfileManager(self._params, ui_state_obj=fake_ui, multilang_obj=fake_ml)
    manager.create_profile("Alex", activate=False)

    with (
      patch("openpilot.system.ui.widgets.button.gui_app.font", return_value=mock_font),
      patch("openpilot.selfdrive.ui.layouts.settings.profiles.ui_state", fake_ui),
    ):
      layout = ProfilesLayout(manager=manager)
      assert len(layout._profiles) == 2
      assert layout._active_name == DEFAULT_PROFILE_NAME

      layout._on_switch_profile("Alex")
      assert layout._active_name == "Alex"
      assert manager.active_profile_name() == "Alex"


if __name__ == "__main__":
  unittest.main()
