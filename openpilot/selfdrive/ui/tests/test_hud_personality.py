from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

import raylib_nb as rl

from openpilot.cereal import log
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.ui.mici.onroad import augmented_road_view as mici_arv_mod
from openpilot.selfdrive.ui.mici.onroad import hud_renderer as mici_hud_mod
from openpilot.selfdrive.ui.mici.onroad import long_indicator as mici_long_mod
from openpilot.selfdrive.ui.onroad import augmented_road_view as tici_arv_mod
from openpilot.selfdrive.ui.onroad import hud_renderer as tici_hud_mod
from openpilot.selfdrive.ui.ui_state import (
  PERSONALITY_PENDING_TIMEOUT_SEC,
  PERSONALITY_TAP_DEBOUNCE_SEC,
  UIState,
  UIStatus,
)
from openpilot.system.ui.lib.application import GuiApplication, MouseEvent, MousePos

AlertSize = log.SelfdriveState.AlertSize
LongitudinalPersonality = log.LongitudinalPersonality


class _FakeSubMaster:
  def __init__(self, personality: int = int(LongitudinalPersonality.standard), received_ss: bool = True) -> None:
    self.frame: int = 2
    self.recv_frame: dict[str, int] = {
      "selfdriveState": 2 if received_ss else 0,
      "carState": 2,
    }
    self.updated: dict[str, bool] = {"selfdriveState": received_ss, "carState": True}
    self.recv_time: dict[str, float] = {"selfdriveState": 100.0, "carState": 100.0}
    self.data: dict[str, Any] = {
      "selfdriveState": SimpleNamespace(
        enabled=True,
        engageable=True,
        state=log.SelfdriveState.OpenpilotState.enabled,
        alertSize=SimpleNamespace(raw=int(AlertSize.none)),
        alertStatus=SimpleNamespace(raw=0),
        alertText1="",
        alertText2="",
        alertHudVisual=0,
        alertType="",
        personality=SimpleNamespace(raw=personality),
      ),
      "carState": SimpleNamespace(
        brakePressed=False,
        steeringAngleDeg=0.0,
        vCruiseCluster=105.0,
        vEgo=28.6,
        vEgoCluster=28.6,
      ),
    }

  def __getitem__(self, key: str) -> Any:
    return self.data[key]


def _make_ui_state(
  *,
  has_long: bool = True,
  started: bool = True,
  received_ss: bool = True,
  ss_personality: int = int(LongitudinalPersonality.standard),
  param_personality: int = int(LongitudinalPersonality.standard),
) -> tuple[UIState, _FakeSubMaster, mock.MagicMock]:
  sm = _FakeSubMaster(personality=ss_personality, received_ss=received_ss)
  params = mock.MagicMock()
  state = object.__new__(UIState)
  state.sm = cast(Any, sm)
  state.params = params
  state.status = UIStatus.ENGAGED
  state._started_frame = 1
  state.started_time = 100.0
  state._engaged_prev = True
  state._started_prev = started
  state.started = started
  state.is_metric = False
  state.has_longitudinal_control = has_long
  state.personality_param = param_personality
  state.personality = LongitudinalPersonality.standard
  state._last_personality_tap_time = -1.0
  state._pending_personality = None
  state._pending_personality_until = 0.0
  state._offroad_transition_callbacks = []
  state._engaged_transition_callbacks = []
  state._reset_engageable()
  return state, sm, params


def _fake_measure_text(_font: Any, text: str, font_size: int, spacing: float = 0.0) -> rl.Vector2:
  return rl.Vector2(len(text) * font_size * 0.56, float(font_size))


