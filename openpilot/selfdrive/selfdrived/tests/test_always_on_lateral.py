import tempfile
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

from opendbc.car.structs import car
from openpilot.cereal import log, messaging
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.controls.controlsd import Controls
from openpilot.selfdrive.monitoring.policy import DriverMonitoring
from openpilot.selfdrive.selfdrived.events import ET, Events, EventName
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.selfdrived.state import SOFT_DISABLE_TIME, StateMachine
from openpilot.selfdrive.ui.soundd import SELFDRIVE_STATE_TIMEOUT, check_selfdrive_timeout_alert
from openpilot.common.realtime import DT_CTRL

State = log.SelfdriveState.OpenpilotState
SafetyModel = car.CarParams.SafetyModel
LaneChangeState = log.LaneChangeState


def _make_selfdrived_stub(*, always_on_lateral: bool = True, controls_allowed: bool = True, dm_lockout: bool = False) -> SelfdriveD:
  sd = object.__new__(SelfdriveD)
  sd.CP = car.CarParams.new_message()
  sd.CP.notCar = False
  sd.always_on_lateral = always_on_lateral
  sd.events = Events()
  sd.state_machine = StateMachine()
  sd.enabled = False
  sd.active = False
  sd.mismatch_counter = 0

  panda_state = SimpleNamespace(safetyModel=SafetyModel.toyota, controlsAllowed=controls_allowed)
  dm_state = SimpleNamespace(lockout=dm_lockout, alwaysOnLockout=False)
  sd.sm = cast(Any, {
    "pandaStates": [panda_state],
    "driverMonitoringState": dm_state,
  })
  return sd


def _make_controls_stub(*, min_steer_speed: float = 5.0, steer_at_standstill: bool = False, op_long: bool = True, pcm_cruise: bool = False) -> Controls:
  ctrl = object.__new__(Controls)
  ctrl.CP = car.CarParams.new_message()
  ctrl.CP.minSteerSpeed = min_steer_speed
  ctrl.CP.steerAtStandstill = steer_at_standstill
  ctrl.CP.openpilotLongitudinalControl = op_long
  ctrl.CP.pcmCruise = pcm_cruise
  ctrl.CP.steerControlType = car.CarParams.SteerControlType.torque
  ctrl.CP.lateralTuning.init('torque')

  ctrl.steer_limited_by_safety = False
  ctrl.curvature = 0.0
  ctrl.desired_curvature = 0.0
  ctrl.calibrated_pose = None
  ctrl.CI = mock.MagicMock()
  ctrl.CI.get_pid_accel_limits.return_value = (-3.5, 2.0)
  ctrl.VM = mock.MagicMock()
  ctrl.VM.calc_curvature.return_value = 0.0
  ctrl.LoC = mock.MagicMock()
  ctrl.LoC.long_control_state = car.CarControl.Actuators.LongControlState.off
  ctrl.LoC.update.return_value = 0.0
  ctrl.LoC.pid = SimpleNamespace(p=0.0, i=0.0, f=0.0)
  ctrl.LaC = mock.MagicMock()
  ctrl.LaC.update.return_value = (0.25, 0.0, log.ControlsState.LateralTorqueState.new_message())
  ctrl.pm = mock.MagicMock()
  return ctrl


class _FakeControlsSM(dict):
  def __init__(self, data: dict):
    super().__init__(data)
    self.valid = {'lateralManeuverPlan': False, 'driverAssistance': False}
    self.logMonoTime = {'longitudinalPlan': 0, 'modelV2': 0}

  def all_checks(self, _services=None) -> bool:
    return False


