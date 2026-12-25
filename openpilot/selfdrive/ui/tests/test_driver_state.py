import types
import unittest
from typing import Any, cast
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.cereal import log, messaging
from openpilot.selfdrive.ui import UI_BORDER_SIZE
from openpilot.selfdrive.ui.onroad import alert_renderer as alert_mod
from openpilot.selfdrive.ui.onroad import driver_state as driver_state_mod
from openpilot.selfdrive.ui.onroad.driver_state import (
  ARC_ALPHA_DEFAULT,
  ARC_ALPHA_WARNING,
  AWARENESS_UNFULL_PERCENT,
  BTN_SIZE,
  DriverStateRenderer,
)
from openpilot.selfdrive.ui.onroad.hud_renderer import UI_CONFIG as HUD_UI_CONFIG

AlertSize = log.SelfdriveState.AlertSize
MonitoringPolicy = log.DriverMonitoringState.MonitoringPolicy


class _FakeSM:
  def __init__(
    self,
    *,
    alert_size: Any = AlertSize.none,
    active_policy: Any = MonitoringPolicy.vision,
    is_rhd: bool = False,
    awareness_percent: int = 100,
    face_detected: bool = True,
    dm_valid: bool = True,
    face_orientation: tuple[float, float, float] = (0.0, 0.35, 0.0),
  ):
    self._data = {
      "selfdriveState": types.SimpleNamespace(alertSize=alert_size, enabled=True, active=True,
                                              state=log.SelfdriveState.OpenpilotState.enabled),
      "driverMonitoringState": types.SimpleNamespace(
        activePolicy=active_policy,
        isRHD=is_rhd,
        visionPolicyState=types.SimpleNamespace(
          awarenessPercent=awareness_percent,
          faceDetected=face_detected,
        ),
      ),
      "driverStateV2": types.SimpleNamespace(
        leftDriverData=types.SimpleNamespace(faceOrientation=list(face_orientation)),
        rightDriverData=types.SimpleNamespace(faceOrientation=list(face_orientation)),
      ),
    }
    self.valid = {"driverMonitoringState": dm_valid}

  def __getitem__(self, key: str) -> Any:
    return self._data[key]


def _make_renderer(rect: rl.Rectangle | None = None) -> DriverStateRenderer:
  fake_texture = types.SimpleNamespace(width=144, height=144)
  with patch.object(driver_state_mod.gui_app, "texture", return_value=fake_texture):
    renderer = DriverStateRenderer()
  renderer._rect = rect or rl.Rectangle(30, 30, 2100, 1020)
  return renderer


def _render_and_capture(renderer: DriverStateRenderer) -> tuple[rl.Color, list[rl.Color]]:
  icon_tints: list[rl.Color] = []
  spline_colors: list[rl.Color] = []

  def _capture_texture(_tex, _pos, tint):
    icon_tints.append(rl.Color(tint.r, tint.g, tint.b, tint.a))

  def _capture_spline(_points, _count, _thick, color):
    spline_colors.append(rl.Color(color.r, color.g, color.b, color.a))

  with (
    patch.object(rl, "draw_circle"),
    patch.object(rl, "draw_texture_v", side_effect=_capture_texture),
    patch.object(rl, "draw_spline_linear", side_effect=_capture_spline),
  ):
    renderer._render(renderer._rect)

  assert len(icon_tints) == 1
  return icon_tints[0], spline_colors


