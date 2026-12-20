import math
import unittest
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.selfdrive.ui import ui_state as ui_state_mod
from openpilot.selfdrive.ui.layouts.settings.device import DeviceLayout
from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import DeviceLayoutMici
from openpilot.system.ui.lib.application import MousePos
from openpilot.selfdrive.ui.ui_state import (
  BACKLIGHT_MIN,
  BRIGHTNESS_MIN,
  MAX_SOFTWARE_DIM,
  Device,
  DisplayBrightnessMode,
  parse_display_brightness_mode,
)


def _cie1931(light_sensor: float) -> float:
  if light_sensor <= 8:
    return light_sensor / 903.3
  return ((light_sensor + 16.0) / 116.0) ** 3.0


def _step_to_steady_state(device: Device, steps: int = 2000) -> list[float]:
  dims: list[float] = []
  with patch("openpilot.selfdrive.ui.ui_state.gui_app.set_dim", side_effect=dims.append):
    for _ in range(steps):
      device._update_brightness()
  return dims


class TestDisplayBrightnessLogic(unittest.TestCase):
  def setUp(self):
    self._orig_mode = ui_state_mod.ui_state.display_brightness_mode
    self._orig_started = ui_state_mod.ui_state.started
    self._orig_light_sensor = ui_state_mod.ui_state.light_sensor

  def tearDown(self):
    ui_state_mod.ui_state.display_brightness_mode = self._orig_mode
    ui_state_mod.ui_state.started = self._orig_started
    ui_state_mod.ui_state.light_sensor = self._orig_light_sensor

  def test_brightness_min_is_unrestricted_for_tici_and_mici(self):
    assert math.isclose(BRIGHTNESS_MIN, BACKLIGHT_MIN * 0.6)
    assert math.isclose(MAX_SOFTWARE_DIM, 0.65)

  def test_parse_display_brightness_mode(self):
    assert parse_display_brightness_mode(0) == DisplayBrightnessMode.AUTO
    assert parse_display_brightness_mode(1) == DisplayBrightnessMode.DIM
    assert parse_display_brightness_mode(2) == DisplayBrightnessMode.BRIGHT
    assert parse_display_brightness_mode(None) == DisplayBrightnessMode.AUTO
    assert parse_display_brightness_mode(-1) == DisplayBrightnessMode.AUTO
    assert parse_display_brightness_mode(99) == DisplayBrightnessMode.AUTO
    assert parse_display_brightness_mode("invalid") == DisplayBrightnessMode.AUTO
    assert parse_display_brightness_mode(True) == DisplayBrightnessMode.AUTO

  def test_onroad_curve_and_dim_clamping_for_tici_and_mici(self):
    ui_state_mod.ui_state.started = True

    for device_type, offroad_backlight in (("tici", 50), ("mici", 65)):
      with patch.object(ui_state_mod, "BACKLIGHT_OFFROAD", offroad_backlight):
        # Auto mode: dark cabin (light_sensor=0) drives set_dim up to 0.4, backlight stays at 30
        ui_state_mod.ui_state.display_brightness_mode = DisplayBrightnessMode.AUTO
        ui_state_mod.ui_state.light_sensor = 0.0
        dev = Device()
        dev._brightness_filter.x = BRIGHTNESS_MIN
        dims = _step_to_steady_state(dev, steps=5)
        assert math.isclose(dims[-1], 0.4, abs_tol=1e-4), f"{device_type}: expected dim 0.4, got {dims[-1]}"
        assert dev._brightness_target == BACKLIGHT_MIN

        # Auto mode: bright daylight (light_sensor=100) -> 100 backlight, 0 dim
        ui_state_mod.ui_state.light_sensor = 100.0
        dev._brightness_filter.x = 100.0
        dims = _step_to_steady_state(dev, steps=5)
        assert math.isclose(dims[-1], 0.0, abs_tol=1e-4)
        assert dev._brightness_target == 100

        # Auto mode: mid exposure (light_sensor=50) matches CIE 1931 interpolation onto [18, 100]
        ui_state_mod.ui_state.light_sensor = 50.0
        expected_mid = BRIGHTNESS_MIN + _cie1931(50.0) * (100.0 - BRIGHTNESS_MIN)
        dev._brightness_filter.x = expected_mid
        dims = _step_to_steady_state(dev, steps=5)
        assert math.isclose(dev._brightness_filter.x, expected_mid, abs_tol=1e-3)
        assert math.isclose(dims[-1], max(0.0, 1.0 - expected_mid / BACKLIGHT_MIN), abs_tol=1e-3)
        assert dev._brightness_target == round(max(expected_mid, BACKLIGHT_MIN))

        # Dim mode: dark cabin (light_sensor=0) caps set_dim at 0.65, backlight stays at 30
        ui_state_mod.ui_state.display_brightness_mode = DisplayBrightnessMode.DIM
        ui_state_mod.ui_state.light_sensor = 0.0
        dev = Device()
        dev._brightness_filter.x = BACKLIGHT_MIN * 0.35
        dims = _step_to_steady_state(dev, steps=5)
        assert math.isclose(dims[-1], 0.65, abs_tol=1e-4), f"{device_type}: expected dim 0.65, got {dims[-1]}"
        assert dev._brightness_target == BACKLIGHT_MIN

        # Dim mode: bright daylight (light_sensor=100) caps at 65 backlight, 0 dim
        ui_state_mod.ui_state.light_sensor = 100.0
        dev._brightness_filter.x = 65.0
        dims = _step_to_steady_state(dev, steps=5)
        assert math.isclose(dims[-1], 0.0, abs_tol=1e-4)
        assert dev._brightness_target == 65

        # Bright mode: dark cabin (light_sensor=0) maps to 50 backlight with 0 dim
        ui_state_mod.ui_state.display_brightness_mode = DisplayBrightnessMode.BRIGHT
        ui_state_mod.ui_state.light_sensor = 0.0
        dev = Device()
        dev._brightness_filter.x = 50.0
        dims = _step_to_steady_state(dev, steps=5)
        assert dims[-1] == 0.0
        assert dev._brightness_target == 50

        # Bright mode: switching immediately from Dim (< BACKLIGHT_MIN) forces 0 software dim
        dev._brightness_filter.x = BACKLIGHT_MIN * 0.35
        dims = _step_to_steady_state(dev, steps=1)
        assert dims[-1] == 0.0
        assert dev._brightness_target == BACKLIGHT_MIN

  def test_dim_capped_at_65_percent_even_below_floor(self):
    ui_state_mod.ui_state.started = False
    ui_state_mod.ui_state.display_brightness_mode = DisplayBrightnessMode.DIM
    dev = Device()
    dev.set_offroad_brightness(0)
    dev._brightness_filter.x = 0.0
    dims = _step_to_steady_state(dev, steps=5)
    assert math.isclose(dims[-1], 0.65, abs_tol=1e-6)
    assert dev._brightness_target == BACKLIGHT_MIN

  def test_offroad_presets_and_onboarding_override(self):
    ui_state_mod.ui_state.started = False
    ui_state_mod.ui_state.light_sensor = -1.0

    for offroad_backlight in (50, 65):
      with patch.object(ui_state_mod, "BACKLIGHT_OFFROAD", offroad_backlight):
        dev = Device()

        # Auto offroad uses BACKLIGHT_OFFROAD
        ui_state_mod.ui_state.display_brightness_mode = DisplayBrightnessMode.AUTO
        dev._brightness_filter.x = float(offroad_backlight)
        dims = _step_to_steady_state(dev, steps=5)
        assert dims[-1] == 0.0
        assert dev._brightness_target == offroad_backlight

        # Dim offroad uses 35
        ui_state_mod.ui_state.display_brightness_mode = DisplayBrightnessMode.DIM
        dev._brightness_filter.x = 35.0
        dims = _step_to_steady_state(dev, steps=5)
        assert dims[-1] == 0.0
        assert dev._brightness_target == 35

        # Bright offroad uses 80 with 0 dim
        ui_state_mod.ui_state.display_brightness_mode = DisplayBrightnessMode.BRIGHT
        dev._brightness_filter.x = 80.0
        dims = _step_to_steady_state(dev, steps=5)
        assert dims[-1] == 0.0
        assert dev._brightness_target == 80

        # Onboarding override takes precedence over active preset
        ui_state_mod.ui_state.display_brightness_mode = DisplayBrightnessMode.DIM
        dev.set_offroad_brightness(100)
        dev._brightness_filter.x = 100.0
        dims = _step_to_steady_state(dev, steps=5)
        assert dims[-1] == 0.0
        assert dev._brightness_target == 100

        # Clearing onboarding override reverts to active preset (Dim -> 35)
        dev.set_offroad_brightness(None)
        dev._brightness_filter.x = 35.0
        dims = _step_to_steady_state(dev, steps=5)
        assert dims[-1] == 0.0
        assert dev._brightness_target == 35


