import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch
import raylib_nb as rl

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.selfdrive.controls.lib.longitudinal_planner import (
  SPEED_LIMIT_OFFSET_FIXED,
  SPEED_LIMIT_OFFSET_PERCENTAGE,
)
from openpilot.selfdrive.ui.layouts.settings import speed_limit_assist as sla_settings_mod
from openpilot.selfdrive.ui.layouts.settings import toggles as toggles_mod
from openpilot.selfdrive.ui.mici.layouts.settings import driving as mici_driving_mod
from openpilot.selfdrive.ui.mici.layouts.settings import speed_limit_assist as mici_sla_mod
from openpilot.selfdrive.ui.onroad import hud_renderer as tici_hud_mod
from openpilot.selfdrive.ui.mici.onroad import hud_renderer as mici_hud_mod
from openpilot.selfdrive.ui.ui_state import UIState, UIStatus
from openpilot.selfdrive.ui import ui_state as ui_state_mod

SpeedLimitSign = log.NavInstruction.SpeedLimitSign


class _FakeSM:
  def __init__(
    self,
    *,
    v_ego: float = 0.0,
    v_cruise_cluster: float = 255.0,
    engaged: bool = False,
    speed_limit_ms: float = 0.0,
    speed_limit_sign=SpeedLimitSign.mutcd,
    nav_alive: bool = True,
    nav_valid: bool = True,
  ):
    self._data = {
      'carState': types.SimpleNamespace(
        vCruiseCluster=v_cruise_cluster,
        vEgoCluster=0.0,
        vEgo=v_ego,
        steeringAngleDeg=0.0,
      ),
      'selfdriveState': types.SimpleNamespace(
        enabled=engaged,
        personality="standard",
        alertSize=types.SimpleNamespace(raw=0),
        alertStatus=types.SimpleNamespace(raw=0),
        alertText1="",
        alertText2="",
        alertHudVisual=0,
        alertType="",
      ),
      'navInstruction': types.SimpleNamespace(
        speedLimit=speed_limit_ms,
        speedLimitSign=speed_limit_sign,
      ),
    }
    self.alive = {'navInstruction': nav_alive}
    self.valid = {'navInstruction': nav_valid}
    self.updated = {'selfdriveState': False}
    self.recv_time = {'selfdriveState': 0.0}
    self.frame = 1

  def __getitem__(self, key):
    return self._data[key]