class TestUIStatePersonalityCycling(OpenpilotTestCase):
  def test_active_personality_reads_selfdrive_state_or_falls_back_to_param(self) -> None:
    state, sm, _ = _make_ui_state(
      received_ss=True,
      ss_personality=int(LongitudinalPersonality.aggressive),
      param_personality=int(LongitudinalPersonality.relaxed),
    )
    assert state.active_personality(now=10.0) == int(LongitudinalPersonality.aggressive)

    # Before selfdriveState is received since drive start, fall back to personality_param
    sm.recv_frame["selfdriveState"] = 0
    assert state.active_personality(now=10.0) == int(LongitudinalPersonality.relaxed)

  def test_cycle_personality_order_non_blocking_debounce_and_pending_override(self) -> None:
    state, sm, params = _make_ui_state(
      has_long=True,
      received_ss=True,
      ss_personality=int(LongitudinalPersonality.standard),
      param_personality=int(LongitudinalPersonality.standard),
    )

    # First tap: Standard (1) -> Aggressive (0)
    new_val = state.cycle_personality(now=10.0)
    assert new_val == int(LongitudinalPersonality.aggressive)
    params.put.assert_called_once_with("LongitudinalPersonality", int(LongitudinalPersonality.aggressive))
    assert state.personality_param == int(LongitudinalPersonality.aggressive)
    # Does not clobber Settings sync tracker ui_state.personality
    assert state.personality == LongitudinalPersonality.standard
    # Optimistic pending value prevents flicker before selfdriveState updates
    assert state.active_personality(now=10.05) == int(LongitudinalPersonality.aggressive)

    # Rapid tap within 250 ms debounce window is ignored
    assert state.cycle_personality(now=10.0 + PERSONALITY_TAP_DEBOUNCE_SEC * 0.5) is None
    assert params.put.call_count == 1

    # Tap after debounce cycles Aggressive (0) -> Relaxed (2)
    t2 = 10.0 + PERSONALITY_TAP_DEBOUNCE_SEC + 0.05
    assert state.cycle_personality(now=t2) == int(LongitudinalPersonality.relaxed)
    assert params.put.call_args_list[-1] == mock.call("LongitudinalPersonality", int(LongitudinalPersonality.relaxed))

    # Tap after debounce cycles Relaxed (2) -> Standard (1)
    t3 = t2 + PERSONALITY_TAP_DEBOUNCE_SEC + 0.05
    assert state.cycle_personality(now=t3) == int(LongitudinalPersonality.standard)

    # Once selfdriveState catches up or pending timeout expires, live value is used
    sm["selfdriveState"].personality = SimpleNamespace(raw=int(LongitudinalPersonality.relaxed))
    assert state.active_personality(now=t3 + PERSONALITY_PENDING_TIMEOUT_SEC + 0.01) == int(LongitudinalPersonality.relaxed)

  def test_cycle_personality_disabled_without_longitudinal_control(self) -> None:
    state, _, params = _make_ui_state(has_long=False)
    assert state.cycle_personality(now=10.0) is None
    params.put.assert_not_called()


