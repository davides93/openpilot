from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

import raylib_nb as rl

from openpilot.cereal import log
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.ui.mici.onroad.hud_renderer import (
  BLOCKED_WHEEL_ALPHA,
  READY_WHEEL_ALPHA,
  WHEEL_CYAN,
  WHEEL_GREEN,
  WHEEL_WHITE,
  HudRenderer as MiciHudRenderer,
)
from openpilot.selfdrive.ui.mici.onroad.model_renderer import LANE_LINE_COLORS as MICI_LANE_LINE_COLORS
from openpilot.selfdrive.ui.onroad.alert_renderer import Alert, get_alert
from openpilot.selfdrive.ui.onroad.augmented_road_view import BORDER_COLORS as TICI_BORDER_COLORS
from openpilot.selfdrive.ui.onroad.hud_renderer import COLORS as TICI_COLORS, CRUISE_DISABLED_CHAR, HudRenderer as TiciHudRenderer
from openpilot.selfdrive.ui.ui_state import ENGAGEABLE_HYSTERESIS, UIState, UIStatus, ui_state

AlertSize = log.SelfdriveState.AlertSize
OpenpilotState = log.SelfdriveState.OpenpilotState


class FakeSubMaster:
  def __init__(self) -> None:
    self.frame: int = 2
    self.updated: dict[str, bool] = {"selfdriveState": True, "carState": True}
    self.recv_frame: dict[str, int] = {"selfdriveState": 2, "carState": 2}
    self.recv_time: dict[str, float] = {"selfdriveState": 100.0, "carState": 100.0}
    self.data: dict[str, Any] = {
      "selfdriveState": SimpleNamespace(
        enabled=False,
        active=False,
        engageable=False,
        state=OpenpilotState.disabled,
        alertSize=SimpleNamespace(raw=int(AlertSize.none)),
        alertStatus=SimpleNamespace(raw=0),
        alertText1="",
        alertText2="",
        alertHudVisual=0,
        alertType="",
        personality="standard",
      ),
      "carState": SimpleNamespace(
        brakePressed=False,
        steeringAngleDeg=0.0,
        vCruiseCluster=100.0,
        vEgo=20.0,
        vEgoCluster=20.0,
      ),
      "deviceState": SimpleNamespace(chestnutPresent=False),
    }

  def __getitem__(self, key: str) -> Any:
    return self.data[key]


def _make_ui_state(sm: FakeSubMaster) -> UIState:
  state = object.__new__(UIState)
  state.sm = cast(Any, sm)
  state.status = UIStatus.DISENGAGED
  state._started_frame = 1
  state.started_time = 100.0
  state._engaged_prev = False
  state._started_prev = True
  state.started = True
  state.is_metric = False
  state.chestnut_compiled = False
  state.usb_connected = False
  state.chestnut_present = False
  state._offroad_transition_callbacks = []
  state._engaged_transition_callbacks = []
  state._reset_engageable()
  return state


