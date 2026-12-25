"""How steering only (lateralOnly) ends when the driver monitoring locks out or the panda removes controls.

selfdrived and driver monitoring run for real, one step at a time, on synthetic messages.
Every test runs with stock cruise (pcmDisable in every step while the cruise is off) and with openpilot longitudinal.
"""
from types import SimpleNamespace
from unittest import mock

from opendbc.car.structs import car
from openpilot.cereal import log, messaging
from openpilot.common.realtime import DT_CTRL, DT_DMON
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.monitoring.policy import DriverMonitoring
from openpilot.selfdrive.monitoring.test_monitoring import msg_ATTENTIVE, msg_DISTRACTED, msg_NO_FACE_DETECTED
from openpilot.selfdrive.selfdrived.engagement import is_steering_engaged
from openpilot.selfdrive.selfdrived.events import ET, EVENT_NAME, EVENTS, EventName
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.selfdrived.state import SOFT_DISABLE_TIME

State = log.SelfdriveState.OpenpilotState
SafetyModel = car.CarParams.SafetyModel
AlertLevel = log.DriverMonitoringState.AlertLevel
AudibleAlert = log.SelfdriveState.AudibleAlert
ButtonType = car.CarState.ButtonEvent.Type

SOFT_DISABLE_STEPS = int(SOFT_DISABLE_TIME / DT_CTRL)
STEPS_PER_DM_STEP = int(DT_DMON / DT_CTRL)
TAKE_CONTROL = "TAKE CONTROL IMMEDIATELY"


class Drive:
  def __init__(self, pcm: bool = True, always_on_dm: bool = False):
    CP = car.CarParams.new_message()
    CP.carFingerprint = "MOCK"
    CP.pcmCruise = pcm
    CP.openpilotLongitudinalControl = not pcm
    CP.safetyConfigs = [car.CarParams.SafetyConfig.new_message(safetyModel=SafetyModel.toyota)]

    sd = SelfdriveD(CP)
    sd.initialized = True
    sd.always_on_lateral = True
    sd.startup_event = None
    sd.startup_cruise_checked = True
    sd.sm.update = lambda *_: None  # ty: ignore[invalid-assignment]
    sd.sm.all_checks = lambda *_: True  # ty: ignore[invalid-assignment]
    sd.sm.all_alive = lambda *_: True  # ty: ignore[invalid-assignment]
    sd.sm.all_freq_ok = lambda *_: True  # ty: ignore[invalid-assignment]

    device_state = messaging.new_message('deviceState').deviceState
    device_state.freeSpacePercent = 50
    sd.sm.data['deviceState'] = device_state
    calibration = messaging.new_message('extrinsicsCalibration').extrinsicsCalibration
    calibration.calStatus = log.ExtrinsicsCalibration.Status.calibrated
    sd.sm.data['extrinsicsCalibration'] = calibration
    sd.sm.data['driverMonitoringState'] = messaging.new_message('driverMonitoringState').driverMonitoringState
    panda_states = messaging.new_message('pandaStates', 1).pandaStates
    panda_states[0].safetyModel = SafetyModel.toyota
    panda_states[0].controlsAllowed = True
    sd.sm.data['pandaStates'] = panda_states

    self.sd = sd
    self.dm = DriverMonitoring(always_on=always_on_dm)
    self.cruise_available = True
    self.cruise_enabled = False
    self.brake = False
    self.door_open = False
    self.buttons: list = []
    self.button_enable = False
    self.history: list[SimpleNamespace] = []

  @property
  def state(self):
    return self.sd.state_machine.state

  @property
  def panda(self):
    return self.sd.sm['pandaStates'][0]

  def set_dm(self, lockout: bool = False, always_on_lockout: bool = False, alert_level=AlertLevel.none):
    dm_state = messaging.new_message('driverMonitoringState').driverMonitoringState
    dm_state.lockout = lockout
    dm_state.alwaysOnLockout = always_on_lockout
    dm_state.alertLevel = alert_level
    self.sd.sm.data['driverMonitoringState'] = dm_state

  def step(self, n: int = 1) -> SimpleNamespace:
    for _ in range(n):
      cs = car.CarState.new_message()
      cs.canValid = True
      cs.gearShifter = car.CarState.GearShifter.drive
      cs.vEgo = 20.0
      cs.brakePressed = self.brake
      cs.cruiseState.available = self.cruise_available
      cs.cruiseState.enabled = self.cruise_enabled
      cs.doorOpen = self.door_open
      cs.buttonEnable, self.button_enable = self.button_enable, False
      cs.buttonEvents = [car.CarState.ButtonEvent.new_message(type=b, pressed=True) for b in self.buttons]
      self.buttons = []

      self.sd.sm.frame += 1
      for s in self.sd.sensor_packets:
        self.sd.sm.recv_frame[s] = self.sd.sm.frame
      with mock.patch.object(messaging, "recv_one", return_value=SimpleNamespace(carState=cs)):
        self.sd.step()

      alert = self.sd.AM.current_alert
      self.history.append(SimpleNamespace(
        state=self.sd.state_machine.state, enabled=self.sd.enabled, active=self.sd.active,
        text=alert.alert_text_1, text2=alert.alert_text_2, sound=alert.audible_alert,
        events=[EVENT_NAME[e] for e in self.sd.events.names],
      ))
    return self.history[-1]

  def drive_dm(self, driver_state, seconds: float, until=None) -> bool:
    for _ in range(int(seconds / DT_DMON)):
      engaged = is_steering_engaged(self.sd.enabled, self.sd.active, self.state)
      self.dm._update_states(driver_state, [0, 0, 0], 20, engaged, False)
      self.dm._update_events(False, engaged, False, False)
      self.sd.sm.data['driverMonitoringState'] = self.dm.get_state_packet().driverMonitoringState
      for _ in range(STEPS_PER_DM_STEP):
        self.step()
        if until is not None and until():
          return True
    return False

  def engage(self):
    # stock cruise engages on the cruise rising edge, openpilot longitudinal on the button
    if self.sd.CP.pcmCruise:
      self.cruise_enabled = True
    else:
      self.button_enable = True
    self.step()

  def press_brake(self, steps: int = 1):
    self.brake, self.cruise_enabled = True, False
    self.step(steps)
    self.brake = False

  def enter_steering_only(self):
    self.engage()
    assert self.state == State.enabled
    self.press_brake()
    assert self.state == State.lateralOnly
    # long enough for the brake to be over
    self.step(200)