class TestTiciHudPersonality(OpenpilotTestCase):
  def _make_hud(self) -> tici_hud_mod.HudRenderer:
    fake_texture = SimpleNamespace(width=80, height=80)
    with (
      mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.gui_app.font", return_value=mock.MagicMock()),
      mock.patch("openpilot.selfdrive.ui.onroad.hud_renderer.gui_app.texture", return_value=fake_texture),
    ):
      return tici_hud_mod.HudRenderer()

  def test_badge_visibility_and_full_screen_alert_suppression(self) -> None:
    hud = self._make_hud()
    state, _, _ = _make_ui_state(has_long=True, ss_personality=int(LongitudinalPersonality.standard))
    content_rect = rl.Rectangle(30, 30, 2100, 1020)

    drawn_texts: list[str] = []
    with (
      mock.patch.object(tici_hud_mod, "ui_state", state),
      mock.patch.object(tici_hud_mod, "measure_text_cached", side_effect=_fake_measure_text),
      mock.patch.object(tici_hud_mod, "get_alert", return_value=None),
      mock.patch.object(rl, "get_time", return_value=20.0),
      mock.patch.object(rl, "draw_rectangle_gradient_v"),
      mock.patch.object(rl, "draw_rectangle_rounded"),
      mock.patch.object(rl, "draw_rectangle_rounded_lines_ex"),
      mock.patch.object(rl, "draw_circle"),
      mock.patch.object(rl, "draw_ring"),
      mock.patch.object(rl, "draw_texture_v"),
      mock.patch.object(rl, "draw_text_ex", side_effect=lambda _f, text, *_a: drawn_texts.append(text)),
    ):
      hud._update_state()
      hud._render(content_rect)
      assert "Standard" in drawn_texts
      assert "Personality" in drawn_texts
      assert hud.personality_rect is not None
      # Badge sits in the top-right header area opposite MAX/readiness
      assert hud.personality_rect.x > content_rect.x + content_rect.width * 0.7

      # Hide badge and disable touch when full-screen alert is active
      full_alert = SimpleNamespace(size=AlertSize.full)
      with mock.patch.object(tici_hud_mod, "get_alert", return_value=full_alert):
        drawn_texts.clear()
        hud._render(content_rect)
        assert "Standard" not in drawn_texts
        assert hud.personality_rect is None

      # Hide badge when has_longitudinal_control is False
      state.has_longitudinal_control = False
      drawn_texts.clear()
      hud._render(content_rect)
      assert "Standard" not in drawn_texts
      assert hud.personality_rect is None

  def test_augmented_road_view_intercepts_badge_tap_and_preserves_outside_taps(self) -> None:
    hud = self._make_hud()
    state, _, params = _make_ui_state(has_long=True, ss_personality=int(LongitudinalPersonality.standard))
    content_rect = rl.Rectangle(30, 30, 2100, 1020)

    view = object.__new__(tici_arv_mod.AugmentedRoadView)
    view._hud_renderer = hud
    sidebar_toggle = mock.MagicMock()
    view._click_callback = sidebar_toggle

    now = 50.0
    with (
      mock.patch.object(tici_hud_mod, "ui_state", state),
      mock.patch.object(tici_hud_mod, "measure_text_cached", side_effect=_fake_measure_text),
      mock.patch.object(tici_hud_mod, "get_alert", return_value=None),
      mock.patch("openpilot.selfdrive.ui.ui_state.time.monotonic", side_effect=lambda: now),
      mock.patch.object(rl, "get_time", side_effect=lambda: now),
      mock.patch.object(rl, "draw_rectangle_gradient_v"),
      mock.patch.object(rl, "draw_rectangle_rounded"),
      mock.patch.object(rl, "draw_rectangle_rounded_lines_ex"),
      mock.patch.object(rl, "draw_circle"),
      mock.patch.object(rl, "draw_ring"),
      mock.patch.object(rl, "draw_texture_v"),
      mock.patch.object(rl, "draw_text_ex"),
    ):
      hud._update_state()
      hud._render(content_rect)
      rect = hud.personality_rect
      assert rect is not None

      # Tap inside badge cycles personality, starts 2.5s confirmation, and does NOT toggle sidebar
      inside = MousePos(rect.x + rect.width / 2, rect.y + rect.height / 2)
      view._handle_mouse_press(inside)
      sidebar_toggle.assert_not_called()
      params.put.assert_called_once_with("LongitudinalPersonality", int(LongitudinalPersonality.aggressive))
      assert hud._personality_confirm_weight() == 1.0

      # Second tap within 250 ms is debounced AND still consumed (no sidebar toggle)
      now += 0.1
      view._handle_mouse_press(inside)
      sidebar_toggle.assert_not_called()
      assert params.put.call_count == 1

      # Tap outside badge toggles sidebar as before
      outside = MousePos(content_rect.x + content_rect.width / 2, content_rect.y + content_rect.height / 2)
      view._handle_mouse_press(outside)
      sidebar_toggle.assert_called_once()


