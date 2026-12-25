import subprocess
import sys
import unittest
from typing import Any

from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.selfdrived.alertmanager import AlertManager
from openpilot.selfdrive.selfdrived.events import Alert, ET, EVENTS, EVENT_NAME, EventName, Priority
from openpilot.selfdrive.selfdrived.helpers import (
  LEAD_DEPARTURE_ARM_DWELL_TIME,
  LEAD_DEPARTURE_DISAPPEAR_DWELL_TIME,
  LEAD_DEPARTURE_MAX_ARM_DIST,
  LEAD_DEPARTURE_MIN_DIST_INCREASE,
  LEAD_DEPARTURE_MIN_SPEED,
  LEAD_DEPARTURE_STOPPED_SPEED,
  LeadDepartureDetector,
)

GearShifter = car.CarState.GearShifter
AudibleAlert = log.SelfdriveState.AudibleAlert
AlertSize = log.SelfdriveState.AlertSize
AlertStatus = log.SelfdriveState.AlertStatus


def _make_cs(
  *,
  standstill: bool = True,
  gas_pressed: bool = False,
  gear: int = GearShifter.drive,
) -> Any:
  cs = car.CarState.new_message()
  cs.standstill = standstill
  cs.gasPressed = gas_pressed
  cs.gearShifter = gear
  return cs


def _make_radar(
  *,
  present: bool = True,
  d_rel: float = 5.0,
  v_lead: float = 0.0,
  model_prob: float = 0.9,
  radar: bool = False,
) -> Any:
  rs = log.RadarState.new_message()
  rs.leadOne.present = present
  rs.leadOne.dRel = d_rel
  rs.leadOne.vLead = v_lead
  rs.leadOne.modelProb = model_prob
  rs.leadOne.radar = radar
  return rs


def _arm_detector(detector: LeadDepartureDetector, d_rel: float = 5.0, radar: bool = False) -> None:
  cs = _make_cs()
  rs = _make_radar(d_rel=d_rel, v_lead=0.0, radar=radar)
  steps = int(round(LEAD_DEPARTURE_ARM_DWELL_TIME / DT_CTRL))
  for _ in range(steps):
    triggered = detector.update(cs, rs, radar_valid=True, enabled=True, dt=DT_CTRL)
    assert not triggered
  assert detector.armed