class TestSpeedLimitParamsPersistence(unittest.TestCase):
  def test_defaults_and_persistence_across_restarts(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      params = Params(tmpdir)
      self.assertFalse(params.get_bool("SpeedLimitAssistEnabled"))
      self.assertEqual(params.get("SpeedLimitOffsetType", return_default=True), SPEED_LIMIT_OFFSET_FIXED)
      self.assertEqual(params.get("SpeedLimitOffset", return_default=True), 0)

      params.put_bool("SpeedLimitAssistEnabled", True, block=True)
      params.put("SpeedLimitOffsetType", SPEED_LIMIT_OFFSET_PERCENTAGE, block=True)
      params.put("SpeedLimitOffset", 10, block=True)

      # Simulate restart with a fresh Params + UIState instance pointing at the same directory
      reloaded_params = Params(tmpdir)
      with patch.object(ui_state_mod, "Params", return_value=reloaded_params):
        reloaded_ui = object.__new__(UIState)
        reloaded_ui._initialize()

      self.assertTrue(reloaded_ui.speed_limit_assist_enabled)
      self.assertEqual(reloaded_ui.speed_limit_offset_type, SPEED_LIMIT_OFFSET_PERCENTAGE)
      self.assertEqual(reloaded_ui.speed_limit_offset, 10)


class TestSpeedLimitSettingsLayouts(unittest.TestCase):
  def setUp(self):
    self.tmpdir = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmpdir.cleanup)
    self.params = Params(self.tmpdir.name)
    with patch.object(ui_state_mod, "Params", return_value=self.params):
      self.fake_ui_state = object.__new__(UIState)
      self.fake_ui_state._initialize()

  def test_tici_toggles_persist_and_gate_on_longitudinal_control(self):
    fake_font = MagicMock()
    fake_texture = types.SimpleNamespace(width=80, height=80)
    with (
      patch.object(toggles_mod, "Params", return_value=self.params),
      patch.object(toggles_mod, "ui_state", self.fake_ui_state),
      patch.object(sla_settings_mod, "ui_state", self.fake_ui_state),
      patch("openpilot.selfdrive.ui.layouts.settings.initial_cruise_speed.ui_state", self.fake_ui_state),
      patch("openpilot.system.ui.lib.application.gui_app.font", return_value=fake_font),
      patch("openpilot.system.ui.lib.application.gui_app.texture", return_value=fake_texture),
    ):
      layout = toggles_mod.TogglesLayout()

      # Hidden when car lacks openpilot longitudinal control
      self.fake_ui_state.has_longitudinal_control = False
      self.assertFalse(layout._speed_limit_assist.is_visible)
      self.assertFalse(layout._speed_limit_offset_type.is_visible)
      self.assertFalse(layout._speed_limit_offset.is_visible)

      # Visible when car has openpilot longitudinal control
      self.fake_ui_state.has_longitudinal_control = True
      self.assertTrue(layout._speed_limit_assist.is_visible)
      self.assertTrue(layout._speed_limit_offset_type.is_visible)
      self.assertTrue(layout._speed_limit_offset.is_visible)

      # Persist via layout callbacks and offset stepper
      layout._set_speed_limit_assist(True)
      layout._set_speed_limit_offset_type(SPEED_LIMIT_OFFSET_PERCENTAGE)
      layout._speed_limit_offset.action_item._adjust_offset(5)

      self.assertTrue(self.params.get_bool("SpeedLimitAssistEnabled"))
      self.assertEqual(self.params.get("SpeedLimitOffsetType", return_default=True), SPEED_LIMIT_OFFSET_PERCENTAGE)
      self.assertEqual(self.params.get("SpeedLimitOffset", return_default=True), 5)

  def test_mici_driving_persists_and_gates_on_longitudinal_control(self):
    fake_font = MagicMock()
    fake_texture = types.SimpleNamespace(width=75, height=64)
    with (
      patch.object(mici_driving_mod, "ui_state", self.fake_ui_state),
      patch.object(mici_sla_mod, "ui_state", self.fake_ui_state),
      patch.object(sla_settings_mod, "ui_state", self.fake_ui_state),
      patch("openpilot.selfdrive.ui.layouts.settings.initial_cruise_speed.ui_state", self.fake_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.initial_cruise_speed.ui_state", self.fake_ui_state),
      patch("openpilot.selfdrive.ui.mici.widgets.button.Params", return_value=self.params),
      patch("openpilot.system.ui.lib.application.gui_app.font", return_value=fake_font),
      patch("openpilot.system.ui.lib.application.gui_app.texture", return_value=fake_texture),
    ):
      layout = mici_driving_mod.DrivingLayoutMici()

      # Hidden without longitudinal control
      self.fake_ui_state.has_longitudinal_control = False
      self.assertFalse(layout._speed_limit_assist_toggle.is_visible)
      self.assertFalse(layout._speed_limit_offset_type.is_visible)
      self.assertFalse(layout._speed_limit_offset.is_visible)

      # Visible with longitudinal control
      self.fake_ui_state.has_longitudinal_control = True
      self.assertTrue(layout._speed_limit_assist_toggle.is_visible)
      self.assertTrue(layout._speed_limit_offset_type.is_visible)
      self.assertTrue(layout._speed_limit_offset.is_visible)

      # Persist values and refresh
      self.params.put_bool("SpeedLimitAssistEnabled", True, block=True)
      self.params.put("SpeedLimitOffsetType", SPEED_LIMIT_OFFSET_FIXED, block=True)
      sla_settings_mod.set_speed_limit_offset(5)
      layout._update_toggles()

      self.assertTrue(layout._speed_limit_assist_toggle._checked)
      self.assertEqual(layout._speed_limit_offset.get_value(), "+5 mph")


class TestTiciHudSpeedLimit(unittest.TestCase):
  def _make_hud(self) -> tici_hud_mod.HudRenderer:
    fake_font = MagicMock()
    fake_texture = types.SimpleNamespace(width=80, height=80)
    with (
      patch.object(tici_hud_mod.gui_app, 'font', return_value=fake_font),
      patch.object(tici_hud_mod.gui_app, 'texture', return_value=fake_texture),
    ):
      return tici_hud_mod.HudRenderer()

  def test_tici_hud_states_and_rendering(self):
    hud = self._make_hud()
    rect = rl.Rectangle(0, 0, 2160, 1080)

    # 1. Active Speed Limit Assist (MUTCD 55 mph, +5 mph offset -> 60 mph target, MAX 60 mph)
    sm_active = _FakeSM(
      v_ego=60.0 * CV.MPH_TO_MS,
      v_cruise_cluster=60.0 * CV.MPH_TO_KPH,
      engaged=True,
      speed_limit_ms=55.0 * CV.MPH_TO_MS,
      speed_limit_sign=SpeedLimitSign.mutcd,
    )
    drawn_texts: list[str] = []
    with (
      patch.object(tici_hud_mod.ui_state, 'sm', sm_active),
      patch.object(tici_hud_mod.ui_state, 'received_since_started', return_value=True),
      patch.object(tici_hud_mod.ui_state, 'is_metric', False),
      patch.object(tici_hud_mod.ui_state, 'has_longitudinal_control', True),
      patch.object(tici_hud_mod.ui_state, 'speed_limit_assist_enabled', True),
      patch.object(tici_hud_mod.ui_state, 'speed_limit_offset_type', SPEED_LIMIT_OFFSET_FIXED),
      patch.object(tici_hud_mod.ui_state, 'speed_limit_offset', 5),
      patch.object(tici_hud_mod.ui_state, 'status', UIStatus.ENGAGED),
      patch.object(tici_hud_mod, 'get_alert', return_value=None),
      patch.object(tici_hud_mod, 'measure_text_cached', return_value=rl.Vector2(80, 30)),
      patch.object(rl, 'draw_rectangle_gradient_v'),
      patch.object(rl, 'draw_rectangle_rounded'),
      patch.object(rl, 'draw_rectangle_rounded_lines_ex'),
      patch.object(rl, 'draw_circle'),
      patch.object(rl, 'draw_ring'),
      patch.object(rl, 'draw_texture_v'),
      patch.object(rl, 'draw_text_ex', side_effect=lambda _f, text, *_a: drawn_texts.append(text)),
    ):
      hud._update_state()
      self.assertEqual(hud.speed_limit, 55)
      self.assertTrue(hud.speed_limit_assist_active)
      self.assertFalse(hud.is_over_speed_limit)
      self.assertEqual(hud._get_speed_limit_accent_color(), tici_hud_mod.COLORS.SPEED_LIMIT_ASSIST)
      hud._render(rect)

    assert "SPEED" in drawn_texts
    assert "LIMIT" in drawn_texts
    assert "55" in drawn_texts
    assert "ASSIST +5" in drawn_texts

    # 2. Display-only over-limit alert (Vienna 80 km/h, ego 88 km/h, assist off -> red border, no ASSIST badge)
    sm_over = _FakeSM(
      v_ego=88.0 * CV.KPH_TO_MS,
      v_cruise_cluster=90.0,
      engaged=True,
      speed_limit_ms=80.0 * CV.KPH_TO_MS,
      speed_limit_sign=SpeedLimitSign.vienna,
    )
    drawn_texts.clear()
    with (
      patch.object(tici_hud_mod.ui_state, 'sm', sm_over),
      patch.object(tici_hud_mod.ui_state, 'received_since_started', return_value=True),
      patch.object(tici_hud_mod.ui_state, 'is_metric', True),
      patch.object(tici_hud_mod.ui_state, 'has_longitudinal_control', True),
      patch.object(tici_hud_mod.ui_state, 'speed_limit_assist_enabled', False),
      patch.object(tici_hud_mod.ui_state, 'speed_limit_offset_type', SPEED_LIMIT_OFFSET_FIXED),
      patch.object(tici_hud_mod.ui_state, 'speed_limit_offset', 0),
      patch.object(tici_hud_mod.ui_state, 'status', UIStatus.ENGAGED),
      patch.object(tici_hud_mod, 'get_alert', return_value=None),
      patch.object(tici_hud_mod, 'measure_text_cached', return_value=rl.Vector2(80, 30)),
      patch.object(rl, 'draw_rectangle_gradient_v'),
      patch.object(rl, 'draw_rectangle_rounded'),
      patch.object(rl, 'draw_rectangle_rounded_lines_ex'),
      patch.object(rl, 'draw_circle'),
      patch.object(rl, 'draw_ring') as mock_ring,
      patch.object(rl, 'draw_texture_v'),
      patch.object(rl, 'draw_text_ex', side_effect=lambda _f, text, *_a: drawn_texts.append(text)),
    ):
      hud._update_state()
      self.assertEqual(hud.speed_limit, 80)
      self.assertFalse(hud.speed_limit_assist_active)
      self.assertTrue(hud.is_over_speed_limit)
      self.assertEqual(hud._get_speed_limit_accent_color(), tici_hud_mod.COLORS.SPEED_LIMIT_OVER_RED)
      hud._render(rect)

    assert "80" in drawn_texts
    self.assertFalse(any("ASSIST" in t for t in drawn_texts))
    self.assertGreaterEqual(mock_ring.call_count, 2)


class TestMiciHudSpeedLimit(unittest.TestCase):
  def _make_hud(self) -> mici_hud_mod.HudRenderer:
    fake_font = MagicMock()
    fake_texture = types.SimpleNamespace(width=52, height=52)
    with (
      patch.object(mici_hud_mod.gui_app, 'font', return_value=fake_font),
      patch.object(mici_hud_mod.gui_app, 'texture', return_value=fake_texture),
      patch.object(mici_hud_mod, 'glow_highlight_texture', return_value=fake_texture),
      patch.object(mici_hud_mod, 'TorqueBar', return_value=MagicMock()),
    ):
      return mici_hud_mod.HudRenderer()

  def test_mici_hud_active_assist_and_over_limit_states(self):
    hud = self._make_hud()
    rect = rl.Rectangle(0, 0, 436, 240)
    drawn_texts: list[str] = []

    sm_active = _FakeSM(
      v_ego=60.0 * CV.MPH_TO_MS,
      v_cruise_cluster=60.0 * CV.MPH_TO_KPH,
      engaged=True,
      speed_limit_ms=55.0 * CV.MPH_TO_MS,
      speed_limit_sign=SpeedLimitSign.mutcd,
    )
    with (
      patch.object(mici_hud_mod.ui_state, 'sm', sm_active),
      patch.object(mici_hud_mod.ui_state, 'received_since_started', return_value=True),
      patch.object(mici_hud_mod.ui_state, 'is_metric', False),
      patch.object(mici_hud_mod.ui_state, 'has_longitudinal_control', True),
      patch.object(mici_hud_mod.ui_state, 'speed_limit_assist_enabled', True),
      patch.object(mici_hud_mod.ui_state, 'speed_limit_offset_type', SPEED_LIMIT_OFFSET_FIXED),
      patch.object(mici_hud_mod.ui_state, 'speed_limit_offset', 5),
      patch.object(mici_hud_mod, 'measure_text_cached', return_value=rl.Vector2(30, 14)),
      patch.object(mici_hud_mod, '_draw_text'),
      patch.object(hud, '_draw_model_source'),
      patch.object(rl, 'get_time', return_value=10.0),
      patch.object(rl, 'draw_rectangle_rounded'),
      patch.object(rl, 'draw_rectangle_rounded_lines_ex'),
      patch.object(rl, 'draw_text_ex', side_effect=lambda _f, text, *_a: drawn_texts.append(text)),
    ):
      hud._update_state()
      self.assertEqual(hud.speed_limit, 55)
      self.assertTrue(hud.speed_limit_assist_active)
      self.assertEqual(hud._get_speed_limit_accent_color(), mici_hud_mod.SPEED_LIMIT_ASSIST_GREEN)
      hud._render(rect)

    assert "55" in drawn_texts
    assert "ASSIST +5" in drawn_texts

    # Display-only amber alert (ego 58 mph in 55 mph zone, assist off)
    sm_amber = _FakeSM(
      v_ego=58.0 * CV.MPH_TO_MS,
      v_cruise_cluster=60.0 * CV.MPH_TO_KPH,
      engaged=True,
      speed_limit_ms=55.0 * CV.MPH_TO_MS,
      speed_limit_sign=SpeedLimitSign.mutcd,
    )
    with (
      patch.object(mici_hud_mod.ui_state, 'sm', sm_amber),
      patch.object(mici_hud_mod.ui_state, 'received_since_started', return_value=True),
      patch.object(mici_hud_mod.ui_state, 'is_metric', False),
      patch.object(mici_hud_mod.ui_state, 'has_longitudinal_control', True),
      patch.object(mici_hud_mod.ui_state, 'speed_limit_assist_enabled', False),
      patch.object(mici_hud_mod.ui_state, 'speed_limit_offset_type', SPEED_LIMIT_OFFSET_FIXED),
      patch.object(mici_hud_mod.ui_state, 'speed_limit_offset', 0),
      patch.object(rl, 'get_time', return_value=11.0),
    ):
      hud._update_state()
      self.assertFalse(hud.speed_limit_assist_active)
      self.assertTrue(hud.is_over_speed_limit)
      self.assertEqual(hud._get_speed_limit_accent_color(), mici_hud_mod.SPEED_LIMIT_OVER_AMBER)

  def test_ui_state_update_params_handles_none_defaults(self):
    class _NoneParams:
      def get(self, key, block=False, return_default=False):
        return None

      def get_bool(self, key, block=False):
        return False

    orig_offset_type = tici_hud_mod.ui_state.speed_limit_offset_type
    orig_offset = tici_hud_mod.ui_state.speed_limit_offset
    try:
      with patch.object(tici_hud_mod.ui_state, 'params', _NoneParams()):
        tici_hud_mod.ui_state.update_params(force=True)
      self.assertEqual(tici_hud_mod.ui_state.speed_limit_offset_type, 0)
      self.assertEqual(tici_hud_mod.ui_state.speed_limit_offset, 0)
    finally:
      tici_hud_mod.ui_state.speed_limit_offset_type = orig_offset_type
      tici_hud_mod.ui_state.speed_limit_offset = orig_offset


if __name__ == '__main__':
  unittest.main()