def _make_controls_sm(
  *,
  state=State.lateralOnly,
  enabled: bool = False,
  active: bool = False,
  v_ego: float = 15.0,
  standstill: bool = False,
  steering_pressed: bool = False,
  left_blinker: bool = False,
  right_blinker: bool = False,
  lane_change_state=LaneChangeState.off,
  cruise_enabled: bool = True,
) -> Any:
  return _FakeControlsSM({
    'carState': SimpleNamespace(
      vEgo=v_ego,
      vCruise=80.0,
      vCruiseCluster=80.0,
      standstill=standstill,
      steeringAngleDeg=0.0,
      steeringPressed=steering_pressed,
      leftBlinker=left_blinker,
      rightBlinker=right_blinker,
      steerFaultTemporary=False,
      steerFaultPermanent=False,
      canValid=True,
      cruiseState=SimpleNamespace(enabled=cruise_enabled, standstill=standstill),
    ),
    'vehicleParameters': SimpleNamespace(stiffnessFactor=1.0, steerRatio=15.0, angleOffsetDeg=0.0, roll=0.0),
    'lateralTorqueParameters': SimpleNamespace(useParams=False),
    'longitudinalPlan': SimpleNamespace(aTarget=0.0, shouldStop=False, hasLead=False),
    'modelV2': SimpleNamespace(
      action=SimpleNamespace(desiredCurvature=0.01),
      meta=SimpleNamespace(laneChangeState=lane_change_state, laneChangeDirection=log.LaneChangeDirection.none),
    ),
    'lateralDelay': SimpleNamespace(lateralDelay=0.1),
    'selfdriveState': SimpleNamespace(
      state=state,
      enabled=enabled,
      active=active,
      personality=SimpleNamespace(raw=1),
      alertHudVisual=car.CarControl.HUDControl.VisualAlert.none,
    ),
    'onroadEvents': [],
    'carOutput': SimpleNamespace(actuatorsOutput=SimpleNamespace(torque=0.25, steeringAngleDeg=0.0)),
    'driverMonitoringState': SimpleNamespace(noResponseForceDecel=False),
  })