class TestDisplayBrightnessParamsAndUI(unittest.TestCase):
  def setUp(self):
    # isolate params from other tests/workers sharing the default params dir
    self._prefix = OpenpilotPrefix()
    self._prefix.__enter__()
    self._params = Params()
    self._orig_ui_params = ui_state_mod.ui_state.params
    ui_state_mod.ui_state.params = self._params
    self._orig_mode = ui_state_mod.ui_state.display_brightness_mode

  def tearDown(self):
    ui_state_mod.ui_state.display_brightness_mode = self._orig_mode
    ui_state_mod.ui_state.params = self._orig_ui_params
    self._prefix.__exit__(None, None, None)

  def test_param_persistence_and_update_params(self):
    assert self._params.get("DisplayBrightnessMode", return_default=True) == 0

    self._params.put("DisplayBrightnessMode", int(DisplayBrightnessMode.DIM), block=True)
    fresh_params = Params()
    assert fresh_params.get("DisplayBrightnessMode", return_default=True) == 1

    ui_state_mod.ui_state.update_params()
    assert ui_state_mod.ui_state.display_brightness_mode == DisplayBrightnessMode.DIM

    fresh_params.put("DisplayBrightnessMode", int(DisplayBrightnessMode.BRIGHT), block=True)
    ui_state_mod.ui_state.update_params()
    assert ui_state_mod.ui_state.display_brightness_mode == DisplayBrightnessMode.BRIGHT

  def test_tici_device_layout_brightness_selector(self):
    self._params.put("DisplayBrightnessMode", int(DisplayBrightnessMode.DIM), block=True)
    mock_font = MagicMock()
    mock_ui_state = MagicMock()
    mock_ui_state.prime_state = MagicMock()
    mock_ui_state.is_offroad.return_value = True

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.device.ui_state", mock_ui_state),
      patch("openpilot.system.ui.widgets.list_view.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.list_view.measure_text_cached", return_value=rl.Vector2(100, 50)),
      patch("openpilot.system.ui.widgets.button.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.html_render.gui_app.font", return_value=mock_font),
    ):
      layout = DeviceLayout()
      assert layout._brightness_setting.title == "Display Brightness"
      button_labels = [b() if callable(b) else b for b in layout._brightness_setting.action_item.buttons]
      assert button_labels == ["Auto", "Dim", "Bright"]
      assert layout._brightness_setting.action_item.selected_button == int(DisplayBrightnessMode.DIM)

      # Selecting Bright persists param and updates ui_state immediately
      layout._set_display_brightness(int(DisplayBrightnessMode.BRIGHT))
      assert self._params.get("DisplayBrightnessMode", return_default=True) == int(DisplayBrightnessMode.BRIGHT)
      mock_ui_state.set_display_brightness_mode.assert_called_once_with(DisplayBrightnessMode.BRIGHT)

      # External param update is mirrored on show_event
      self._params.put("DisplayBrightnessMode", int(DisplayBrightnessMode.AUTO), block=True)
      layout.show_event()
      assert layout._brightness_setting.action_item.selected_button == int(DisplayBrightnessMode.AUTO)

  def test_mici_device_layout_brightness_toggle(self):
    self._params.put("DisplayBrightnessMode", int(DisplayBrightnessMode.AUTO), block=True)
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

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.gui_app.texture", return_value=mock_texture),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", return_value=mock_texture),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(80, 30)),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, *args: (text, {})),
      patch("openpilot.system.ui.widgets.scroller.gui_app.texture", return_value=mock_texture),
    ):
      layout = DeviceLayoutMici()
      toggle = layout._brightness_toggle
      assert toggle._options == ["auto", "dim", "bright"]
      assert toggle.value == "auto"

      # Simulate tap -> cycles auto -> dim, persists to Params, updates ui_state immediately
      toggle._handle_mouse_release(MousePos(0, 0))
      assert toggle.value == "dim"
      assert self._params.get("DisplayBrightnessMode", return_default=True) == int(DisplayBrightnessMode.DIM)
      mock_ui_state.set_display_brightness_mode.assert_called_with(DisplayBrightnessMode.DIM)

      # Simulate second tap -> cycles dim -> bright
      toggle._handle_mouse_release(MousePos(0, 0))
      assert toggle.value == "bright"
      assert self._params.get("DisplayBrightnessMode", return_default=True) == int(DisplayBrightnessMode.BRIGHT)
      mock_ui_state.set_display_brightness_mode.assert_called_with(DisplayBrightnessMode.BRIGHT)

      # External param update is mirrored on _update_toggles()
      self._params.put("DisplayBrightnessMode", int(DisplayBrightnessMode.AUTO), block=True)
      layout._update_toggles()
      assert toggle.value == "auto"


if __name__ == "__main__":
  unittest.main()
