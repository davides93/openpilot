import tempfile
import time
import unittest
from unittest.mock import MagicMock

from opendbc.car.structs import car
import openpilot.cereal.messaging as messaging
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_planner import (
  A_CRUISE_MIN,
  J_CRUISE_BP,
  J_CRUISE_VALS,
  SPEED_LIMIT_OFFSET_FIXED,
  SPEED_LIMIT_OFFSET_PERCENTAGE,
  LongitudinalPlanner,
  compute_speed_limit_target,
)
import numpy as np


def _make_cp(op_long: bool = True) -> car.CarParams:
  cp = car.CarParams.new_message()
  cp.openpilotLongitudinalControl = op_long
  cp.longitudinalActuatorDelay = 0.2
  return cp


def _make_sm(
  *,
  v_ego: float = 25.0,
  a_ego: float = 0.0,
  v_cruise_kph: float = 105.0,
  force_decel: bool = False,
  nav_alive: bool = True,
  nav_valid: bool = True,
  speed_limit_ms: float = 0.0,
  include_nav: bool = True,
):
  services = ['carControl', 'carState', 'controlsState', 'radarState', 'modelV2', 'selfdriveState', 'vehicleParameters']
  if include_nav:
    services.append('navInstruction')

  sm = messaging.SubMaster(
    services,
    poll='modelV2',
    ignore_alive=['navInstruction'] if include_nav else None,
    ignore_valid=['navInstruction'] if include_nav else None,
  )

  now = time.monotonic()
  msgs = []

  cs = messaging.new_message('carState', valid=True)
  cs.carState.vEgo = v_ego
  cs.carState.aEgo = a_ego
  cs.carState.vCruise = v_cruise_kph
  cs.carState.standstill = v_ego < 0.1
  msgs.append(cs.as_reader())

  ctrl = messaging.new_message('controlsState', valid=True)
  ctrl.controlsState.longControlState = LongCtrlState.pid
  ctrl.controlsState.forceDecel = force_decel
  msgs.append(ctrl.as_reader())

  ss = messaging.new_message('selfdriveState', valid=True)
  ss.selfdriveState.enabled = True
  ss.selfdriveState.personality = log.LongitudinalPersonality.standard
  msgs.append(ss.as_reader())

  radar = messaging.new_message('radarState', valid=True)
  msgs.append(radar.as_reader())

  model = messaging.new_message('modelV2', valid=True)
  model.modelV2.action.desiredAcceleration = 2.0  # high e2e accel so cruise target governs
  model.modelV2.action.shouldStop = False
  model.modelV2.init('leadsV3', 2)
  msgs.append(model.as_reader())

  vp = messaging.new_message('vehicleParameters', valid=True)
  vp.vehicleParameters.roll = 0.0
  msgs.append(vp.as_reader())

  cc = messaging.new_message('carControl', valid=True)
  msgs.append(cc.as_reader())

  if include_nav and nav_alive:
    nav = messaging.new_message('navInstruction', valid=nav_valid)
    nav.navInstruction.speedLimit = speed_limit_ms
    nav.navInstruction.speedLimitSign = log.NavInstruction.SpeedLimitSign.mutcd
    msgs.append(nav.as_reader())

  sm.update_msgs(now, msgs)
  # Mark non-nav services as freq_ok/alive for deterministic unit tests
  for s in services:
    if s != 'navInstruction':
      sm.alive[s] = True
      sm.freq_ok[s] = True
      sm.valid[s] = True
  if include_nav and not nav_alive:
    sm.alive['navInstruction'] = False
    sm.valid['navInstruction'] = False
  return sm


