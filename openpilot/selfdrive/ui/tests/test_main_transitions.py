import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from openpilot.selfdrive.ui.layouts.main import MainLayout, MainState
from openpilot.selfdrive.ui.mici.layouts.main import MiciMainLayout, ONROAD_DELAY
from openpilot.selfdrive.ui.ui_state import Device


def _make_ui_state(
  *,
  started: bool = False,
  ignition: bool = False,
  is_body: bool = False,
  standstill: bool = False,
  car_state_received: bool = False,
) -> MagicMock:
  state = MagicMock()
  state.started = started
  state.ignition = ignition
  state.is_body = is_body
  state.sm = {"carState": SimpleNamespace(standstill=standstill)}
  state.received_since_started.side_effect = lambda service: car_state_received if service == "carState" else False
  return state


class TestDeviceInteraction(unittest.TestCase):
  def test_is_interacting_tracks_touch_timeout(self):
    now = 100.0
    fake_ui_state = _make_ui_state(ignition=True)
    fake_gui_app = MagicMock()
    fake_gui_app.target_fps = 60
    fake_gui_app.big_ui.return_value = False
    fake_gui_app.mouse_events = []

    with (
      patch("openpilot.selfdrive.ui.ui_state.gui_app", fake_gui_app),
      patch("openpilot.selfdrive.ui.ui_state.ui_state", fake_ui_state),
      patch("openpilot.selfdrive.ui.ui_state.HARDWARE"),
      patch("openpilot.selfdrive.ui.ui_state.time.monotonic", side_effect=lambda: now),
    ):
      dev = Device()
      assert not dev.is_interacting

      timeout_cb = MagicMock()
      dev.add_interactive_timeout_callback(timeout_cb)

      # Touch resets the 5s mici ignition timeout
      fake_gui_app.mouse_events = [SimpleNamespace(left_down=True)]
      dev._update_wakefulness()
      assert dev.is_interacting
      timeout_cb.assert_not_called()

      # Still interacting at exactly 5s
      fake_gui_app.mouse_events = []
      now = 105.0
      dev._update_wakefulness()
      assert dev.is_interacting
      timeout_cb.assert_not_called()

      # Expires past 5s and fires timeout callback once
      now = 105.1
      dev._update_wakefulness()
      assert not dev.is_interacting
      timeout_cb.assert_called_once()

      # Big UI uses 10s ignition timeout
      fake_gui_app.big_ui.return_value = True
      fake_gui_app.mouse_events = [SimpleNamespace(left_down=True)]
      dev._update_wakefulness()
      assert dev.is_interacting

      fake_gui_app.mouse_events = []
      now = 115.0
      dev._update_wakefulness()
      assert dev.is_interacting

      now = 115.2
      dev._update_wakefulness()
      assert not dev.is_interacting
      assert timeout_cb.call_count == 2


