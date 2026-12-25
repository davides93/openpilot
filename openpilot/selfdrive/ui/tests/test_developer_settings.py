import dataclasses
import types
import unittest
from typing import Any, cast
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.selfdrive.ui.layouts.settings import developer as tici_developer_module
from openpilot.selfdrive.ui.layouts.settings import developer_common
from openpilot.selfdrive.ui.layouts.settings.developer import DeveloperLayout
from openpilot.selfdrive.ui.layouts.settings.developer_common import (
  COMMON_REFRESH_PARAMS,
  DEBUG_MODE_PARAMS,
  DeveloperToggleState,
  apply_alpha_longitudinal,
  apply_ui_debug_mode,
  can_enable_adb,
  compute_developer_toggle_state,
  set_exclusive_debug_mode,
)
from openpilot.selfdrive.ui.mici.layouts.settings.developer import AlphaLongConfirmPage, DeveloperLayoutMici
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets import DialogResult


class FakeParams:
  def __init__(self, values: dict[str, Any] | None = None):
    self.values: dict[str, Any] = dict(values or {})
    self.get_bool_calls: list[str] = []
    self.put_bool_calls: list[tuple[str, bool, bool]] = []
    self.remove_calls: list[str] = []

  def reset_calls(self) -> None:
    self.get_bool_calls.clear()
    self.put_bool_calls.clear()
    self.remove_calls.clear()

  def get(self, key: str, block: bool = False, return_default: bool = False) -> Any:
    return self.values.get(key)

  def get_bool(self, key: str, block: bool = False) -> bool:
    self.get_bool_calls.append(key)
    return bool(self.values.get(key, False))

  def put_bool(self, key: str, val: bool, block: bool = False) -> None:
    self.put_bool_calls.append((key, bool(val), block))
    self.values[key] = bool(val)

  def remove(self, key: str) -> None:
    self.remove_calls.append(key)
    self.values.pop(key, None)


def _make_cp(alpha_long_available: bool) -> Any:
  return types.SimpleNamespace(alphaLongitudinalAvailable=alpha_long_available)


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