class TestLeadDepartureDetector(OpenpilotTestCase):
  def test_param_defaults_off_and_persists(self):
    params = Params()
    assert not params.get_bool("LeadDepartureChime")
    params.put_bool("LeadDepartureChime", True, block=True)
    assert params.get_bool("LeadDepartureChime")
    params.put_bool("LeadDepartureChime", False, block=True)
    assert not params.get_bool("LeadDepartureChime")

  def test_arming_dwell_distance_and_confidence(self):
    detector = LeadDepartureDetector()
    cs = _make_cs()

    # Too far (> 12 m) does not arm
    far_rs = _make_radar(d_rel=LEAD_DEPARTURE_MAX_ARM_DIST + 0.5, v_lead=0.0)
    for _ in range(200):
      assert not detector.update(cs, far_rs, radar_valid=True, enabled=True)
    assert not detector.armed

    # Low-confidence vision-only lead does not arm
    low_prob_rs = _make_radar(d_rel=5.0, v_lead=0.0, model_prob=0.2, radar=False)
    for _ in range(200):
      assert not detector.update(cs, low_prob_rs, radar_valid=True, enabled=True)
    assert not detector.armed

    # Stopped lead below dwell time does not arm yet
    stopped_rs = _make_radar(d_rel=5.0, v_lead=LEAD_DEPARTURE_STOPPED_SPEED - 0.1)
    just_under = int(round(LEAD_DEPARTURE_ARM_DWELL_TIME / DT_CTRL)) - 2
    for _ in range(just_under):
      assert not detector.update(cs, stopped_rs, radar_valid=True, enabled=True)
    assert not detector.armed

    # Completing dwell arms detector
    for _ in range(2):
      assert not detector.update(cs, stopped_rs, radar_valid=True, enabled=True)
    assert detector.armed

    # Radar-matched low-speed lead also arms even with low modelProb
    radar_detector = LeadDepartureDetector()
    radar_rs = _make_radar(d_rel=6.0, v_lead=0.0, model_prob=0.01, radar=True)
    for _ in range(int(round(LEAD_DEPARTURE_ARM_DWELL_TIME / DT_CTRL))):
      assert not radar_detector.update(cs, radar_rs, radar_valid=True, enabled=True)
    assert radar_detector.armed

  def test_departure_distance_and_speed_hysteresis(self):
    detector = LeadDepartureDetector()
    _arm_detector(detector, d_rel=5.0)
    cs = _make_cs()

    # Distance increase without sufficient speed does not trigger
    slow_rs = _make_radar(d_rel=5.0 + LEAD_DEPARTURE_MIN_DIST_INCREASE + 0.5, v_lead=LEAD_DEPARTURE_MIN_SPEED - 0.2)
    assert not detector.update(cs, slow_rs, radar_valid=True, enabled=True)
    assert detector.armed

    # Speed without sufficient distance increase does not trigger
    close_fast_rs = _make_radar(d_rel=5.0 + LEAD_DEPARTURE_MIN_DIST_INCREASE - 0.5, v_lead=LEAD_DEPARTURE_MIN_SPEED + 0.5)
    assert not detector.update(cs, close_fast_rs, radar_valid=True, enabled=True)
    assert detector.armed

    # Both distance >= 2.0 m and speed >= 1.0 m/s trigger once
    depart_rs = _make_radar(d_rel=5.0 + LEAD_DEPARTURE_MIN_DIST_INCREASE, v_lead=LEAD_DEPARTURE_MIN_SPEED)
    assert detector.update(cs, depart_rs, radar_valid=True, enabled=True)
    assert not detector.armed

  def test_disappear_after_sustained_forward_departure(self):
    detector = LeadDepartureDetector()
    _arm_detector(detector, d_rel=5.0)
    cs = _make_cs()

    # Brief forward motion below disappear dwell does not trigger if lead disappears
    moving_rs = _make_radar(d_rel=5.5, v_lead=1.5)
    for _ in range(10):
      assert not detector.update(cs, moving_rs, radar_valid=True, enabled=True)
    gone_rs = _make_radar(present=False)
    assert not detector.update(cs, gone_rs, radar_valid=True, enabled=True)
    assert not detector.armed

    # Re-arm and sustain forward departure >= 0.5 s before disappearing -> triggers once
    _arm_detector(detector, d_rel=5.0)
    dwell_steps = int(round(LEAD_DEPARTURE_DISAPPEAR_DWELL_TIME / DT_CTRL))
    for i in range(dwell_steps):
      rs = _make_radar(d_rel=5.2 + 0.01 * i, v_lead=1.5)
      assert not detector.update(cs, rs, radar_valid=True, enabled=True)
    assert detector.update(cs, gone_rs, radar_valid=True, enabled=True)
    assert not detector.armed

  def test_single_shot_cooldown_until_next_full_stop(self):
    detector = LeadDepartureDetector()
    _arm_detector(detector, d_rel=5.0)
    cs = _make_cs()

    # First departure fires
    depart_rs = _make_radar(d_rel=7.5, v_lead=1.5)
    assert detector.update(cs, depart_rs, radar_valid=True, enabled=True)

    # Another car stops and departs while ego never left standstill -> suppressed
    stopped_rs = _make_radar(d_rel=4.0, v_lead=0.0)
    for _ in range(200):
      assert not detector.update(cs, stopped_rs, radar_valid=True, enabled=True)
    assert not detector.armed
    assert not detector.update(cs, _make_radar(d_rel=7.0, v_lead=2.0), radar_valid=True, enabled=True)

    # Ego moves (standstill=False) then comes to a new full stop -> rearms and fires
    moving_cs = _make_cs(standstill=False)
    assert not detector.update(moving_cs, _make_radar(present=False), radar_valid=True, enabled=True)

    _arm_detector(detector, d_rel=4.5)
    assert detector.update(cs, _make_radar(d_rel=7.0, v_lead=1.4), radar_valid=True, enabled=True)

  def test_suppression_on_gas_reverse_park_invalid_radar_or_disabled(self):
    for label, override in [
      ("gas_pressed", lambda: (_make_cs(gas_pressed=True), _make_radar(d_rel=8.0, v_lead=2.0), True, True)),
      ("reverse_gear", lambda: (_make_cs(gear=GearShifter.reverse), _make_radar(d_rel=8.0, v_lead=2.0), True, True)),
      ("park_gear", lambda: (_make_cs(gear=GearShifter.park), _make_radar(d_rel=8.0, v_lead=2.0), True, True)),
      ("neutral_gear", lambda: (_make_cs(gear=GearShifter.neutral), _make_radar(d_rel=8.0, v_lead=2.0), True, True)),
      ("invalid_radar", lambda: (_make_cs(), _make_radar(d_rel=8.0, v_lead=2.0), False, True)),
      ("disabled", lambda: (_make_cs(), _make_radar(d_rel=8.0, v_lead=2.0), True, False)),
      ("ego_moving", lambda: (_make_cs(standstill=False), _make_radar(d_rel=8.0, v_lead=2.0), True, True)),
    ]:
      detector = LeadDepartureDetector()
      _arm_detector(detector, d_rel=5.0)
      cs, rs, radar_valid, enabled = override()
      assert not detector.update(cs, rs, radar_valid=radar_valid, enabled=enabled), f"should suppress for {label}"
      assert not detector.armed, f"should disarm for {label}"

  def test_event_definition_and_priority_in_alertmanager(self):
    alert = EVENTS[EventName.leadDeparture][ET.PERMANENT]
    assert isinstance(alert, Alert)
    assert alert.alert_text_1 == "Lead Vehicle Departed"
    assert alert.alert_text_2 == ""
    assert alert.alert_status == AlertStatus.normal
    assert alert.alert_size == AlertSize.small
    assert alert.priority == Priority.LOW
    assert alert.audible_alert == AudibleAlert.leadDeparture
    assert alert.duration == int(round(2.0 / DT_CTRL))

    # Higher-priority safety and DM alerts always win over leadDeparture
    from openpilot.selfdrive.selfdrived.events import Events

    am = AlertManager()
    events = Events()
    events.add(EventName.leadDeparture)
    lead_alerts = events.create_alerts([ET.PERMANENT], [])
    am.add_many(100, lead_alerts)
    am.process_alerts(100, set())
    assert am.current_alert.alert_type == f"{EVENT_NAME[EventName.leadDeparture]}/{ET.PERMANENT}"

    events.clear()
    events.add(EventName.driverDistracted2)
    dm_alerts = events.create_alerts([ET.PERMANENT], [])
    am.add_many(101, dm_alerts)
    am.process_alerts(101, set())
    assert am.current_alert.alert_type == f"{EVENT_NAME[EventName.driverDistracted2]}/{ET.PERMANENT}"

    events.clear()
    events.add(EventName.fcw)
    fcw_alerts = events.create_alerts([ET.PERMANENT], [])
    am.add_many(102, fcw_alerts)
    am.process_alerts(102, set())
    assert am.current_alert.alert_type == f"{EVENT_NAME[EventName.fcw]}/{ET.PERMANENT}"

  def test_mici_device_copy(self):
    code = "\n".join([
      "from unittest.mock import patch",
      "from openpilot.common.hardware import HARDWARE",
      "with patch.object(HARDWARE, 'get_device_type', return_value='mici'):",
      "  from openpilot.selfdrive.selfdrived.events import EVENTS, ET, EventName, Priority",
      "  from openpilot.cereal import log",
      "  from openpilot.common.realtime import DT_CTRL",
      "  a = EVENTS[EventName.leadDeparture][ET.PERMANENT]",
      "  assert a.alert_text_1 == 'Lead Departed', a.alert_text_1",
      "  assert a.alert_text_2 == ''",
      "  assert a.alert_status == log.SelfdriveState.AlertStatus.normal",
      "  assert a.alert_size == log.SelfdriveState.AlertSize.small",
      "  assert a.priority == Priority.LOW",
      "  assert a.audible_alert == log.SelfdriveState.AudibleAlert.leadDeparture",
      "  assert a.duration == int(round(2.0 / DT_CTRL))",
    ])
    res = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

  def test_selfdrived_passive_suppression_and_alert_cancel(self):
    from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD

    # Verify dashcam mode (CP.passive) suppresses leadDeparture
    cp_passive = car.CarParams.new_message()
    cp_passive.passive = True
    sd_passive = SelfdriveD(CP=cp_passive)
    sd_passive.initialized = True
    sd_passive.lead_departure_chime = True
    sd_passive.sm.seen['radarState'] = True
    sd_passive.sm.valid['radarState'] = True
    sd_passive.sm.alive['radarState'] = True
    sd_passive.sm.data['radarState'] = _make_radar(d_rel=5.0, v_lead=0.0)
    cs = _make_cs()
    for _ in range(int(round(LEAD_DEPARTURE_ARM_DWELL_TIME / DT_CTRL)) + 5):
      sd_passive.update_events(cs)
    sd_passive.sm.data['radarState'] = _make_radar(d_rel=8.0, v_lead=2.0)
    sd_passive.update_events(cs)
    assert EventName.leadDeparture not in sd_passive.events.names

    # Verify non-passive triggers both disengaged and engaged, and cancels on gasPressed
    cp = car.CarParams.new_message()
    cp.passive = False
    sd = SelfdriveD(CP=cp)
    sd.initialized = True
    sd.lead_departure_chime = True
    sd.sm.seen['radarState'] = True
    sd.sm.valid['radarState'] = True
    sd.sm.alive['radarState'] = True

    sd.sm.data['radarState'] = _make_radar(d_rel=5.0, v_lead=0.0)
    for _ in range(int(round(LEAD_DEPARTURE_ARM_DWELL_TIME / DT_CTRL))):
      sd.update_events(cs)
    sd.sm.data['radarState'] = _make_radar(d_rel=7.5, v_lead=1.5)
    sd.update_events(cs)
    assert EventName.leadDeparture in sd.events.names

    # AlertManager activates the 2.0 s banner, then cancels immediately on gas press
    sd.events.clear()
    sd.events.add(EventName.leadDeparture)
    sd.sm.frame = 500
    sd.update_alerts(cs)
    assert sd.AM.current_alert.alert_text_1 == "Lead Vehicle Departed"
    assert sd.AM.current_alert.audible_alert == AudibleAlert.leadDeparture

    sd.events.clear()
    sd.sm.frame = 501
    sd.update_alerts(_make_cs(gas_pressed=True))
    assert sd.AM.current_alert.alert_text_1 == ""


if __name__ == "__main__":
  unittest.main()