class TestMiciMainLayoutTransitions(unittest.TestCase):
  def _build_layout(self, mock_gui_app: MagicMock, mock_ui_state: MagicMock, mock_device: MagicMock) -> MiciMainLayout:
    mock_gui_app.width = 536
    mock_gui_app.height = 240
    mock_gui_app.widget_in_stack.return_value = False

    onboarding = MagicMock()
    onboarding.completed = True

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.main.messaging.PubMaster"),
      patch("openpilot.selfdrive.ui.mici.layouts.main.MiciHomeLayout", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.layouts.main.MiciOffroadAlerts", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.layouts.main.SettingsLayout", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.layouts.main.AugmentedRoadView", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.layouts.main.BodyLayout", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.layouts.main.OnboardingWindow", return_value=onboarding),
      patch("openpilot.selfdrive.ui.mici.layouts.main.gui_app", mock_gui_app),
      patch("openpilot.selfdrive.ui.mici.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.main.device", mock_device),
    ):
      return MiciMainLayout()

  def test_ignition_in_settings_at_standstill_keeps_settings_open(self):
    mock_gui_app = MagicMock()
    mock_ui_state = _make_ui_state(started=False, standstill=True, car_state_received=True)
    mock_device = MagicMock(is_interacting=False)
    layout = self._build_layout(mock_gui_app, mock_ui_state, mock_device)
    mock_gui_app.get_active_widget.return_value = layout._settings_layout

    now = 10.0
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.main.gui_app", mock_gui_app),
      patch("openpilot.selfdrive.ui.mici.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.main.device", mock_device),
      patch("openpilot.selfdrive.ui.mici.layouts.main.rl.get_time", side_effect=lambda: now),
    ):
      mock_ui_state.started = True
      layout._handle_transitions()

      now += ONROAD_DELAY + 0.1
      layout._handle_transitions()
      mock_gui_app.pop_widgets_to.assert_not_called()

  def test_ignition_in_settings_before_first_car_state_keeps_settings_open(self):
    mock_gui_app = MagicMock()
    # Cap'n Proto defaults CS.standstill to False before carState arrives
    mock_ui_state = _make_ui_state(started=False, standstill=False, car_state_received=False)
    mock_device = MagicMock(is_interacting=False)
    layout = self._build_layout(mock_gui_app, mock_ui_state, mock_device)
    mock_gui_app.get_active_widget.return_value = layout._settings_layout

    now = 10.0
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.main.gui_app", mock_gui_app),
      patch("openpilot.selfdrive.ui.mici.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.main.device", mock_device),
      patch("openpilot.selfdrive.ui.mici.layouts.main.rl.get_time", side_effect=lambda: now),
    ):
      mock_ui_state.started = True
      layout._handle_transitions()

      now += ONROAD_DELAY + 0.1
      layout._handle_transitions()
      layout._on_interactive_timeout()
      mock_gui_app.pop_widgets_to.assert_not_called()

  def test_ignition_on_home_at_standstill_still_transitions_to_onroad(self):
    mock_gui_app = MagicMock()
    mock_ui_state = _make_ui_state(started=False, standstill=True, car_state_received=True)
    mock_device = MagicMock(is_interacting=True)
    layout = self._build_layout(mock_gui_app, mock_ui_state, mock_device)
    mock_gui_app.get_active_widget.return_value = layout

    now = 10.0
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.main.gui_app", mock_gui_app),
      patch("openpilot.selfdrive.ui.mici.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.main.device", mock_device),
      patch("openpilot.selfdrive.ui.mici.layouts.main.rl.get_time", side_effect=lambda: now),
    ):
      mock_ui_state.started = True
      layout._handle_transitions()

      now += ONROAD_DELAY + 0.1
      layout._handle_transitions()
      mock_gui_app.pop_widgets_to.assert_called_once()
      assert mock_gui_app.pop_widgets_to.call_args.args[0] is layout

  def test_ignition_in_settings_while_moving_defers_during_active_touch(self):
    mock_gui_app = MagicMock()
    mock_ui_state = _make_ui_state(started=False, standstill=False, car_state_received=True)
    mock_device = MagicMock(is_interacting=True)
    layout = self._build_layout(mock_gui_app, mock_ui_state, mock_device)
    mock_gui_app.get_active_widget.return_value = layout._settings_layout

    now = 10.0
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.main.gui_app", mock_gui_app),
      patch("openpilot.selfdrive.ui.mici.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.main.device", mock_device),
      patch("openpilot.selfdrive.ui.mici.layouts.main.rl.get_time", side_effect=lambda: now),
    ):
      mock_ui_state.started = True
      layout._handle_transitions()

      now += ONROAD_DELAY + 0.1
      layout._handle_transitions()
      mock_gui_app.pop_widgets_to.assert_not_called()

      mock_device.is_interacting = False
      layout._on_interactive_timeout()
      mock_gui_app.pop_widgets_to.assert_called_once()
      assert mock_gui_app.pop_widgets_to.call_args.args[0] is layout

  def test_standstill_exit_defers_during_active_touch_then_returns_on_idle(self):
    mock_gui_app = MagicMock()
    mock_ui_state = _make_ui_state(started=True, standstill=True, car_state_received=True)
    mock_device = MagicMock(is_interacting=True)
    layout = self._build_layout(mock_gui_app, mock_ui_state, mock_device)
    layout._prev_onroad = True
    mock_gui_app.get_active_widget.return_value = layout._settings_layout

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.main.gui_app", mock_gui_app),
      patch("openpilot.selfdrive.ui.mici.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.main.device", mock_device),
    ):
      # Seed _prev_standstill = True
      layout._handle_transitions()
      assert layout._prev_standstill

      # Car begins moving while user is touching the screen -> deferred
      mock_ui_state.sm["carState"].standstill = False
      layout._handle_transitions()
      mock_gui_app.pop_widgets_to.assert_not_called()

      # Idle timeout fires after user stops interacting -> returns to onroad
      mock_device.is_interacting = False
      layout._on_interactive_timeout()
      mock_gui_app.pop_widgets_to.assert_called_once()
      assert mock_gui_app.pop_widgets_to.call_args.args[0] is layout

  def test_standstill_exit_without_touch_pops_immediately(self):
    mock_gui_app = MagicMock()
    mock_ui_state = _make_ui_state(started=True, standstill=True, car_state_received=True)
    mock_device = MagicMock(is_interacting=False)
    layout = self._build_layout(mock_gui_app, mock_ui_state, mock_device)
    layout._prev_onroad = True
    mock_gui_app.get_active_widget.return_value = layout._settings_layout

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.main.gui_app", mock_gui_app),
      patch("openpilot.selfdrive.ui.mici.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.main.device", mock_device),
    ):
      layout._handle_transitions()
      mock_ui_state.sm["carState"].standstill = False
      layout._handle_transitions()
      mock_gui_app.pop_widgets_to.assert_called_once()

  def test_onboarding_and_offroad_timeout_unchanged(self):
    mock_gui_app = MagicMock()
    mock_ui_state = _make_ui_state(started=False, standstill=False, car_state_received=True)
    mock_device = MagicMock(is_interacting=False)
    layout = self._build_layout(mock_gui_app, mock_ui_state, mock_device)

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.main.gui_app", mock_gui_app),
      patch("openpilot.selfdrive.ui.mici.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.main.device", mock_device),
    ):
      # Onboarding blocks timeout pop
      mock_gui_app.widget_in_stack.return_value = True
      layout._on_interactive_timeout()
      mock_gui_app.pop_widgets_to.assert_not_called()

      # Offroad timeout pops instantly when not onboarding
      mock_gui_app.widget_in_stack.return_value = False
      layout._on_interactive_timeout()
      mock_gui_app.pop_widgets_to.assert_called_once_with(layout, instant=True)