class TestDeveloperCommonHelpers(unittest.TestCase):
  def test_constants(self) -> None:
    self.assertEqual(
      DEBUG_MODE_PARAMS,
      ("JoystickDebugMode", "LongitudinalManeuverMode", "LateralManeuverMode"),
    )
    self.assertEqual(
      COMMON_REFRESH_PARAMS,
      (
        "AdbEnabled",
        "SshEnabled",
        "JoystickDebugMode",
        "LongitudinalManeuverMode",
        "LateralManeuverMode",
        "AlphaLongitudinalEnabled",
        "ShowDebugInfo",
      ),
    )

  def test_compute_developer_toggle_state_is_frozen(self) -> None:
    state = compute_developer_toggle_state(None, has_longitudinal_control=True, is_offroad=True, is_release=False)
    self.assertIsInstance(state, DeveloperToggleState)
    with self.assertRaises(dataclasses.FrozenInstanceError):
      cast(Any, state).alpha_long_visible = True

  def test_compute_developer_toggle_state_without_cp(self) -> None:
    for has_long in (False, True):
      for is_offroad in (False, True):
        for is_release in (False, True):
          state = compute_developer_toggle_state(None, has_long, is_offroad, is_release)
          self.assertEqual(
            state,
            DeveloperToggleState(
              alpha_long_visible=False,
              long_maneuver_enabled=False,
              lat_maneuver_enabled=False,
              remove_alpha_long_param=False,
            ),
          )

  def test_compute_developer_toggle_state_with_cp(self) -> None:
    # Non-release, alpha long available, offroad, has long control
    state = compute_developer_toggle_state(
      _make_cp(alpha_long_available=True),
      has_longitudinal_control=True,
      is_offroad=True,
      is_release=False,
    )
    self.assertEqual(
      state,
      DeveloperToggleState(
        alpha_long_visible=True,
        long_maneuver_enabled=True,
        lat_maneuver_enabled=True,
        remove_alpha_long_param=False,
      ),
    )

    # Non-release, alpha long unavailable, offroad, no long control
    state = compute_developer_toggle_state(
      _make_cp(alpha_long_available=False),
      has_longitudinal_control=False,
      is_offroad=True,
      is_release=False,
    )
    self.assertEqual(
      state,
      DeveloperToggleState(
        alpha_long_visible=False,
        long_maneuver_enabled=False,
        lat_maneuver_enabled=True,
        remove_alpha_long_param=True,
      ),
    )

    # Release branch with alpha long available still hides and removes param
    state = compute_developer_toggle_state(
      _make_cp(alpha_long_available=True),
      has_longitudinal_control=True,
      is_offroad=True,
      is_release=True,
    )
    self.assertEqual(
      state,
      DeveloperToggleState(
        alpha_long_visible=False,
        long_maneuver_enabled=True,
        lat_maneuver_enabled=True,
        remove_alpha_long_param=True,
      ),
    )

    # Onroad disables both maneuver toggles even when has_longitudinal_control is True
    state = compute_developer_toggle_state(
      _make_cp(alpha_long_available=True),
      has_longitudinal_control=True,
      is_offroad=False,
      is_release=False,
    )
    self.assertEqual(
      state,
      DeveloperToggleState(
        alpha_long_visible=True,
        long_maneuver_enabled=False,
        lat_maneuver_enabled=False,
        remove_alpha_long_param=False,
      ),
    )

  def test_can_enable_adb(self) -> None:
    params = FakeParams({"UsbExportMode": False})
    self.assertTrue(can_enable_adb(cast(Any, params), is_offroad=True))
    self.assertEqual(params.get_bool_calls, ["UsbExportMode"])

    params.reset_calls()
    params.values["UsbExportMode"] = True
    self.assertFalse(can_enable_adb(cast(Any, params), is_offroad=True))
    self.assertEqual(params.get_bool_calls, ["UsbExportMode"])

    # When onroad, short-circuits to False without querying UsbExportMode
    params.reset_calls()
    params.values["UsbExportMode"] = False
    self.assertFalse(can_enable_adb(cast(Any, params), is_offroad=False))
    self.assertEqual(params.get_bool_calls, [])

  def test_apply_ui_debug_mode(self) -> None:
    params = FakeParams()
    with (
      patch.object(developer_common.gui_app, "set_show_touches") as mock_touches,
      patch.object(developer_common.gui_app, "set_show_fps") as mock_fps,
    ):
      apply_ui_debug_mode(True)
      mock_touches.assert_called_once_with(True)
      mock_fps.assert_called_once_with(True)
      self.assertEqual(params.put_bool_calls, [])

      mock_touches.reset_mock()
      mock_fps.reset_mock()
      apply_ui_debug_mode(False, cast(Any, params), write_param=True)
      self.assertEqual(params.put_bool_calls, [("ShowDebugInfo", False, True)])
      mock_touches.assert_called_once_with(False)
      mock_fps.assert_called_once_with(False)

    with self.assertRaises(ValueError):
      apply_ui_debug_mode(True, params=None, write_param=True)

  def test_set_exclusive_debug_mode_without_restart(self) -> None:
    for active_param in DEBUG_MODE_PARAMS:
      for state in (True, False):
        params = FakeParams(dict.fromkeys(DEBUG_MODE_PARAMS, True))
        with patch.object(developer_common, "restart_needed_callback") as mock_restart:
          cleared = set_exclusive_debug_mode(cast(Any, params), active_param, state, request_restart=False)

        expected_cleared = tuple(p for p in DEBUG_MODE_PARAMS if p != active_param)
        self.assertEqual(cleared, expected_cleared)
        self.assertEqual(
          params.put_bool_calls,
          [(active_param, state, True), *((p, False, True) for p in expected_cleared)],
        )
        mock_restart.assert_not_called()

  def test_set_exclusive_debug_mode_with_restart(self) -> None:
    params = FakeParams()
    with patch.object(developer_common, "restart_needed_callback") as mock_restart:
      cleared = set_exclusive_debug_mode(cast(Any, params), "LongitudinalManeuverMode", True, request_restart=True)

    self.assertEqual(cleared, ("JoystickDebugMode", "LateralManeuverMode"))
    self.assertEqual(
      params.put_bool_calls,
      [
        ("LongitudinalManeuverMode", True, True),
        ("JoystickDebugMode", False, True),
        ("LateralManeuverMode", False, True),
      ],
    )
    mock_restart.assert_called_once_with()

  def test_set_exclusive_debug_mode_rejects_unknown_param(self) -> None:
    params = FakeParams()
    with self.assertRaises(ValueError):
      set_exclusive_debug_mode(cast(Any, params), "UnknownDebugMode", True)

  def test_apply_alpha_longitudinal(self) -> None:
    params = FakeParams()
    apply_alpha_longitudinal(cast(Any, params), True, block_restart=True)
    self.assertEqual(
      params.put_bool_calls,
      [
        ("AlphaLongitudinalEnabled", True, True),
        ("OnroadCycleRequested", True, True),
      ],
    )

    params.reset_calls()
    apply_alpha_longitudinal(cast(Any, params), False, block_restart=False)
    self.assertEqual(
      params.put_bool_calls,
      [
        ("AlphaLongitudinalEnabled", False, True),
        ("OnroadCycleRequested", True, False),
      ],
    )


