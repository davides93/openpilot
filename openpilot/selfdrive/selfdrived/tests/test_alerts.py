import copy
import json
import math
import os
import random

from openpilot.common.test import OpenpilotTestCase
from openpilot.cereal import log
from opendbc.car.structs import car
from openpilot.cereal.messaging import SubMaster
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.selfdrive.locationd.calibrationd import MIN_SPEED_FILTER, PITCH_LIMITS, YAW_LIMITS, YAW_ENTRY_LIMITS, HYSTERESIS_MARGIN
from openpilot.selfdrive.selfdrived.events import Alert, EVENTS, ET, EventName, Priority
from openpilot.selfdrive.selfdrived.alertmanager import set_offroad_alert
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.test.process_replay.process_replay import CONFIGS

AlertSize = log.SelfdriveState.AlertSize
LaneChangeState = log.LaneChangeState

OFFROAD_ALERTS_PATH = os.path.join(BASEDIR, "openpilot/selfdrive/selfdrived/alerts_offroad.json")

# TODO: add callback alerts
ALERTS = []
for event_types in EVENTS.values():
  for alert in event_types.values():
    ALERTS.append(alert)


class TestAlerts(OpenpilotTestCase):

  @classmethod
  def setup_class(cls):
    with open(OFFROAD_ALERTS_PATH) as f:
      cls.offroad_alerts = json.loads(f.read())

      # Create fake objects for callback
      cls.CS = car.CarState.new_message()
      cls.CP = car.CarParams.new_message()
      cfg = [c for c in CONFIGS if c.proc_name == 'selfdrived'][0]
      cls.sm = SubMaster(cfg.pubs)

  def test_events_defined(self):
    # Ensure all events in capnp schema are defined in events.py
    events = log.OnroadEvent.EventName.schema.enumerants

    for name, e in events.items():
      if not name.endswith("DEPRECATED"):
        fail_msg = f"{name} @{e} not in EVENTS"
        assert e in EVENTS.keys(), fail_msg

  def test_alert_sanity_check(self):
    for event_types in EVENTS.values():
      for event_type, a in event_types.items():
        # TODO: add callback alerts
        if not isinstance(a, Alert):
          continue

        if a.alert_size == AlertSize.none:
          assert len(a.alert_text_1) == 0
          assert len(a.alert_text_2) == 0
        elif a.alert_size == AlertSize.small:
          assert len(a.alert_text_1) > 0
          assert len(a.alert_text_2) == 0
        elif a.alert_size == AlertSize.mid:
          assert len(a.alert_text_1) > 0
          assert len(a.alert_text_2) > 0
        else:
          assert len(a.alert_text_1) > 0

        assert a.duration >= 0.

        if event_type not in (ET.WARNING, ET.PERMANENT, ET.PRE_ENABLE):
          assert a.creation_delay == 0.

  def test_offroad_alerts(self):
    params = Params()
    for a in self.offroad_alerts:
      # set the alert
      alert = copy.copy(self.offroad_alerts[a])
      set_offroad_alert(a, True)
      alert['extra'] = ''
      assert alert == params.get(a)

      # then delete it
      set_offroad_alert(a, False)
      assert params.get(a) is None

  def test_offroad_alerts_extra_text(self):
    params = Params()
    for i in range(50):
      # set the alert
      a = random.choice(list(self.offroad_alerts))
      alert = self.offroad_alerts[a]
      set_offroad_alert(a, True, extra_text="a"*i)

      written_alert = params.get(a)
      assert "a"*i == written_alert['extra']
      assert alert["text"] == written_alert['text']

  def _assert_alert_text_valid(self, alert: Alert):
    if alert.alert_size == AlertSize.none:
      assert len(alert.alert_text_1) == 0
      assert len(alert.alert_text_2) == 0
    elif alert.alert_size == AlertSize.small:
      assert len(alert.alert_text_1) > 0
      assert len(alert.alert_text_2) == 0
    elif alert.alert_size == AlertSize.mid:
      assert len(alert.alert_text_1) > 0
      assert len(alert.alert_text_2) > 0
    else:
      assert len(alert.alert_text_1) > 0

  def test_process_not_running_alerts(self):
    event_map = EVENTS[EventName.processNotRunning]
    assert ET.IMMEDIATE_DISABLE in event_map
    assert ET.SOFT_DISABLE not in event_map
    assert ET.PERMANENT in event_map
    assert ET.NO_ENTRY in event_map

    imm_alert = event_map[ET.IMMEDIATE_DISABLE]
    assert isinstance(imm_alert, Alert)
    assert imm_alert.priority == Priority.HIGHEST
    self._assert_alert_text_valid(imm_alert)

    # Empty process list must fall back to non-empty reboot guidance
    sm_empty = SubMaster(['managerState'])
    for et, expected_priority in ((ET.NO_ENTRY, Priority.HIGH), (ET.PERMANENT, Priority.MID)):
      cb = event_map[et]
      assert not isinstance(cb, Alert)
      alert = cb(self.CP, self.CS, sm_empty, False, 100, log.LongitudinalPersonality.standard)
      assert alert.priority == expected_priority
      self._assert_alert_text_valid(alert)
      assert "reboot" in alert.alert_text_2.lower()

    # Populated process list should hide raw daemon names by default and include them in debug mode
    sm_pop = SubMaster(['managerState'])
    ms = log.ManagerState.new_message()
    specs = [
      ("controlsd", False, True),
      ("modeld", False, True),
      ("ui", True, True),
      ("updated", False, False),
    ]
    procs = []
    for name, running, should_run in specs:
      p = log.ManagerState.ProcessState.new_message()
      p.name = name
      p.running = running
      p.shouldBeRunning = should_run
      procs.append(p)
    ms.processes = procs
    sm_pop.data['managerState'] = ms

    for et, expected_priority in ((ET.NO_ENTRY, Priority.HIGH), (ET.PERMANENT, Priority.MID)):
      cb = event_map[et]
      assert not isinstance(cb, Alert)

      default_alert = cb(self.CP, self.CS, sm_pop, False, 100, log.LongitudinalPersonality.standard)
      assert default_alert.priority == expected_priority
      self._assert_alert_text_valid(default_alert)
      combined_default = f"{default_alert.alert_text_1} {default_alert.alert_text_2}".lower()
      assert "controlsd" not in combined_default
      assert "modeld" not in combined_default
      assert "reboot" in combined_default

      debug_alert = cb(self.CP, self.CS, sm_pop, False, 100, log.LongitudinalPersonality.standard, True)
      assert debug_alert.priority == expected_priority
      self._assert_alert_text_valid(debug_alert)
      assert "controlsd" in debug_alert.alert_text_2
      assert "modeld" in debug_alert.alert_text_2
      assert "ui" not in debug_alert.alert_text_2
      assert "updated" not in debug_alert.alert_text_2
      assert "reboot" in debug_alert.alert_text_2.lower()

  def test_daemon_error_alerts(self):
    sm = SubMaster(['vehicleParameters'])
    vp = log.Event.new_message(vehicleParameters={}).vehicleParameters
    vp.angleOffsetValid = True
    vp.steerRatioValid = True
    vp.stiffnessFactorValid = True
    sm.data['vehicleParameters'] = vp

    expected_debug = {
      EventName.locationdTemporaryError: "locationd",
      EventName.paramsdTemporaryError: "paramsd",
    }
    for event_name, daemon in expected_debug.items():
      for et in (ET.NO_ENTRY, ET.SOFT_DISABLE):
        entry = EVENTS[event_name][et]
        assert not isinstance(entry, Alert)
        alert = entry(self.CP, self.CS, sm, False, 100, log.LongitudinalPersonality.standard, False)
        self._assert_alert_text_valid(alert)
        combined = f"{alert.alert_text_1} {alert.alert_text_2}".lower()
        assert "locationd" not in combined
        assert "paramsd" not in combined
        assert "reboot" in combined or "wait" in combined

        debug_alert = entry(self.CP, self.CS, sm, False, 100, log.LongitudinalPersonality.standard, True)
        self._assert_alert_text_valid(debug_alert)
        combined_debug = f"{debug_alert.alert_text_1} {debug_alert.alert_text_2}".lower()
        assert daemon in combined_debug

  def test_calibration_invalid_alert(self):
    cb = EVENTS[EventName.calibrationInvalid][ET.PERMANENT]
    assert not isinstance(cb, Alert)

    up_limit = int(abs(math.degrees(PITCH_LIMITS[0])))
    down_limit = int(math.degrees(PITCH_LIMITS[1]))
    yaw_limit = round(abs(math.degrees(YAW_LIMITS[1])))
    expected_bounds = f"{up_limit}° up/{down_limit}° down, {yaw_limit}° left/right"

    cases = [
      ([0.0, math.radians(1.5), float(YAW_LIMITS[1]) + math.radians(0.5)], "Too Far Left", "1.5° down", "left"),
      ([0.0, math.radians(-1.5), float(YAW_LIMITS[0]) - math.radians(0.5)], "Too Far Right", "1.5° up", "right"),
      ([0.0, float(PITCH_LIMITS[1]) + math.radians(1.0), math.radians(0.5)], "Too Far Down", "down", "0.5° left"),
      ([0.0, float(PITCH_LIMITS[0]) - math.radians(1.0), math.radians(-0.5)], "Too Far Up", "up", "0.5° right"),
      ([0.0, float(PITCH_LIMITS[1]) + math.radians(1.0), float(YAW_LIMITS[1]) + math.radians(1.0)], "Remount Device", "down", "left"),
      # Deadband invalid (between entry and outer yaw limits) still identifies offending axis
      ([0.0, 0.0, float(YAW_ENTRY_LIMITS[1] + 0.5 * HYSTERESIS_MARGIN)], "Too Far Left", "up", "left"),
    ]

    for rpy, expected_title, expected_pitch_str, expected_yaw_str in cases:
      sm = SubMaster(['extrinsicsCalibration'])
      calib = log.Event.new_message(extrinsicsCalibration={}).extrinsicsCalibration
      calib.rpyCalib = rpy
      sm.data['extrinsicsCalibration'] = calib

      alert = cb(self.CP, self.CS, sm, False, 100, log.LongitudinalPersonality.standard)
      self._assert_alert_text_valid(alert)
      assert expected_title in alert.alert_text_1
      assert expected_pitch_str in alert.alert_text_2
      assert expected_yaw_str in alert.alert_text_2
      assert expected_bounds in alert.alert_text_2
      assert len(alert.alert_text_1) <= 40
      assert len(alert.alert_text_2) <= 64

    # Missing / NaN rpyCalib falls back cleanly with acceptable bounds
    for bad_rpy in ([], [0.0, math.nan, 0.0]):
      sm = SubMaster(['extrinsicsCalibration'])
      calib = log.Event.new_message(extrinsicsCalibration={}).extrinsicsCalibration
      calib.rpyCalib = bad_rpy
      sm.data['extrinsicsCalibration'] = calib

      alert = cb(self.CP, self.CS, sm, False, 100, log.LongitudinalPersonality.standard)
      self._assert_alert_text_valid(alert)
      assert expected_bounds in alert.alert_text_2

  def test_calibration_incomplete_alert(self):
    cb = EVENTS[EventName.calibrationIncomplete][ET.PERMANENT]
    assert not isinstance(cb, Alert)

    def make_alert(v_ego: float, pause_reason, cal_status=log.ExtrinsicsCalibration.Status.uncalibrated, cal_perc=42, metric=False):
      sm = SubMaster(['extrinsicsCalibration'])
      calib = log.Event.new_message(extrinsicsCalibration={}).extrinsicsCalibration
      calib.calStatus = cal_status
      calib.calPerc = cal_perc
      calib.pauseReason = pause_reason
      sm.data['extrinsicsCalibration'] = calib
      cs = car.CarState.new_message(vEgo=v_ego)
      return cb(self.CP, cs, sm, metric, 100, log.LongitudinalPersonality.standard)

    # Below MIN_SPEED_FILTER keeps default speed prompt even if pauseReason is turning/highVariance
    for reason in (log.ExtrinsicsCalibration.PauseReason.none,
                   log.ExtrinsicsCalibration.PauseReason.lowSpeed,
                   log.ExtrinsicsCalibration.PauseReason.turning,
                   log.ExtrinsicsCalibration.PauseReason.highVariance):
      alert = make_alert(MIN_SPEED_FILTER - 1.0, reason)
      self._assert_alert_text_valid(alert)
      assert alert.alert_text_1 == "Calibrating: 42%"
      assert "Drive Above 15 mph" == alert.alert_text_2

    # Metric speed prompt
    alert = make_alert(MIN_SPEED_FILTER - 1.0, log.ExtrinsicsCalibration.PauseReason.lowSpeed, metric=True)
    assert alert.alert_text_2 == "Drive Above 24 km/h"

    # Above MIN_SPEED_FILTER with turning -> turning hint
    alert = make_alert(MIN_SPEED_FILTER + 5.0, log.ExtrinsicsCalibration.PauseReason.turning)
    self._assert_alert_text_valid(alert)
    assert "Straight" in alert.alert_text_2

    # Above MIN_SPEED_FILTER with highVariance -> road-tracking hint
    alert = make_alert(MIN_SPEED_FILTER + 5.0, log.ExtrinsicsCalibration.PauseReason.highVariance)
    self._assert_alert_text_valid(alert)
    assert "Road" in alert.alert_text_2

    # Above MIN_SPEED_FILTER with none -> default speed prompt
    alert = make_alert(MIN_SPEED_FILTER + 5.0, log.ExtrinsicsCalibration.PauseReason.none)
    self._assert_alert_text_valid(alert)
    assert alert.alert_text_2 == "Drive Above 15 mph"

    # Recalibrating status uses Recalibrating prefix
    alert = make_alert(MIN_SPEED_FILTER + 5.0, log.ExtrinsicsCalibration.PauseReason.turning,
                       cal_status=log.ExtrinsicsCalibration.Status.recalibrating, cal_perc=65)
    assert alert.alert_text_1 == "Recalibrating: 65%"
    assert "Straight" in alert.alert_text_2

  def test_posenet_invalid_alert(self):
    sm = SubMaster(['modelV2'])
    mv2 = log.ModelDataV2.new_message()
    mv2.velocity.x = [10.0]
    sm.data['modelV2'] = mv2

    cs = car.CarState.new_message()
    cs.vEgo = 20.0  # 10 m/s error -> 36 km/h or 22 mph

    cb = EVENTS[EventName.posenetInvalid][ET.NO_ENTRY]
    assert not isinstance(cb, Alert)

    for metric, expected_unit in ((True, "km/h"), (False, "mph")):
      default_alert = cb(self.CP, cs, sm, metric, 100, log.LongitudinalPersonality.standard, False)
      self._assert_alert_text_valid(default_alert)
      combined_default = f"{default_alert.alert_text_1} {default_alert.alert_text_2}"
      assert "posenet" not in combined_default.lower()
      assert expected_unit in combined_default
      assert "m/s" not in combined_default

      debug_alert = cb(self.CP, cs, sm, metric, 100, log.LongitudinalPersonality.standard, True)
      self._assert_alert_text_valid(debug_alert)
      combined_debug = f"{debug_alert.alert_text_1} {debug_alert.alert_text_2}"
      assert "posenet" in combined_debug.lower()
      assert expected_unit in combined_debug

    # Empty velocity (NaN error) must not raise and must preserve valid alert text
    sm_empty = SubMaster(['modelV2'])
    for debug in (False, True):
      alert = cb(self.CP, cs, sm_empty, True, 100, log.LongitudinalPersonality.standard, debug)
      self._assert_alert_text_valid(alert)

    # Soft disable alert respects ShowDebugInfo
    soft_cb = EVENTS[EventName.posenetInvalid][ET.SOFT_DISABLE]
    assert not isinstance(soft_cb, Alert)
    soft_default = soft_cb(self.CP, cs, sm, True, 100, log.LongitudinalPersonality.standard, False)
    soft_debug = soft_cb(self.CP, cs, sm, True, 100, log.LongitudinalPersonality.standard, True)
    self._assert_alert_text_valid(soft_default)
    self._assert_alert_text_valid(soft_debug)
    assert "posenet" not in soft_default.alert_text_2.lower()
    assert "posenet" in soft_debug.alert_text_2.lower()

  def test_camera_malfunction_alert(self):
    sm = SubMaster(['narrowRoadCameraState', 'cabinCameraState', 'wideRoadCameraState'])
    cb = EVENTS[EventName.cameraMalfunction][ET.PERMANENT]
    assert not isinstance(cb, Alert)

    default_alert = cb(self.CP, self.CS, sm, False, 100, log.LongitudinalPersonality.standard, False)
    self._assert_alert_text_valid(default_alert)
    assert "front camera" in default_alert.alert_text_2.lower()
    assert "driver camera" in default_alert.alert_text_2.lower()
    assert "wide camera" in default_alert.alert_text_2.lower()
    assert "reboot" in default_alert.alert_text_2.lower()
    assert "narrowRoadCamera" not in default_alert.alert_text_2
    assert "cabinCamera" not in default_alert.alert_text_2
    assert "wideRoadCamera" not in default_alert.alert_text_2

    debug_alert = cb(self.CP, self.CS, sm, False, 100, log.LongitudinalPersonality.standard, True)
    self._assert_alert_text_valid(debug_alert)
    assert "narrowRoadCamera" in debug_alert.alert_text_2
    assert "cabinCamera" in debug_alert.alert_text_2
    assert "wideRoadCamera" in debug_alert.alert_text_2

  def test_comm_issue_alert(self):
    sm = SubMaster(['modelV2', 'controlsState'])
    cb = EVENTS[EventName.commIssue][ET.NO_ENTRY]
    assert not isinstance(cb, Alert)

    default_alert = cb(self.CP, self.CS, sm, False, 100, log.LongitudinalPersonality.standard, False)
    self._assert_alert_text_valid(default_alert)
    combined_default = f"{default_alert.alert_text_1} {default_alert.alert_text_2}".lower()
    assert "modelv2" not in combined_default
    assert "controlsstate" not in combined_default
    assert "reboot" in combined_default or "wait" in combined_default

    debug_alert = cb(self.CP, self.CS, sm, False, 100, log.LongitudinalPersonality.standard, True)
    self._assert_alert_text_valid(debug_alert)
    assert "modelV2" in debug_alert.alert_text_2
    assert "controlsState" in debug_alert.alert_text_2

    # All-healthy service list in debug mode still satisfies AlertSize invariants
    sm_healthy = SubMaster(['modelV2'])
    sm_healthy.alive['modelV2'] = True
    sm_healthy.valid['modelV2'] = True
    sm_healthy.freq_ok['modelV2'] = True
    debug_empty = cb(self.CP, self.CS, sm_healthy, False, 100, log.LongitudinalPersonality.standard, True)
    self._assert_alert_text_valid(debug_empty)

  def test_callback_alerts_sanity_check(self):
    ad = log.Event.new_message(alertDebug={}).alertDebug
    ad.alertText1 = "Maneuver Active"
    self.sm.data['alertDebug'] = ad

    for show_debug_info in (False, True):
      for event_types in EVENTS.values():
        for event_type, a in event_types.items():
          if isinstance(a, Alert):
            continue
          alert = a(self.CP, self.CS, self.sm, False, 100, log.LongitudinalPersonality.standard, show_debug_info)
          self._assert_alert_text_valid(alert)
          assert alert.duration >= 0.
          if event_type not in (ET.WARNING, ET.PERMANENT, ET.PRE_ENABLE):
            assert alert.creation_delay == 0.

  def test_offroad_alerts_driver_copy(self):
    for key, alert in self.offroad_alerts.items():
      text = alert["text"].lower()
      assert "pull request" not in text, f"{key} contains pull request jargon"
      assert "chestnut" not in text, f"{key} contains Chestnut codename"
      assert "actuation" not in text, f"{key} contains raw actuation wording"

    from openpilot.selfdrive.selfdrived.helpers import ExcessiveActuationType
    from openpilot.selfdrive.selfdrived.selfdrived import EXCESSIVE_ACTUATION_LABELS
    assert EXCESSIVE_ACTUATION_LABELS[ExcessiveActuationType.LATERAL] == "steering"
    assert EXCESSIVE_ACTUATION_LABELS[ExcessiveActuationType.LONGITUDINAL] == "acceleration"

    from openpilot.system.hardware.chestnut.status import ChestnutStatus
    for power_lost, power_restored, power_unavailable in (
      (False, False, False),
      (True, True, False),
      (True, False, True),
      (True, False, False),
    ):
      status = ChestnutStatus()
      status.pcie_failed = True
      status.power_lost = power_lost
      status.power_restored = power_restored
      status.power_unavailable = power_unavailable
      captured: dict[str, tuple[bool, str | None]] = {}
      status.update(True, "release", [], False, False, None, None, lambda k, v, extra=None, out=captured: out.__setitem__(k, (v, extra)))
      active, extra_msg = captured["Offroad_ChestnutPcieUnavailable"]
      assert active
      assert extra_msg and "chestnut" not in extra_msg.lower()

  def test_pre_lane_change_hands_free_and_manual_fallback_alerts(self):
    from openpilot.selfdrive.selfdrived.events import pre_lane_change_alert

    cp_bsm = car.CarParams.new_message()
    cp_bsm.deprecated.enableBsm = True
    cp_no_bsm = car.CarParams.new_message()
    cp_no_bsm.deprecated.enableBsm = False

    def _make_dm_sm(active_policy=log.DriverMonitoringState.MonitoringPolicy.vision,
                    alert_level=log.DriverMonitoringState.AlertLevel.none,
                    lockout=False):
      sm = SubMaster(['driverMonitoringState'])
      dm = log.DriverMonitoringState.new_message()
      dm.activePolicy = active_policy
      dm.alertLevel = alert_level
      dm.lockout = lockout
      sm.data['driverMonitoringState'] = dm
      return sm

    sm_attentive = _make_dm_sm()
    sm_distracted = _make_dm_sm(alert_level=log.DriverMonitoringState.AlertLevel.one)
    sm_wheeltouch = _make_dm_sm(active_policy=log.DriverMonitoringState.MonitoringPolicy.wheeltouch)
    sm_lockout = _make_dm_sm(lockout=True)

    for direction, event_name in (("Left", EventName.preLaneChangeLeft), ("Right", EventName.preLaneChangeRight)):
      cb = EVENTS[event_name][ET.WARNING]
      assert not isinstance(cb, Alert)

      # Hands-free active when toggle + BSM + attentive vision DM all hold
      auto_alert = cb(cp_bsm, self.CS, sm_attentive, False, 100, log.LongitudinalPersonality.standard, False, True)
      self._assert_alert_text_valid(auto_alert)
      assert auto_alert.alert_text_1 == f"Auto Lane Change {direction}"
      assert "Hands-Free" in auto_alert.alert_text_2
      assert auto_alert.alert_size == AlertSize.mid

      # Fallback to manual steer-to-confirm copy when any precondition fails
      for cp, sm, auto_enabled in (
        (cp_bsm, sm_attentive, False),
        (cp_no_bsm, sm_attentive, True),
        (cp_bsm, sm_distracted, True),
        (cp_bsm, sm_wheeltouch, True),
        (cp_bsm, sm_lockout, True),
      ):
        manual_alert = cb(cp, self.CS, sm, False, 100, log.LongitudinalPersonality.standard, False, auto_enabled)
        self._assert_alert_text_valid(manual_alert)
        assert manual_alert.alert_text_1 == f"Steer {direction} to Start Lane Change Once Safe"
        assert manual_alert.alert_text_2 == ""
        assert manual_alert.alert_size == AlertSize.small

      # Mici variant also switches cleanly between hands-free and manual copy
      mici_cb = pre_lane_change_alert(direction, mici=True)
      mici_auto = mici_cb(cp_bsm, self.CS, sm_attentive, False, 100, log.LongitudinalPersonality.standard, False, True)
      self._assert_alert_text_valid(mici_auto)
      assert mici_auto.alert_text_1 == "Auto Lane Change"
      assert mici_auto.alert_text_2 == f"Starting {direction}"

      mici_manual = mici_cb(cp_no_bsm, self.CS, sm_attentive, False, 100, log.LongitudinalPersonality.standard, False, True)
      self._assert_alert_text_valid(mici_manual)
      assert mici_manual.alert_text_1 == f"Steer {direction}"
      assert mici_manual.alert_text_2 == "Confirm Lane Change"

  def test_pre_lane_change_prompt_asks_for_the_wheel_when_auto_change_will_not_happen(self):
    cp = car.CarParams.new_message()
    cp.deprecated.enableBsm = True
    sd = SelfdriveD(cp)
    sd.initialized = True
    sd.auto_lane_change_enabled = True
    sd.state_machine.current_alert_types = [ET.WARNING]
    cs = car.CarState.new_message(leftBlinker=True)

    def prompt(lane_change_state, monitoring_ok=True):
      model = log.ModelDataV2.new_message()
      model.meta.laneChangeState = lane_change_state
      model.meta.laneChangeDirection = log.LaneChangeDirection.left
      dm = log.DriverMonitoringState.new_message(activePolicy=log.DriverMonitoringState.MonitoringPolicy.vision)
      sd.sm.data['modelV2'] = model
      sd.sm.data['driverMonitoringState'] = dm
      sd.sm.alive['driverMonitoringState'] = sd.sm.valid['driverMonitoringState'] = monitoring_ok
      sd.update_events(cs)
      sd.update_alerts(cs)
      entry = sd.AM.alerts.get("preLaneChangeLeft/warning")
      return entry.alert.alert_text_1 if entry is not None and entry.alert is not None else None

    assert prompt(LaneChangeState.preLaneChange) == "Auto Lane Change Left"
    assert prompt(LaneChangeState.preLaneChange, monitoring_ok=False) == "Steer Left to Start Lane Change Once Safe"
    prompt(LaneChangeState.laneChangeStarting)
    assert prompt(LaneChangeState.preLaneChange) == "Steer Left to Start Lane Change Once Safe"

    cs = car.CarState.new_message()
    prompt(LaneChangeState.off)
    cs = car.CarState.new_message(leftBlinker=True)
    assert prompt(LaneChangeState.preLaneChange) == "Auto Lane Change Left"