class TestMiciLongIndicatorPersonality(OpenpilotTestCase):
  def _make_mici_widgets(self) -> tuple[mici_long_mod.LongIndicator, mici_hud_mod.HudRenderer]:
    fake_tex = SimpleNamespace(width=40, height=30)
    with (
      mock.patch("openpilot.selfdrive.ui.mici.onroad.long_indicator.gui_app.texture", return_value=fake_tex),
      mock.patch("openpilot.selfdrive.ui.mici.onroad.hud_renderer.gui_app.font", return_value=mock.MagicMock()),
      mock.patch("openpilot.selfdrive.ui.mici.onroad.hud_renderer.gui_app.texture", return_value=fake_tex),
      mock.patch("openpilot.selfdrive.ui.mici.onroad.hud_renderer.glow_highlight_texture", return_value=fake_tex),
      mock.patch("openpilot.selfdrive.ui.mici.onroad.hud_renderer.TorqueBar", return_value=mock.MagicMock()),
    ):
      hud = mici_hud_mod.HudRenderer()
      indicator = mici_long_mod.LongIndicator(on_personality_changed=hud.show_personality)
      return indicator, hud

  def test_mici_long_indicator_tap_cycles_shows_overlay_and_blocks_home_scroll(self) -> None:
    indicator, hud = self._make_mici_widgets()
    state, _, params = _make_ui_state(has_long=True, ss_personality=int(LongitudinalPersonality.standard))

    view = object.__new__(mici_arv_mod.AugmentedRoadView)
    view._long_indicator = indicator
    view._hud_renderer = hud
    view._bookmark_icon = mock.MagicMock()
    view._bookmark_icon.interacting.return_value = False
    view._bookmark_icon.is_swiping_left.return_value = False
    view._click_delay = None
    view._click_release_time = None
    home_scroll = mock.MagicMock()
    view._click_callback = home_scroll

    left_rect = rl.Rectangle(0, 0, 72, 240)
    tap_pos = MousePos(36, 130)
    now = 30.0

    with (
      mock.patch.object(mici_long_mod, "ui_state", state),
      mock.patch.object(mici_hud_mod, "ui_state", state),
      mock.patch("openpilot.selfdrive.ui.ui_state.time.monotonic", side_effect=lambda: now),
      mock.patch.object(rl, "get_time", side_effect=lambda: now),
      mock.patch.object(rl, "draw_texture_ex"),
    ):
      indicator.set_should_draw(True)
      indicator.set_tap_enabled(True)

      # Frame 1: press inside LongIndicator hit band
      with mock.patch.object(GuiApplication, "mouse_events", new_callable=mock.PropertyMock, return_value=[MouseEvent(tap_pos, 0, True, False, True, now)]):
        indicator.render(left_rect)
      # Frame 2: release inside LongIndicator hit band
      with mock.patch.object(GuiApplication, "mouse_events", new_callable=mock.PropertyMock, return_value=[MouseEvent(tap_pos, 0, False, True, False, now)]):
        indicator.render(left_rect)

      # AugmentedRoadView handles release: must consume tap and NOT scroll to home
      view._handle_mouse_release(tap_pos)
      home_scroll.assert_not_called()
      params.put.assert_called_once_with("LongitudinalPersonality", int(LongitudinalPersonality.aggressive))
      assert hud._show_personality is True
      assert hud._personality == "aggressive"

      # Next HUD update does not overwrite optimistic personality while selfdrived syncs
      now += 0.05
      hud._update_state()
      assert hud._personality == "aggressive"

      # Tapping outside LongIndicator still scrolls to home
      outside = MousePos(300, 120)
      view._handle_mouse_release(outside)
      home_scroll.assert_called_once()

  def test_mici_long_indicator_disabled_when_hidden_or_without_long_control(self) -> None:
    indicator, hud = self._make_mici_widgets()
    state, _, params = _make_ui_state(has_long=True, ss_personality=int(LongitudinalPersonality.standard))
    left_rect = rl.Rectangle(0, 0, 72, 240)
    tap_pos = MousePos(36, 130)
    now = 40.0

    with (
      mock.patch.object(mici_long_mod, "ui_state", state),
      mock.patch("openpilot.selfdrive.ui.ui_state.time.monotonic", side_effect=lambda: now),
      mock.patch.object(rl, "get_time", side_effect=lambda: now),
      mock.patch.object(rl, "draw_texture_ex"),
    ):
      # Hidden behind navigation or alert -> tap disabled
      indicator.set_should_draw(False)
      indicator.set_tap_enabled(False)
      with mock.patch.object(GuiApplication, "mouse_events", new_callable=mock.PropertyMock, return_value=[MouseEvent(tap_pos, 0, True, False, True, now)]):
        indicator.render(left_rect)
      with mock.patch.object(GuiApplication, "mouse_events", new_callable=mock.PropertyMock, return_value=[MouseEvent(tap_pos, 0, False, True, False, now)]):
        indicator.render(left_rect)
      assert not indicator.consume_tap()
      params.put.assert_not_called()
      assert not hud._show_personality

      # Visible but has_longitudinal_control == False -> tap disabled
      state.has_longitudinal_control = False
      indicator.set_should_draw(True)
      indicator.set_tap_enabled(True)
      with mock.patch.object(GuiApplication, "mouse_events", new_callable=mock.PropertyMock, return_value=[MouseEvent(tap_pos, 0, True, False, True, now)]):
        indicator.render(left_rect)
      with mock.patch.object(GuiApplication, "mouse_events", new_callable=mock.PropertyMock, return_value=[MouseEvent(tap_pos, 0, False, True, False, now)]):
        indicator.render(left_rect)
      assert not indicator.consume_tap()
      params.put.assert_not_called()