class TestSpeedLimitTargetMath(unittest.TestCase):
  def test_fixed_and_percentage_offsets(self):
    limit_55_mph = 55.0 * CV.MPH_TO_MS
    self.assertAlmostEqual(compute_speed_limit_target(limit_55_mph, SPEED_LIMIT_OFFSET_FIXED, 5, is_metric=False), 60.0 * CV.MPH_TO_MS, places=5)
    self.assertAlmostEqual(compute_speed_limit_target(limit_55_mph, SPEED_LIMIT_OFFSET_FIXED, -5, is_metric=False), 50.0 * CV.MPH_TO_MS, places=5)

    limit_80_kph = 80.0 * CV.KPH_TO_MS
    self.assertAlmostEqual(compute_speed_limit_target(limit_80_kph, SPEED_LIMIT_OFFSET_FIXED, 10, is_metric=True), 90.0 * CV.KPH_TO_MS, places=5)

    self.assertAlmostEqual(compute_speed_limit_target(limit_80_kph, SPEED_LIMIT_OFFSET_PERCENTAGE, 10, is_metric=True), 88.0 * CV.KPH_TO_MS, places=5)
    self.assertAlmostEqual(compute_speed_limit_target(limit_55_mph, SPEED_LIMIT_OFFSET_PERCENTAGE, -10, is_metric=False), 49.5 * CV.MPH_TO_MS, places=5)

  def test_invalid_or_negative_targets_clamp_safely(self):
    self.assertEqual(compute_speed_limit_target(0.0, SPEED_LIMIT_OFFSET_FIXED, 5, is_metric=False), 0.0)
    self.assertEqual(compute_speed_limit_target(-10.0, SPEED_LIMIT_OFFSET_FIXED, 5, is_metric=False), 0.0)
    self.assertEqual(compute_speed_limit_target(float('nan'), SPEED_LIMIT_OFFSET_FIXED, 5, is_metric=False), 0.0)

  def test_offset_never_removes_the_limit(self):
    self.assertEqual(compute_speed_limit_target(2.0, SPEED_LIMIT_OFFSET_FIXED, -15, is_metric=False), 2.0)
    self.assertEqual(compute_speed_limit_target(2.0, SPEED_LIMIT_OFFSET_PERCENTAGE, -100, is_metric=False), 2.0)

    # as the planner reads it: navInstruction.speedLimit is a Float32, so offset == -limit is not exactly zero
    for is_metric, unit_to_ms in ((False, CV.MPH_TO_MS), (True, CV.KPH_TO_MS)):
      for limit in range(1, 16):
        msg = messaging.new_message('navInstruction')
        msg.navInstruction.speedLimit = limit * unit_to_ms
        posted = msg.as_reader().navInstruction.speedLimit
        for offset in range(-15, -limit + 1):
          with self.subTest(is_metric=is_metric, limit=limit, offset=offset):
            self.assertEqual(compute_speed_limit_target(posted, SPEED_LIMIT_OFFSET_FIXED, offset, is_metric), posted)

        # a small but real positive result is still applied
        self.assertAlmostEqual(compute_speed_limit_target(posted, SPEED_LIMIT_OFFSET_FIXED, 1 - limit, is_metric), unit_to_ms, places=4)