class TestSteeringOnlyExit(OpenpilotTestCase):
  PCM = True

  def setUp(self):
    super().setUp()
    # test_alertmanager changes the duration of the shared alert objects, restore the one checked here
    patcher = mock.patch.object(EVENTS[EventName.controlsMismatch][ET.IMMEDIATE_DISABLE], "duration", int(4. / DT_CTRL))
    patcher.start()
    self.addCleanup(patcher.stop)

  def drive(self, **kwargs) -> Drive:
    return Drive(pcm=self.PCM, **kwargs)

  def assert_audible_and_visible(self, steps):
    for i, s in enumerate(steps):
      assert s.text and s.sound != AudibleAlert.none, (i, s)

  def assert_ramp_down(self, drive: Drive, start: int):
    """From history[start]: softDisabling with a warning, then disabled with the warning still there."""
    drive.step(SOFT_DISABLE_STEPS + 100)
    states = [s.state for s in drive.history[start:]]
    ramp = states.index(State.disabled)
    assert abs(ramp - SOFT_DISABLE_STEPS) <= 2, ramp
    assert states[:ramp] == [State.softDisabling] * ramp
    assert states[ramp:] == [State.disabled] * (len(states) - ramp)

    ramp_steps = drive.history[start:start + ramp]
    assert all((s.enabled, s.active) == (False, True) for s in ramp_steps)
    self.assert_audible_and_visible(ramp_steps)
    after = drive.history[start + ramp:start + ramp + 100]
    self.assert_audible_and_visible(after)
    assert all(s.text == TAKE_CONTROL for s in after)

  def test_first_ignored_red_alert(self):
    for driver_state in (msg_DISTRACTED, msg_NO_FACE_DETECTED):
      with self.subTest(face=driver_state is msg_DISTRACTED):
        self.setUp()
        drive = self.drive()
        drive.enter_steering_only()
        assert drive.drive_dm(driver_state, 90, until=lambda d=drive: d.sd.sm['driverMonitoringState'].lockout)
        self.assert_ramp_down(drive, len(drive.history) - 1)

  def test_second_red_alert(self):
    drive = self.drive()
    drive.enter_steering_only()
    assert drive.drive_dm(msg_DISTRACTED, 30, until=lambda: drive.sd.sm['driverMonitoringState'].alertLevel == AlertLevel.three)
    drive.drive_dm(msg_DISTRACTED, 2)
    drive.cruise_available = False
    drive.drive_dm(msg_DISTRACTED, 1)
    assert drive.state == State.disabled

    drive.cruise_available = True
    drive.enter_steering_only()
    assert not drive.sd.sm['driverMonitoringState'].lockout
    assert drive.drive_dm(msg_DISTRACTED, 30, until=lambda: drive.sd.sm['driverMonitoringState'].lockout)
    assert drive.sd.sm['driverMonitoringState'].alert3Count == 2
    self.assert_ramp_down(drive, len(drive.history) - 1)

  def test_lockout_without_red_alert(self):
    # sleep lockout and always-on monitoring lock out before (or without) the red alert
    for dm in ({'lockout': True}, {'always_on_lockout': True, 'alert_level': AlertLevel.two}):
      with self.subTest(dm=dm):
        self.setUp()
        drive = self.drive()
        drive.enter_steering_only()
        drive.set_dm(**dm)
        start = len(drive.history)
        first = drive.step()
        assert (first.state, first.text, first.text2) == (State.softDisabling, TAKE_CONTROL, "Too Distracted")
        assert first.sound == AudibleAlert.warningSoft
        self.assert_ramp_down(drive, start)

  def test_started_ramp_always_ends_disabled(self):
    drive = self.drive()
    drive.enter_steering_only()
    drive.set_dm(always_on_lockout=True)
    start = len(drive.history)
    drive.step(50)
    # the driver looks back and the always-on lockout clears
    drive.set_dm()
    self.assert_ramp_down(drive, start)

    # and a brake after it cleared must not bring steering back
    drive = self.drive()
    drive.enter_steering_only()
    drive.set_dm(always_on_lockout=True)
    drive.step(50)
    drive.set_dm()
    drive.press_brake()
    assert drive.state == State.disabled
    assert drive.step(100).state == State.disabled

  def test_held_brake_does_not_hide_the_lockout_warning(self):
    drive = self.drive()
    drive.enter_steering_only()
    drive.brake = True
    assert drive.step(100).state == State.lateralOnly
    drive.set_dm(lockout=True)
    self.assert_ramp_down(drive, len(drive.history))

  def test_ordinary_soft_disable_ramps_down(self):
    drive = self.drive()
    drive.enter_steering_only()
    drive.door_open = True
    self.assert_ramp_down_from_door(drive, len(drive.history))

  def assert_ramp_down_from_door(self, drive: Drive, start: int):
    drive.step(SOFT_DISABLE_STEPS + 100)
    states = [s.state for s in drive.history[start:]]
    ramp = states.index(State.disabled)
    assert abs(ramp - SOFT_DISABLE_STEPS) <= 2, ramp
    assert states[:ramp] == [State.softDisabling] * ramp
    self.assert_audible_and_visible(drive.history[start:start + ramp])

  def test_ordinary_soft_disable_that_clears_keeps_steering(self):
    drive = self.drive()
    drive.enter_steering_only()
    drive.door_open = True
    assert drive.step(100).state == State.softDisabling
    drive.door_open = False
    s = drive.step(100)
    assert (s.state, s.enabled, s.active) == (State.lateralOnly, False, False)

  def test_panda_removes_controls_long_after_a_brake(self):
    drive = self.drive()
    drive.enter_steering_only()
    drive.press_brake()
    drive.step(300)
    self.assert_immediate_panda_warning(drive)

  def test_reengagement_denied(self):
    drive = self.drive()
    drive.enter_steering_only()
    drive.set_dm(lockout=True)
    drive.step(50)
    drive.engage()  # SET pressed during the warning
    assert (drive.state, drive.sd.enabled) == (State.softDisabling, False)
    drive.step(SOFT_DISABLE_STEPS)
    assert drive.state == State.disabled

    drive.cruise_enabled = False
    drive.step(500)
    drive.engage()
    s = drive.history[-1]
    assert (s.state, s.enabled, s.active, s.text2) == (State.disabled, False, False, "Too Distracted")
    drive.press_brake()
    assert drive.step(100).state == State.disabled

  def assert_immediate_panda_warning(self, drive: Drive):
    drive.panda.controlsAllowed = False
    s = drive.step()
    assert (s.state, s.active) == (State.disabled, False)
    assert (s.text, s.text2) == (TAKE_CONTROL, "Controls Mismatch")
    assert s.sound == AudibleAlert.warningImmediateSystem
    after = drive.step(200)
    assert after.state == State.disabled
    self.assert_audible_and_visible(drive.history[-200:])

  def test_panda_removes_controls(self):
    drive = self.drive()
    drive.enter_steering_only()
    self.assert_immediate_panda_warning(drive)

  def test_panda_removes_controls_during_ramp(self):
    drive = self.drive()
    drive.enter_steering_only()
    drive.set_dm(lockout=True)
    drive.step(50)
    self.assert_immediate_panda_warning(drive)

  def test_panda_removes_controls_during_ramp_with_brake(self):
    # a brake held since before the lockout, or tapped right before it, must not delay the exit
    for held in (True, False):
      with self.subTest(held=held):
        drive = self.drive()
        drive.enter_steering_only()
        drive.press_brake(50 if held else 1)
        drive.brake = held
        drive.set_dm(lockout=True)
        drive.step(10)
        assert drive.state == State.softDisabling
        drive.panda.controlsAllowed = False
        assert drive.step().state == State.disabled
        assert drive.step(100).state == State.disabled

  def test_panda_removes_controls_after_brake_in_steering_only(self):
    # pandaStates is slower than carState: the panda answers the brake a few steps later
    drive = self.drive()
    drive.enter_steering_only()
    drive.press_brake(20)
    assert drive.state == State.lateralOnly
    start = len(drive.history)
    drive.panda.controlsAllowed = False
    drive.step(10)
    assert drive.state == State.disabled
    assert AudibleAlert.disengage in [s.sound for s in drive.history[start:]]
    assert TAKE_CONTROL not in [s.text for s in drive.history[start:]]

  # *** unchanged behavior ***

  def assert_plain_disengage(self, drive: Drive, start: int):
    assert drive.state == State.disabled
    steps = drive.history[start:]
    assert AudibleAlert.disengage in [s.sound for s in steps]
    assert TAKE_CONTROL not in [s.text for s in steps]

  def test_cruise_off_is_a_plain_disengage(self):
    # the panda may drop in the same step or later
    for panda_first in (True, False):
      with self.subTest(panda_first=panda_first):
        drive = self.drive()
        drive.enter_steering_only()
        start = len(drive.history)
        drive.cruise_available = False
        drive.panda.controlsAllowed = not panda_first
        drive.step(10)
        drive.panda.controlsAllowed = False
        drive.step(10)
        self.assert_plain_disengage(drive, start)

  def test_brake_that_removes_controls_is_a_plain_disengage(self):
    # stock panda safety: the brake also clears controlsAllowed
    drive = self.drive()
    drive.engage()
    start = len(drive.history)
    drive.brake, drive.cruise_enabled = True, False
    drive.step(10)
    drive.panda.controlsAllowed = False
    drive.step(100)
    self.assert_plain_disengage(drive, start)

  def test_brake_or_cancel_during_ramp(self):
    # a new action of the driver ends the warning at once, as before
    lockouts = ({'lockout': True}, {'always_on_lockout': True, 'alert_level': AlertLevel.two})
    for action, dm in [(a, dm) for a in ('brake', 'cancel') for dm in lockouts]:
      with self.subTest(action=action, dm=dm):
        self.setUp()
        drive = self.drive()
        drive.enter_steering_only()
        drive.set_dm(**dm)
        drive.step(50)
        start = len(drive.history)
        if action == 'brake':
          drive.press_brake()
        else:
          drive.buttons = [ButtonType.cancel]
          drive.step()
        assert drive.state == State.disabled
        drive.step(10)
        assert AudibleAlert.disengage in [s.sound for s in drive.history[start:]]

  def test_full_engagement_unchanged(self):
    drive = self.drive()
    drive.engage()
    drive.set_dm(lockout=True)
    drive.step(500)
    assert all((s.state, s.enabled) == (State.enabled, True) for s in drive.history)
    assert not any('steeringOnlyDriverLockout' in s.events for s in drive.history)

    # the panda dropping controls still goes through the 2 s mismatch counter
    drive.set_dm()
    drive.panda.controlsAllowed = False
    assert drive.step(150).state == State.enabled
    assert drive.step(60).state == State.disabled
    assert drive.history[-1].text2 == "Controls Mismatch"

  def test_monitoring_recovers_as_before(self):
    drive = self.drive()
    drive.enter_steering_only()
    assert drive.drive_dm(msg_DISTRACTED, 30, until=lambda: drive.sd.sm['driverMonitoringState'].alertLevel == AlertLevel.two)
    drive.drive_dm(msg_ATTENTIVE, 10)
    assert drive.state == State.lateralOnly
    assert drive.sd.sm['driverMonitoringState'].alertLevel == AlertLevel.none


class TestSteeringOnlyExitOpenpilotLongitudinal(TestSteeringOnlyExit):
  PCM = False