class TestDriverStateRenderer(unittest.TestCase):
  def _run_with_state(
    self,
    renderer: DriverStateRenderer,
    sm: _FakeSM,
    *,
    engaged: bool = True,
    received_driver_state: bool = True,
    steps: int = 1,
  ) -> tuple[rl.Color, list[rl.Color]]:
    orig_sm = driver_state_mod.ui_state.sm
    orig_started = driver_state_mod.ui_state.started
    try:
      sm["selfdriveState"].enabled = engaged
      sm["selfdriveState"].active = engaged
      driver_state_mod.ui_state.sm = cast(Any, sm)
      driver_state_mod.ui_state.started = True
      with patch.object(driver_state_mod.ui_state, "received_since_started", return_value=received_driver_state):
        for _ in range(steps):
          renderer._update_state()
        return _render_and_capture(renderer)
    finally:
      driver_state_mod.ui_state.sm = orig_sm
      driver_state_mod.ui_state.started = orig_started

  def test_progressive_green_to_orange_interpolation_below_awareness_threshold(self):
    renderer = _make_renderer()
    sm = _FakeSM(awareness_percent=AWARENESS_UNFULL_PERCENT, face_detected=True)

    # At or above 95% awareness: stays full engaged green with default arc alpha
    self._run_with_state(renderer, sm, engaged=True, steps=20)
    self.assertFalse(renderer.awareness_unfull)
    self.assertEqual((renderer.arc_color.r, renderer.arc_color.g, renderer.arc_color.b), (26, 242, 66))
    self.assertAlmostEqual(renderer.arc_color.a, int(ARC_ALPHA_DEFAULT * 255), delta=2)

    # Drop below 95% awareness: progressive intermediate blend after a few frames
    sm["driverMonitoringState"].visionPolicyState.awarenessPercent = AWARENESS_UNFULL_PERCENT - 1
    self._run_with_state(renderer, sm, engaged=True, steps=3)
    self.assertTrue(renderer.awareness_unfull)
    self.assertGreater(renderer.arc_color.r, 26)
    self.assertLess(renderer.arc_color.r, 255)
    self.assertLess(renderer.arc_color.g, 242)
    self.assertGreater(renderer.arc_color.g, 115)
    self.assertGreater(renderer.arc_color.a, int(ARC_ALPHA_DEFAULT * 255))

    # Sustained low awareness converges to amber-orange with boosted alpha
    self._run_with_state(renderer, sm, engaged=True, steps=60)
    self.assertAlmostEqual(renderer.arc_color.r, 255, delta=2)
    self.assertAlmostEqual(renderer.arc_color.g, 115, delta=2)
    self.assertAlmostEqual(renderer.arc_color.b, 0, delta=2)
    self.assertAlmostEqual(renderer.arc_color.a, int(ARC_ALPHA_WARNING * 255), delta=3)

    # Recovering awareness >= 95% returns smoothly to engaged green
    sm["driverMonitoringState"].visionPolicyState.awarenessPercent = 100
    self._run_with_state(renderer, sm, engaged=True, steps=60)
    self.assertFalse(renderer.awareness_unfull)
    self.assertAlmostEqual(renderer.arc_color.r, 26, delta=2)
    self.assertAlmostEqual(renderer.arc_color.g, 242, delta=2)
    self.assertAlmostEqual(renderer.arc_color.b, 66, delta=2)
    self.assertAlmostEqual(renderer.arc_color.a, int(ARC_ALPHA_DEFAULT * 255), delta=3)

  def test_face_not_detected_dims_widget_and_fades_out_arcs(self):
    renderer = _make_renderer()
    sm = _FakeSM(awareness_percent=100, face_detected=True)

    icon_active, _ = self._run_with_state(renderer, sm, engaged=True, steps=20)
    self.assertEqual(icon_active.a, int(255 * 0.65))
    self.assertLess(renderer.dm_fade_state, 0.05)

    # Losing face tracking dims icon opacity and fades gaze arcs out
    sm["driverMonitoringState"].visionPolicyState.faceDetected = False
    icon_dimmed, _ = self._run_with_state(renderer, sm, engaged=True, steps=40)
    self.assertFalse(renderer.face_detected)
    self.assertEqual(icon_dimmed.a, int(255 * 0.2))
    self.assertGreater(renderer.dm_fade_state, 0.99)
    self.assertLessEqual(renderer.arc_color.a, 2)

  def test_invalid_dm_or_non_vision_policy_stays_dimmed_and_not_orange(self):
    for dm_valid, policy in (
      (False, MonitoringPolicy.vision),
      (True, MonitoringPolicy.wheeltouch),
    ):
      renderer = _make_renderer()
      sm = _FakeSM(
        dm_valid=dm_valid,
        active_policy=policy,
        awareness_percent=10,
        face_detected=True,
      )
      icon_tint, _ = self._run_with_state(renderer, sm, engaged=True, steps=40)
      self.assertFalse(renderer.is_active)
      self.assertFalse(renderer.awareness_unfull)
      self.assertEqual(icon_tint.a, int(255 * 0.2))
      self.assertEqual((renderer.arc_color.r, renderer.arc_color.g, renderer.arc_color.b), (26, 242, 66))
      self.assertLessEqual(renderer.arc_color.a, 2)

  def test_disengaged_keeps_neutral_gray_arc_color(self):
    renderer = _make_renderer()
    sm = _FakeSM(awareness_percent=20, face_detected=True)

    self._run_with_state(renderer, sm, engaged=False, steps=40)
    self.assertEqual((renderer.arc_color.r, renderer.arc_color.g, renderer.arc_color.b), (139, 139, 139))
    self.assertAlmostEqual(renderer.arc_color.a, int(ARC_ALPHA_DEFAULT * 255), delta=2)

  def test_alert_safe_vertical_repositioning_matches_alert_renderer(self):
    content_rect = rl.Rectangle(30, 30, 2100, 1020)
    renderer = _make_renderer(content_rect)

    fake_font = MagicMock()
    with patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=fake_font):
      alert_renderer = alert_mod.AlertRenderer()

    header_bottom = content_rect.y + HUD_UI_CONFIG.header_height
    default_y = content_rect.y + content_rect.height - (UI_BORDER_SIZE + BTN_SIZE // 2)

    # No alert: default bottom position
    sm_none = _FakeSM(alert_size=AlertSize.none)
    self._run_with_state(renderer, sm_none, engaged=True, steps=1)
    self.assertAlmostEqual(renderer.position_y, default_y)

    # Small and mid alerts (including real capnp _DynamicEnum values): lifted cleanly above banner
    for size in (AlertSize.small, AlertSize.mid):
      msg = messaging.new_message("selfdriveState")
      msg.selfdriveState.alertSize = size
      capnp_alert_size = msg.as_reader().selfdriveState.alertSize

      sm_alert = _FakeSM(alert_size=capnp_alert_size)
      self._run_with_state(renderer, sm_alert, engaged=True, steps=1)

      alert_rect = alert_renderer._get_alert_rect(content_rect, int(size))
      widget_top = renderer.position_y - BTN_SIZE / 2
      widget_bottom = renderer.position_y + BTN_SIZE / 2

      self.assertAlmostEqual(renderer.position_y, alert_rect.y - UI_BORDER_SIZE - BTN_SIZE // 2)
      self.assertLessEqual(widget_bottom, alert_rect.y - UI_BORDER_SIZE + 0.01)
      self.assertGreater(widget_top, header_bottom)

  def test_visibility_allows_small_and_mid_alerts_and_hides_full_alert(self):
    renderer = _make_renderer()
    orig_sm = driver_state_mod.ui_state.sm
    try:
      with patch.object(driver_state_mod.ui_state, "received_since_started", return_value=True):
        for size, expected_visible in (
          (AlertSize.none, True),
          (AlertSize.small, True),
          (AlertSize.mid, True),
          (AlertSize.full, False),
        ):
          msg = messaging.new_message("selfdriveState")
          msg.selfdriveState.alertSize = size
          driver_state_mod.ui_state.sm = cast(Any, _FakeSM(alert_size=msg.as_reader().selfdriveState.alertSize))
          self.assertEqual(renderer.is_visible, expected_visible, f"unexpected visibility for alertSize={size}")

      # Still hidden before driverStateV2 has been received
      with patch.object(driver_state_mod.ui_state, "received_since_started", return_value=False):
        driver_state_mod.ui_state.sm = cast(Any, _FakeSM(alert_size=AlertSize.small))
        self.assertFalse(renderer.is_visible)
    finally:
      driver_state_mod.ui_state.sm = orig_sm

  def test_short_viewport_clamps_position_y_inside_rect(self):
    short_rect = rl.Rectangle(30, 30, 1280, 500)
    renderer = _make_renderer(short_rect)
    sm_mid = _FakeSM(alert_size=AlertSize.mid)
    self._run_with_state(renderer, sm_mid, engaged=True, steps=1)

    self.assertGreaterEqual(renderer.position_y - BTN_SIZE / 2, short_rect.y)
    self.assertLessEqual(renderer.position_y + BTN_SIZE / 2, short_rect.y + short_rect.height)


if __name__ == "__main__":
  unittest.main()