class TestMainLayoutTransitions(unittest.TestCase):
  def _build_layout(self, mock_gui_app: MagicMock, mock_ui_state: MagicMock, mock_device: MagicMock) -> MainLayout:
    onboarding = MagicMock()
    onboarding.completed = True

    with (
      patch("openpilot.selfdrive.ui.layouts.main.messaging.PubMaster"),
      patch("openpilot.selfdrive.ui.layouts.main.Sidebar", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.main.HomeLayout", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.main.BodyLayout", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.main.SettingsLayout", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.main.AugmentedRoadView", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.main.OnboardingWindow", return_value=onboarding),
      patch("openpilot.selfdrive.ui.layouts.main.gui_app", mock_gui_app),
      patch("openpilot.selfdrive.ui.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.layouts.main.device", mock_device),
    ):
      return MainLayout()

  def test_ignition_in_settings_at_standstill_stays_in_settings(self):
    mock_gui_app = MagicMock()
    mock_ui_state = _make_ui_state(started=False, standstill=True, car_state_received=True)
    mock_device = MagicMock(is_interacting=False)
    layout = self._build_layout(mock_gui_app, mock_ui_state, mock_device)
    layout._current_mode = MainState.SETTINGS

    with (
      patch("openpilot.selfdrive.ui.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.layouts.main.device", mock_device),
    ):
      mock_ui_state.started = True
      layout._handle_onroad_transition()
      assert layout._current_mode == MainState.SETTINGS

      # Idle timeout while still parked keeps settings open
      layout._on_interactive_timeout()
      assert layout._current_mode == MainState.SETTINGS

  def test_ignition_in_settings_before_first_car_state_stays_in_settings(self):
    mock_gui_app = MagicMock()
    mock_ui_state = _make_ui_state(started=False, standstill=False, car_state_received=False)
    mock_device = MagicMock(is_interacting=False)
    layout = self._build_layout(mock_gui_app, mock_ui_state, mock_device)
    layout._current_mode = MainState.SETTINGS

    with (
      patch("openpilot.selfdrive.ui.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.layouts.main.device", mock_device),
    ):
      mock_ui_state.started = True
      layout._handle_onroad_transition()
      assert layout._current_mode == MainState.SETTINGS

      layout._on_interactive_timeout()
      assert layout._current_mode == MainState.SETTINGS

  def test_ignition_on_home_switches_immediately_to_onroad(self):
    mock_gui_app = MagicMock()
    mock_ui_state = _make_ui_state(started=False, standstill=True, car_state_received=True)
    mock_device = MagicMock(is_interacting=True)
    layout = self._build_layout(mock_gui_app, mock_ui_state, mock_device)
    assert layout._current_mode == MainState.HOME

    with (
      patch("openpilot.selfdrive.ui.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.layouts.main.device", mock_device),
    ):
      mock_ui_state.started = True
      layout._handle_onroad_transition()
      assert layout._current_mode == MainState.ONROAD

  def test_ignition_in_settings_while_moving_defers_during_active_touch(self):
    mock_gui_app = MagicMock()
    mock_ui_state = _make_ui_state(started=False, standstill=False, car_state_received=True)
    mock_device = MagicMock(is_interacting=True)
    layout = self._build_layout(mock_gui_app, mock_ui_state, mock_device)
    layout._current_mode = MainState.SETTINGS

    with (
      patch("openpilot.selfdrive.ui.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.layouts.main.device", mock_device),
    ):
      mock_ui_state.started = True
      layout._handle_onroad_transition()
      assert layout._current_mode == MainState.SETTINGS

      mock_device.is_interacting = False
      layout._on_interactive_timeout()
      assert layout._current_mode == MainState.ONROAD

  def test_standstill_exit_defers_during_active_touch_then_returns_on_idle(self):
    mock_gui_app = MagicMock()
    mock_ui_state = _make_ui_state(started=True, standstill=True, car_state_received=True)
    mock_device = MagicMock(is_interacting=True)
    layout = self._build_layout(mock_gui_app, mock_ui_state, mock_device)
    layout._prev_onroad = True
    layout._current_mode = MainState.SETTINGS

    with (
      patch("openpilot.selfdrive.ui.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.layouts.main.device", mock_device),
    ):
      # Seed _prev_standstill = True
      layout._handle_onroad_transition()
      assert layout._current_mode == MainState.SETTINGS

      # Car moves while user is touching screen -> stay in settings
      mock_ui_state.sm["carState"].standstill = False
      layout._handle_onroad_transition()
      assert layout._current_mode == MainState.SETTINGS

      # Idle timeout fires while moving -> switch to onroad
      mock_device.is_interacting = False
      layout._on_interactive_timeout()
      assert layout._current_mode == MainState.ONROAD

  def test_standstill_exit_without_touch_switches_to_onroad(self):
    mock_gui_app = MagicMock()
    mock_ui_state = _make_ui_state(started=True, standstill=True, car_state_received=True)
    mock_device = MagicMock(is_interacting=False)
    layout = self._build_layout(mock_gui_app, mock_ui_state, mock_device)
    layout._prev_onroad = True
    layout._current_mode = MainState.SETTINGS

    with (
      patch("openpilot.selfdrive.ui.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.layouts.main.device", mock_device),
    ):
      layout._handle_onroad_transition()
      mock_ui_state.sm["carState"].standstill = False
      layout._handle_onroad_transition()
      assert layout._current_mode == MainState.ONROAD

  def test_body_mode_and_offroad_timeout_unchanged(self):
    mock_gui_app = MagicMock()
    mock_ui_state = _make_ui_state(started=False, ignition=True, is_body=True, standstill=True, car_state_received=True)
    mock_device = MagicMock(is_interacting=True)
    layout = self._build_layout(mock_gui_app, mock_ui_state, mock_device)
    layout._current_mode = MainState.SETTINGS

    with (
      patch("openpilot.selfdrive.ui.layouts.main.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.layouts.main.device", mock_device),
    ):
      mock_ui_state.started = True
      layout._handle_onroad_transition()
      assert layout._current_mode == MainState.HOME
      layout._sidebar.set_visible.assert_called_with(False)

      # Offroad interactive timeout still returns from settings to home
      mock_ui_state.is_body = False
      mock_ui_state.started = False
      layout._current_mode = MainState.SETTINGS
      layout._on_interactive_timeout()
      assert layout._current_mode == MainState.HOME
      layout._sidebar.set_visible.assert_called_with(True)