class TestAlwaysOnLateral(OpenpilotTestCase):
  def test_param_default_and_persistence(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      params = Params(tmpdir)
      assert params.get_bool("AlwaysOnLateral") is False
      params.put_bool("AlwaysOnLateral", True, block=True)
      assert Params(tmpdir).get_bool("AlwaysOnLateral") is True

  def test_selfdrived_allow_lateral_only_gates(self):
    cs_avail = SimpleNamespace(cruiseState=SimpleNamespace(available=True))
    cs_off = SimpleNamespace(cruiseState=SimpleNamespace(available=False))

    sd = _make_selfdrived_stub(always_on_lateral=True, controls_allowed=True)
    assert sd._allow_lateral_only(cs_avail) is True

    # Cruise main off blocks lateral-only
    assert sd._allow_lateral_only(cs_off) is False

    # Opt-in param off blocks lateral-only
    sd_off = _make_selfdrived_stub(always_on_lateral=False, controls_allowed=True)
    assert sd_off._allow_lateral_only(cs_avail) is False

    # Panda controlsAllowed=False blocks lateral-only (unsupported vehicles fall back to standard disengage)
    sd_no_panda = _make_selfdrived_stub(always_on_lateral=True, controls_allowed=False)
    assert sd_no_panda._allow_lateral_only(cs_avail) is False

    # DM lockout blocks lateral-only
    sd_dm = _make_selfdrived_stub(always_on_lateral=True, controls_allowed=True, dm_lockout=True)
    assert sd_dm._allow_lateral_only(cs_avail) is False

    sd_too_distracted = _make_selfdrived_stub(always_on_lateral=True, controls_allowed=True)
    sd_too_distracted.events.add(EventName.tooDistracted)
    assert sd_too_distracted._allow_lateral_only(cs_avail) is False

  def test_controlsd_lateral_only_actuation_and_pauses(self):
    ctrl = _make_controls_stub(min_steer_speed=5.0, steer_at_standstill=False, op_long=True, pcm_cruise=False)

    # Normal lateral-only driving: latActive=True, longActive=False, cruise cancel still sent
    ctrl.sm = _make_controls_sm(state=State.lateralOnly, enabled=False, active=False, v_ego=15.0, cruise_enabled=True)
    CC, lac_log = ctrl.state_control()
    ctrl.publish(CC, lac_log)
    assert CC.enabled is False
    assert CC.latActive is True
    assert CC.longActive is False
    assert CC.cruiseControl.cancel is True
    assert CC.hudControl.lanesVisible is True
    assert CC.hudControl.speedVisible is False

    # Manual steering override pauses lateral torque smoothly
    ctrl.sm = _make_controls_sm(state=State.lateralOnly, v_ego=15.0, steering_pressed=True)
    CC, _ = ctrl.state_control()
    assert CC.latActive is False
    assert CC.longActive is False

    # Turn-signal lane change pauses lateral torque smoothly
    ctrl.sm = _make_controls_sm(state=State.lateralOnly, v_ego=15.0, left_blinker=True)
    CC, _ = ctrl.state_control()
    assert CC.latActive is False

    ctrl.sm = _make_controls_sm(state=State.lateralOnly, v_ego=15.0, lane_change_state=LaneChangeState.laneChangeStarting)
    CC, _ = ctrl.state_control()
    assert CC.latActive is False

    # Speed below minSteerSpeed pauses lateral when steerAtStandstill is False
    ctrl.sm = _make_controls_sm(state=State.lateralOnly, v_ego=3.0)
    CC, _ = ctrl.state_control()
    assert CC.latActive is False

    # Disabled state drops latActive
    ctrl.sm = _make_controls_sm(state=State.disabled, v_ego=15.0)
    CC, _ = ctrl.state_control()
    assert CC.latActive is False

  def test_driver_monitoring_stays_active_in_lateral_only(self):
    policy = object.__new__(DriverMonitoring)
    policy.settings = SimpleNamespace(_ALERT_MIN_SPEED=10.0)
    policy._set_pose_strictness = mock.MagicMock()
    policy._update_states = mock.MagicMock()
    policy._update_events = mock.MagicMock()

    sm = {
      'carState': SimpleNamespace(
        vEgo=20.0,
        gearShifter=car.CarState.GearShifter.drive,
        steeringPressed=False,
        gasPressed=False,
        steeringAngleDeg=0.0,
      ),
      'selfdriveState': SimpleNamespace(enabled=False, active=False, state=State.lateralOnly),
      'modelV2': SimpleNamespace(meta=SimpleNamespace(disengagePredictions=SimpleNamespace(brakeDisengageProbs=[0.0]))),
      'extrinsicsCalibration': SimpleNamespace(rpyCalib=[0.0, 0.0, 0.0]),
      'driverStateV2': SimpleNamespace(),
    }

    policy.run_step(sm)
    assert policy._update_states.call_args.kwargs['op_engaged'] is True
    assert policy._update_events.call_args.kwargs['op_engaged'] is True


def _step_soft_disable(sm: StateMachine, *events) -> tuple[bool, bool]:
  ev = Events()
  for e in events:
    ev.add(e)
  return sm.update(ev, allow_lateral_only=True)


def _policy_engaged(*, enabled: bool, active: bool, state) -> bool:
  policy = object.__new__(DriverMonitoring)
  policy.settings = SimpleNamespace(_ALERT_MIN_SPEED=10.0)
  policy._set_pose_strictness = mock.MagicMock()
  policy._update_states = mock.MagicMock()
  policy._update_events = mock.MagicMock()
  policy.run_step({
    'carState': SimpleNamespace(vEgo=20.0, gearShifter=car.CarState.GearShifter.drive, steeringPressed=False,
                                gasPressed=False, steeringAngleDeg=0.0),
    'selfdriveState': SimpleNamespace(enabled=enabled, active=active, state=state),
    'modelV2': SimpleNamespace(meta=SimpleNamespace(disengagePredictions=SimpleNamespace(brakeDisengageProbs=[0.0]))),
    'extrinsicsCalibration': SimpleNamespace(rpyCalib=[0.0, 0.0, 0.0]),
    'driverStateV2': SimpleNamespace(),
  })
  return policy._update_events.call_args.kwargs['op_engaged']


class _FakeSoundSM(dict):
  def __init__(self, selfdrive_state, recv_time: dict):
    super().__init__(selfdriveState=selfdrive_state)
    self.recv_time = recv_time


class _FakeSelfdrivedSM:
  def __init__(self, data):
    self.data = data

  def __getitem__(self, key: str):
    return self.data[key]

  def update(self, _timeout=0):
    pass


class TestSoftDisableFromLateralOnly(OpenpilotTestCase):
  """lateralOnly -> softDisabling -> disabled: enabled is false, but openpilot still steers (active is true)."""

  def _soft_disabling(self) -> tuple[StateMachine, bool, bool]:
    sm = StateMachine()
    sm.state = State.lateralOnly
    enabled, active = _step_soft_disable(sm, EventName.overheat)
    assert sm.state == State.softDisabling
    assert (enabled, active) == (False, True)
    return sm, enabled, active

  def test_controlsd_pauses_until_disabled(self):
    ctrl = _make_controls_stub()
    pauses = (
      {'steering_pressed': True},
      {'left_blinker': True},
      {'right_blinker': True},
      {'lane_change_state': LaneChangeState.laneChangeStarting},
    )
    soft = {'state': State.softDisabling, 'enabled': False, 'active': True}

    ctrl.sm = _make_controls_sm(**soft)
    CC, _ = ctrl.state_control()
    assert CC.latActive is True
    assert CC.longActive is False

    for pause in pauses:
      with self.subTest(pause=pause):
        ctrl.sm = _make_controls_sm(**soft, **pause)
        CC, _ = ctrl.state_control()
        assert CC.latActive is False

  def test_controlsd_normal_soft_disable_unchanged(self):
    ctrl = _make_controls_stub()
    for pause in ({'steering_pressed': True}, {'left_blinker': True}, {'lane_change_state': LaneChangeState.laneChangeStarting}):
      with self.subTest(pause=pause):
        ctrl.sm = _make_controls_sm(state=State.softDisabling, enabled=True, active=True, **pause)
        CC, _ = ctrl.state_control()
        assert CC.enabled is True
        assert CC.latActive is True

  def test_monitoring_engaged_until_disabled(self):
    assert _policy_engaged(enabled=False, active=True, state=State.softDisabling) is True
    assert _policy_engaged(enabled=False, active=False, state=State.disabled) is False

  def test_panda_mismatch_counted_until_disabled(self):
    sd = _make_selfdrived_stub(controls_allowed=False)
    sd.initialized = True
    sd.car_state_sock = cast(Any, None)
    sd.CS_prev = car.CarState.new_message()
    sd.sm = cast(Any, _FakeSelfdrivedSM(sd.sm))
    sd.state_machine, sd.enabled, sd.active = self._soft_disabling()

    with mock.patch.object(messaging, "recv_one", return_value=None):
      sd.data_sample()
      sd.data_sample()
      assert sd.mismatch_counter == 2

      sd.state_machine.state, sd.enabled, sd.active = State.disabled, False, False
      sd.data_sample()
      assert sd.mismatch_counter == 0

  def test_big_model_failure_soft_disable_holds(self):
    sd = SelfdriveD(car.CarParams.new_message())
    sd.initialized = True
    sd.chestnut_loading = False
    sd.chestnut_active = True
    device_state = messaging.new_message('deviceState').deviceState
    device_state.chestnutPresent = True
    sd.sm.data['deviceState'] = device_state
    sd.state_machine.state = State.lateralOnly
    cs = car.CarState.new_message()
    sd.update_events(cs)
    assert EventName.bigModelFailed not in sd.events.names

    sd.chestnut_active = False
    for frame in range(3):
      sd.update_events(cs)
      assert EventName.bigModelFailed in sd.events.names, frame
      sd.enabled, sd.active = _step_soft_disable(sd.state_machine, EventName.bigModelFailed)
      assert (sd.enabled, sd.active) == (False, True)

  def test_soundd_alerts_if_selfdrived_stops(self):
    ss = SimpleNamespace(enabled=False, active=True, state=State.softDisabling)
    sm = _FakeSoundSM(ss, {'selfdriveState': 0.0})
    with mock.patch("openpilot.selfdrive.ui.soundd.time.monotonic", return_value=SELFDRIVE_STATE_TIMEOUT + 0.1):
      assert check_selfdrive_timeout_alert(sm)
      ss.active, ss.state = False, State.disabled
      assert not check_selfdrive_timeout_alert(sm)

  def test_transitions_to_disabled(self):
    # the timer runs out
    sm, _, _ = self._soft_disabling()
    for _ in range(int(SOFT_DISABLE_TIME / DT_CTRL) - 1):
      _step_soft_disable(sm, EventName.overheat)
      assert sm.state == State.softDisabling
    assert _step_soft_disable(sm, EventName.overheat) == (False, False)
    assert sm.state == State.disabled

    # brake or cancel while the soft disable condition is still there
    for user_disable in (EventName.pedalPressed, EventName.buttonCancel):
      with self.subTest(user_disable=user_disable):
        sm, _, _ = self._soft_disabling()
        assert _step_soft_disable(sm, EventName.overheat, user_disable) == (False, False)
        assert sm.state == State.disabled
        assert ET.USER_DISABLE in sm.current_alert_types