class TestLongitudinalPlannerSpeedLimitAssist(unittest.TestCase):
  def setUp(self):
    self.tmpdir = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmpdir.cleanup)
    self.params = Params(self.tmpdir.name)

  def test_fixed_offset_caps_cruise_smoothly(self):
    self.params.put_bool("SpeedLimitAssistEnabled", True, block=True)
    self.params.put_bool("IsMetric", False, block=True)
    self.params.put("SpeedLimitOffsetType", SPEED_LIMIT_OFFSET_FIXED, block=True)
    self.params.put("SpeedLimitOffset", 5, block=True)

    # Driving at 65 mph with manual cruise 65 mph, posted limit drops to 45 mph (+5 mph offset = 50 mph target)
    v_ego = 65.0 * CV.MPH_TO_MS
    v_cruise_kph = 65.0 * CV.MPH_TO_KPH
    speed_limit_ms = 45.0 * CV.MPH_TO_MS

    with OpenpilotPrefix():
      planner = LongitudinalPlanner(_make_cp(op_long=True), init_v=v_ego, init_a=0.0, params=self.params)
      sm = _make_sm(v_ego=v_ego, v_cruise_kph=v_cruise_kph, speed_limit_ms=speed_limit_ms)

      accels = []
      prev_a = 0.0
      for _ in range(40):
        planner.update(sm)
        a = planner.a_cruise
        max_jerk = float(np.interp(planner.v_desired_filter.x, J_CRUISE_BP, J_CRUISE_VALS))
        self.assertGreaterEqual(a, A_CRUISE_MIN - 1e-6)
        self.assertLessEqual(abs(a - prev_a), max_jerk * DT_MDL + 1e-4)
        prev_a = a
        accels.append(a)

      self.assertLess(accels[-1], -0.4)

  def test_low_limit_still_caps_cruise_with_large_negative_offset(self):
    self.params.put_bool("SpeedLimitAssistEnabled", True, block=True)
    self.params.put_bool("IsMetric", False, block=True)
    self.params.put("SpeedLimitOffsetType", SPEED_LIMIT_OFFSET_FIXED, block=True)
    self.params.put("SpeedLimitOffset", -15, block=True)

    v_ego = 30.0 * CV.MPH_TO_MS
    with OpenpilotPrefix():
      planner = LongitudinalPlanner(_make_cp(op_long=True), init_v=v_ego, init_a=0.0, params=self.params)
      sm = _make_sm(v_ego=v_ego, v_cruise_kph=30.0 * CV.MPH_TO_KPH, speed_limit_ms=10.0 * CV.MPH_TO_MS)
      for _ in range(40):
        planner.update(sm)
      self.assertLess(planner.a_cruise, -0.4)

  def test_percentage_offset_caps_cruise(self):
    self.params.put_bool("SpeedLimitAssistEnabled", True, block=True)
    self.params.put_bool("IsMetric", True, block=True)
    self.params.put("SpeedLimitOffsetType", SPEED_LIMIT_OFFSET_PERCENTAGE, block=True)
    self.params.put("SpeedLimitOffset", 10, block=True)

    # Driving at 100 km/h, cruise 110 km/h, limit 80 km/h + 10% = 88 km/h -> should decelerate
    v_ego = 100.0 * CV.KPH_TO_MS
    with OpenpilotPrefix():
      planner = LongitudinalPlanner(_make_cp(op_long=True), init_v=v_ego, init_a=0.0, params=self.params)
      sm = _make_sm(v_ego=v_ego, v_cruise_kph=110.0, speed_limit_ms=80.0 * CV.KPH_TO_MS)
      for _ in range(10):
        planner.update(sm)
      self.assertLess(planner.a_cruise, -0.1)

  def test_never_exceeds_manual_v_cruise(self):
    self.params.put_bool("SpeedLimitAssistEnabled", True, block=True)
    self.params.put_bool("IsMetric", False, block=True)
    self.params.put("SpeedLimitOffsetType", SPEED_LIMIT_OFFSET_FIXED, block=True)
    self.params.put("SpeedLimitOffset", 5, block=True)

    # Driving at 55 mph, manual cruise is 55 mph, posted limit is 70 mph (+5 = 75 mph) -> must NOT accelerate above 55 mph
    v_ego = 55.0 * CV.MPH_TO_MS
    v_cruise_kph = 55.0 * CV.MPH_TO_KPH
    with OpenpilotPrefix():
      planner = LongitudinalPlanner(_make_cp(op_long=True), init_v=v_ego, init_a=0.0, params=self.params)
      sm = _make_sm(v_ego=v_ego, v_cruise_kph=v_cruise_kph, speed_limit_ms=70.0 * CV.MPH_TO_MS)
      for _ in range(10):
        planner.update(sm)
      self.assertAlmostEqual(planner.a_cruise, 0.0, delta=0.05)

  def test_fallback_when_disabled_stale_invalid_zero_or_no_op_long(self):
    v_ego = 65.0 * CV.MPH_TO_MS
    v_cruise_kph = 65.0 * CV.MPH_TO_KPH
    low_limit = 45.0 * CV.MPH_TO_MS

    cases = [
      ("disabled_default", False, True, True, True, low_limit),
      ("no_op_long", True, False, True, True, low_limit),
      ("nav_not_alive", True, True, False, True, low_limit),
      ("nav_invalid", True, True, True, False, low_limit),
      ("speed_limit_zero", True, True, True, True, 0.0),
    ]
    for name, enabled, op_long, nav_alive, nav_valid, limit_ms in cases:
      with self.subTest(name=name), OpenpilotPrefix():
        self.params.put_bool("SpeedLimitAssistEnabled", enabled, block=True)
        planner = LongitudinalPlanner(_make_cp(op_long=op_long), init_v=v_ego, init_a=0.0, params=self.params)
        sm = _make_sm(v_ego=v_ego, v_cruise_kph=v_cruise_kph, nav_alive=nav_alive, nav_valid=nav_valid, speed_limit_ms=limit_ms)
        for _ in range(10):
          planner.update(sm)
        self.assertAlmostEqual(planner.a_cruise, 0.0, delta=0.05)

  def test_inactive_nav_instruction_preserves_plan_valid(self):
    self.params.put_bool("SpeedLimitAssistEnabled", True, block=True)
    with OpenpilotPrefix():
      planner = LongitudinalPlanner(_make_cp(op_long=True), init_v=20.0, init_a=0.0, params=self.params)
      sm = _make_sm(v_ego=20.0, v_cruise_kph=80.0, nav_alive=False, nav_valid=False)
      pm = MagicMock()
      planner.update(sm)
      planner.publish(sm, pm)
      plan_send = pm.send.call_args.args[1]
      self.assertTrue(plan_send.valid)

  def test_force_decel_overrides_speed_limit_assist(self):
    self.params.put_bool("SpeedLimitAssistEnabled", True, block=True)
    with OpenpilotPrefix():
      planner = LongitudinalPlanner(_make_cp(op_long=True), init_v=25.0, init_a=0.0, params=self.params)
      sm = _make_sm(v_ego=25.0, v_cruise_kph=90.0, force_decel=True, speed_limit_ms=30.0)
      for _ in range(40):
        planner.update(sm)
      self.assertLess(planner.a_cruise, A_CRUISE_MIN - 0.1)


if __name__ == '__main__':
  unittest.main()