class TestEngageableReadiness(OpenpilotTestCase):
  def test_ui_status_enum_unchanged(self) -> None:
    assert [s.name for s in UIStatus] == ["DISENGAGED", "ENGAGED", "OVERRIDE", "LATERAL_ONLY"]

  def test_ui_state_maps_lateral_only(self) -> None:
    sm = FakeSubMaster()
    state = _make_ui_state(sm)

    sm["selfdriveState"].enabled = False
    sm["selfdriveState"].state = OpenpilotState.lateralOnly
    state._update_status()
    assert state.status == UIStatus.LATERAL_ONLY
    assert state.lateral_only is True
    # openpilot is steering, so the settings that need it off stay locked
    assert state.engaged is True

    sm["selfdriveState"].state = OpenpilotState.disabled
    state._update_status()
    assert state.status == UIStatus.DISENGAGED
    assert state.lateral_only is False

  def test_ui_state_soft_disable_from_lateral_only_still_steering(self) -> None:
    sm = FakeSubMaster()
    state = _make_ui_state(sm)

    sm["selfdriveState"].state = OpenpilotState.softDisabling
    sm["selfdriveState"].active = True
    state._update_status()
    assert state.status == UIStatus.LATERAL_ONLY
    assert state.lateral_only is True
    assert state.engaged is True

    # a normal soft disable keeps showing as engaged
    sm["selfdriveState"].enabled = True
    state._update_status()
    assert state.status == UIStatus.ENGAGED
    assert state.lateral_only is False

  def test_alert_if_selfdrived_stops_while_only_steering(self) -> None:
    sm = FakeSubMaster()
    sm.updated["selfdriveState"] = False
    ss = sm["selfdriveState"]

    def timeout_alert(state, active: bool):
      ss.state, ss.active = state, active
      with (mock.patch("openpilot.selfdrive.ui.onroad.alert_renderer.COMMA_HARDWARE", True),
            mock.patch("openpilot.selfdrive.ui.onroad.alert_renderer.ui_state.received_since_started", return_value=True),
            mock.patch("openpilot.selfdrive.ui.onroad.alert_renderer.time.monotonic", return_value=sm.recv_time["selfdriveState"] + 6)):
        alert = get_alert(cast(Any, sm))
      assert alert is not None
      return alert.text2

    assert timeout_alert(OpenpilotState.lateralOnly, False) == "System Unresponsive"
    assert timeout_alert(OpenpilotState.softDisabling, True) == "System Unresponsive"
    assert timeout_alert(OpenpilotState.disabled, False) == "Reboot Device"

  def test_engageable_hysteresis_transitions(self) -> None:
    sm = FakeSubMaster()
    state = _make_ui_state(sm)

    t = 100.0
    with mock.patch("openpilot.selfdrive.ui.ui_state.time.monotonic", side_effect=lambda: t):
      state._update_status()
      assert not state.engageable

      # Brief blip shorter than hysteresis window does not flip engageable to True
      sm["selfdriveState"].engageable = True
      state._update_status()
      t += ENGAGEABLE_HYSTERESIS * 0.5
      state._update_status()
      assert not state.engageable

      sm["selfdriveState"].engageable = False
      t += 0.05
      state._update_status()
      assert not state.engageable

      # Sustained engageable >= hysteresis window flips to True
      sm["selfdriveState"].engageable = True
      state._update_status()
      t += ENGAGEABLE_HYSTERESIS - 0.01
      state._update_status()
      assert not state.engageable

      t += 0.02
      state._update_status()
      assert state.engageable

      # Brief dip shorter than hysteresis window does not flicker back to False
      sm["selfdriveState"].engageable = False
      state._update_status()
      t += ENGAGEABLE_HYSTERESIS * 0.5
      state._update_status()
      assert state.engageable

      sm["selfdriveState"].engageable = True
      t += 0.05
      state._update_status()
      assert state.engageable

      # Sustained blocked >= hysteresis window flips back to False
      sm["selfdriveState"].engageable = False
      state._update_status()
      t += ENGAGEABLE_HYSTERESIS + 0.01
      state._update_status()
      assert not state.engageable

  def test_brake_press_while_ready_preserves_readiness(self) -> None:
    sm = FakeSubMaster()
    state = _make_ui_state(sm)

    t = 200.0
    with mock.patch("openpilot.selfdrive.ui.ui_state.time.monotonic", side_effect=lambda: t):
      sm["selfdriveState"].engageable = True
      state._update_status()
      t += ENGAGEABLE_HYSTERESIS + 0.05
      state._update_status()
      assert state.engageable

      # Driver presses and holds brake pedal while otherwise ready
      sm["selfdriveState"].engageable = False
      sm["carState"].brakePressed = True
      state._update_status()
      t += 2.0
      state._update_status()
      assert state.engageable

      # Releasing brake while still blocked transitions to blocked after hysteresis
      sm["carState"].brakePressed = False
      state._update_status()
      assert state.engageable
      t += ENGAGEABLE_HYSTERESIS + 0.05
      state._update_status()
      assert not state.engageable

  def test_brake_press_while_blocked_does_not_report_ready(self) -> None:
    sm = FakeSubMaster()
    state = _make_ui_state(sm)

    t = 300.0
    with mock.patch("openpilot.selfdrive.ui.ui_state.time.monotonic", side_effect=lambda: t):
      sm["selfdriveState"].engageable = False
      sm["carState"].brakePressed = True
      state._update_status()
      t += 2.0
      state._update_status()
      assert not state.engageable

  def test_offroad_transition_resets_readiness(self) -> None:
    sm = FakeSubMaster()
    state = _make_ui_state(sm)

    t = 400.0
    with mock.patch("openpilot.selfdrive.ui.ui_state.time.monotonic", side_effect=lambda: t):
      sm["selfdriveState"].engageable = True
      state._update_status()
      t += ENGAGEABLE_HYSTERESIS + 0.05
      state._update_status()
      assert state.engageable

      # Go offroad
      state.started = False
      state._update_status()
      assert not state.engageable
      assert not state._engageable_prev_available
      assert state._engageable_pending_time is None

      # Return onroad before new selfdriveState arrives
      sm.frame = 10
      state.started = True
      state._update_status()
      assert not state.engageable

  def test_tici_hud_readiness_colors_and_full_alert_suppression(self) -> None:
    fake_texture = SimpleNamespace(width=80, height=80)
    with (
      mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.gui_app.font", return_value=mock.MagicMock()),
      mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.gui_app.texture", return_value=fake_texture),
    ):
      hud = TiciHudRenderer()

    orig_status = ui_state.status
    orig_started = ui_state.started
    orig_engageable = ui_state._engageable
    try:
      ui_state.started = True

      ui_state.status = UIStatus.DISENGAGED
      ui_state._engageable = False
      assert hud._get_readiness_colors()[2] == TICI_COLORS.BLOCKED_ICON

      ui_state._engageable = True
      assert hud._get_readiness_colors()[2] == TICI_COLORS.WHITE

      ui_state.status = UIStatus.ENGAGED
      assert hud._get_readiness_colors()[2] == TICI_COLORS.ENGAGED

      ui_state.status = UIStatus.LATERAL_ONLY
      assert hud._get_readiness_colors()[1] == TICI_COLORS.LATERAL_ONLY_BORDER
      assert hud._get_readiness_colors()[2] == TICI_COLORS.LATERAL_ONLY
      border_c = TICI_BORDER_COLORS[UIStatus.LATERAL_ONLY]
      assert (border_c.r, border_c.g, border_c.b, border_c.a) == (0x38, 0xBD, 0xF8, 0xFF)
      lane_c = MICI_LANE_LINE_COLORS[UIStatus.LATERAL_ONLY]
      assert (lane_c.r, lane_c.g, lane_c.b, lane_c.a) == (56, 189, 248, 255)

      # In LATERAL_ONLY, MAX speed box renders inactive dash even if cruise speed is cached
      hud.is_cruise_set = True
      hud.set_speed = 65.0
      with (
        mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.rl.draw_rectangle_rounded"),
        mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.rl.draw_rectangle_rounded_lines_ex"),
        mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.measure_text_cached", return_value=rl.Vector2(50, 50)),
        mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.rl.draw_text_ex") as draw_text,
      ):
        hud._draw_set_speed(rl.Rectangle(0, 0, 2100, 1020))
        drawn_texts = [call.args[1] for call in draw_text.call_args_list]
        drawn_colors = [call.args[5] for call in draw_text.call_args_list]
        assert drawn_texts == ["MAX", CRUISE_DISABLED_CHAR]
        assert drawn_colors == [TICI_COLORS.GREY, TICI_COLORS.DARK_GREY]

      ui_state.status = UIStatus.OVERRIDE
      assert hud._get_readiness_colors()[2] == TICI_COLORS.OVERRIDE

      rect = rl.Rectangle(0, 0, 2100, 1020)
      with (
        mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.rl.draw_rectangle_gradient_v"),
        mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.rl.draw_rectangle_rounded"),
        mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.rl.draw_rectangle_rounded_lines_ex"),
        mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.rl.draw_text_ex"),
        mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.measure_text_cached", return_value=rl.Vector2(50, 50)),
        mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.rl.draw_circle") as draw_circle,
        mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.rl.draw_ring"),
        mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.rl.draw_texture_v") as draw_texture_v,
      ):
        with mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.get_alert", return_value=Alert(size=int(AlertSize.full))):
          hud._render(rect)
          assert draw_circle.call_count == 0
          assert draw_texture_v.call_count == 0

        with mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.get_alert", return_value=Alert(size=int(AlertSize.mid))):
          hud._render(rect)
          assert draw_circle.call_count == 1
          assert draw_texture_v.call_count == 1
    finally:
      ui_state.status = orig_status
      ui_state.started = orig_started
      ui_state._engageable = orig_engageable

  def test_mici_hud_steering_wheel_fades_between_blocked_ready_and_engaged(self) -> None:
    fake_texture = SimpleNamespace(width=52, height=52)
    with (
      mock.patch("openpilot.selfdrive.ui.mici.onroad.hud_renderer.gui_app.font", return_value=mock.MagicMock()),
      mock.patch("openpilot.selfdrive.ui.mici.onroad.hud_renderer.gui_app.texture", return_value=fake_texture),
      mock.patch("openpilot.selfdrive.ui.mici.onroad.hud_renderer.glow_highlight_texture", return_value=fake_texture),
      mock.patch("openpilot.selfdrive.ui.mici.onroad.hud_renderer.TorqueBar", return_value=mock.MagicMock()),
    ):
      hud = MiciHudRenderer()

    orig_status = ui_state.status
    orig_started = ui_state.started
    orig_engageable = ui_state._engageable
    orig_sm = ui_state.sm
    try:
      fake_sm = FakeSubMaster()
      ui_state.sm = cast(Any, fake_sm)
      ui_state.started = True
      rect = rl.Rectangle(0, 0, 536, 240)

      def render_frames(n: int) -> tuple[rl.Color, rl.Color]:
        last_wheel_color = rl.BLANK
        last_highlight_color = rl.BLANK
        with (
          mock.patch("openpilot.selfdrive.ui.mici.onroad.status.rl.get_time", return_value=10.0),
          mock.patch("openpilot.selfdrive.ui.mici.onroad.hud_renderer.rl.draw_texture_pro") as draw_pro,
        ):
          for _ in range(n):
            fake_sm.frame += 1
            draw_pro.reset_mock()
            hud._draw_steering_wheel(rect)
            last_wheel_color = draw_pro.call_args_list[0].args[-1]
            last_highlight_color = draw_pro.call_args_list[1].args[-1]
        return last_wheel_color, last_highlight_color

      # Disengaged & blocked -> heavily dimmed white
      ui_state.status = UIStatus.DISENGAGED
      ui_state._engageable = False
      wheel_blocked, highlight_blocked = render_frames(40)
      assert (wheel_blocked.r, wheel_blocked.g, wheel_blocked.b) == (WHEEL_WHITE.r, WHEEL_WHITE.g, WHEEL_WHITE.b)
      assert abs(wheel_blocked.a - int(255 * BLOCKED_WHEEL_ALPHA)) <= 2
      assert highlight_blocked.a == 0

      # Disengaged & ready -> fades smoothly to clear white
      ui_state._engageable = True
      wheel_mid, _ = render_frames(3)
      assert wheel_blocked.a < wheel_mid.a < int(255 * READY_WHEEL_ALPHA)
      wheel_ready, highlight_ready = render_frames(60)
      assert (wheel_ready.r, wheel_ready.g, wheel_ready.b) == (WHEEL_WHITE.r, WHEEL_WHITE.g, WHEEL_WHITE.b)
      assert wheel_ready.a >= int(255 * READY_WHEEL_ALPHA) - 2
      assert highlight_ready.a == 0

      # Engaged -> transitions to green with full alpha and highlight
      ui_state.status = UIStatus.ENGAGED
      wheel_engaged, highlight_engaged = render_frames(60)
      assert abs(wheel_engaged.r - WHEEL_GREEN.r) <= 2
      assert abs(wheel_engaged.g - WHEEL_GREEN.g) <= 2
      assert abs(wheel_engaged.b - WHEEL_GREEN.b) <= 2
      assert wheel_engaged.a >= 253
      assert highlight_engaged.a >= 250

      # Lateral-only -> transitions to cyan with full alpha and highlight
      ui_state.status = UIStatus.LATERAL_ONLY
      wheel_lat, highlight_lat = render_frames(60)
      assert abs(wheel_lat.r - WHEEL_CYAN.r) <= 2
      assert abs(wheel_lat.g - WHEEL_CYAN.g) <= 2
      assert abs(wheel_lat.b - WHEEL_CYAN.b) <= 2
      assert wheel_lat.a >= 253
      assert highlight_lat.a >= 250
    finally:
      ui_state.status = orig_status
      ui_state.started = orig_started
      ui_state._engageable = orig_engageable
      ui_state.sm = orig_sm