class TestDeveloperLayoutsIntegration(unittest.TestCase):
  def setUp(self) -> None:
    _patch_ui_resources(self)
    self._orig_params = ui_state.params
    self._orig_cp = ui_state.CP
    self._orig_has_long = ui_state.has_longitudinal_control
    self._orig_started = ui_state.started
    self._orig_is_release = ui_state.is_release
    self._orig_callbacks = list(ui_state._offroad_transition_callbacks)

    ui_state.CP = None
    ui_state.has_longitudinal_control = True
    ui_state.started = False
    ui_state.is_release = False

  def tearDown(self) -> None:
    ui_state.params = self._orig_params
    ui_state.CP = self._orig_cp
    ui_state.has_longitudinal_control = self._orig_has_long
    ui_state.started = self._orig_started
    ui_state.is_release = self._orig_is_release
    ui_state._offroad_transition_callbacks = self._orig_callbacks

  def test_tici_developer_layout_delegation_and_behavior(self) -> None:
    fake_params = FakeParams({"IsReleaseBranch": False, "ShowDebugInfo": False})
    ui_state.params = cast(Any, fake_params)

    with (
      patch.object(tici_developer_module, "Params", return_value=fake_params),
      patch.object(developer_common.gui_app, "set_show_touches") as mock_touches,
      patch.object(developer_common.gui_app, "set_show_fps") as mock_fps,
    ):
      layout = DeveloperLayout()
      mock_touches.assert_called_once_with(False)
      mock_fps.assert_called_once_with(False)

    # ADB enabled predicate delegates to can_enable_adb
    fake_params.values["UsbExportMode"] = False
    self.assertTrue(layout._adb_toggle.action_item.enabled)
    fake_params.values["UsbExportMode"] = True
    self.assertFalse(layout._adb_toggle.action_item.enabled)

    # Maneuver callbacks on Tici must NOT trigger restart_needed_callback
    fake_params.reset_calls()
    with patch.object(developer_common, "restart_needed_callback") as mock_restart:
      layout._on_long_maneuver_mode(True)
      layout._on_lat_maneuver_mode(True)
      layout._on_joystick_debug_mode(True)
      mock_restart.assert_not_called()

    # Alpha longitudinal confirmation uses block_restart=True
    fake_params.reset_calls()
    pushed: list[Any] = []
    with (
      patch.object(tici_developer_module.gui_app, "push_widget", side_effect=pushed.append),
      patch.object(ui_state, "update_params"),
    ):
      layout._on_alpha_long_enabled(True)
      self.assertEqual(len(pushed), 1)
      pushed[0]._callback(DialogResult.CONFIRM)
    assert ("AlphaLongitudinalEnabled", True, True) in fake_params.put_bool_calls
    assert ("OnroadCycleRequested", True, True) in fake_params.put_bool_calls

    # CP gating removes AlphaLongitudinalEnabled when unavailable
    fake_params.reset_calls()
    ui_state.CP = _make_cp(alpha_long_available=False)
    with patch.object(ui_state, "update_params"):
      layout._update_toggles()
    self.assertFalse(layout._alpha_long_toggle.is_visible)
    self.assertEqual(fake_params.remove_calls, ["AlphaLongitudinalEnabled"])
    self.assertTrue(layout._long_maneuver_toggle.action_item.enabled)
    self.assertTrue(layout._lat_maneuver_toggle.action_item.enabled)

  def test_mici_developer_layout_delegation_and_behavior(self) -> None:
    fake_params = FakeParams({"ShowDebugInfo": True, "NavigationEnabled": True})
    ui_state.params = cast(Any, fake_params)

    with (
      patch.object(developer_common.gui_app, "set_show_touches") as mock_touches,
      patch.object(developer_common.gui_app, "set_show_fps") as mock_fps,
    ):
      layout = DeveloperLayoutMici()
      mock_touches.assert_called_once_with(True)
      mock_fps.assert_called_once_with(True)

    # Joystick does not request restart; longitudinal and lateral maneuvers DO request restart on Mici
    fake_params.reset_calls()
    with patch.object(developer_common, "restart_needed_callback") as mock_restart:
      layout._on_joystick_debug_mode(True)
      mock_restart.assert_not_called()

      layout._on_long_maneuver_mode(True)
      self.assertEqual(mock_restart.call_count, 1)

      layout._on_lat_maneuver_mode(True)
      self.assertEqual(mock_restart.call_count, 2)

    # Alpha longitudinal on Mici uses block_restart=False
    fake_params.reset_calls()
    pushed: list[Any] = []
    with (
      patch.object(gui_app, "push_widget", side_effect=pushed.append),
      patch.object(ui_state, "update_params"),
    ):
      layout._on_alpha_long_enabled(True)
      self.assertEqual(len(pushed), 1)
      self.assertIsInstance(pushed[0], AlphaLongConfirmPage)
      layout._on_alpha_long_enabled(False)
    assert ("AlphaLongitudinalEnabled", False, True) in fake_params.put_bool_calls
    assert ("OnroadCycleRequested", True, False) in fake_params.put_bool_calls

    # CP gating and refresh include NavigationEnabled
    fake_params.reset_calls()
    fake_params.values["NavigationEnabled"] = True
    ui_state.CP = _make_cp(alpha_long_available=True)
    with patch.object(ui_state, "update_params"):
      layout._update_toggles()
    self.assertTrue(layout._alpha_long_toggle.is_visible)
    self.assertTrue(layout._navigation_toggle._checked)
    self.assertEqual(fake_params.remove_calls, [])


if __name__ == "__main__":
  unittest.main()
