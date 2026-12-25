import types
import unittest

from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.desire_helper import (
  AUTO_LANE_CHANGE_DELAY,
  DesireHelper,
  LANE_CHANGE_SPEED_MIN,
  LaneChangeDirection,
  LaneChangeState,
  is_auto_lane_change_available,
)

AlertLevel = log.DriverMonitoringState.AlertLevel
MonitoringPolicy = log.DriverMonitoringState.MonitoringPolicy


def _make_carstate(
  *,
  v_ego: float = LANE_CHANGE_SPEED_MIN + 5.0,
  left_blinker: bool = False,
  right_blinker: bool = False,
  steering_pressed: bool = False,
  steering_torque: float = 0.0,
  left_blindspot: bool = False,
  right_blindspot: bool = False,
):
  return types.SimpleNamespace(
    vEgo=v_ego,
    leftBlinker=left_blinker,
    rightBlinker=right_blinker,
    steeringPressed=steering_pressed,
    steeringTorque=steering_torque,
    leftBlindspot=left_blindspot,
    rightBlindspot=right_blindspot,
  )


def _make_dm_state(
  *,
  active_policy=MonitoringPolicy.vision,
  alert_level=AlertLevel.none,
  lockout: bool = False,
):
  return types.SimpleNamespace(
    activePolicy=active_policy,
    alertLevel=alert_level,
    lockout=lockout,
  )


class TestDesireHelper(unittest.TestCase):
  def _steps_for_delay(self) -> int:
    return round(AUTO_LANE_CHANGE_DELAY / DT_MDL)

  def test_auto_lane_change_available_preconditions(self):
    attentive_dm = _make_dm_state()
    self.assertTrue(is_auto_lane_change_available(True, True, attentive_dm))
    self.assertFalse(is_auto_lane_change_available(False, True, attentive_dm))
    self.assertFalse(is_auto_lane_change_available(True, False, attentive_dm))
    self.assertFalse(is_auto_lane_change_available(True, True, None))
    self.assertFalse(is_auto_lane_change_available(True, True, _make_dm_state(active_policy=MonitoringPolicy.wheeltouch)))
    self.assertFalse(is_auto_lane_change_available(True, True, _make_dm_state(alert_level=AlertLevel.one)))
    self.assertFalse(is_auto_lane_change_available(True, True, _make_dm_state(lockout=True)))

  def test_auto_transition_after_one_second_left_and_right(self):
    steps = self._steps_for_delay()
    for is_left in (True, False):
      dh = DesireHelper()
      dm = _make_dm_state()
      cs = _make_carstate(left_blinker=is_left, right_blinker=not is_left)
      expected_dir = LaneChangeDirection.left if is_left else LaneChangeDirection.right
      expected_desire = log.Desire.laneChangeLeft if is_left else log.Desire.laneChangeRight

      # Frame 0 enters preLaneChange
      dh.update(cs, True, 0.0, auto_lane_change_enabled=True, enable_bsm=True, dm_state=dm)
      self.assertEqual(dh.lane_change_state, LaneChangeState.preLaneChange)
      self.assertEqual(dh.lane_change_direction, expected_dir)

      # Hold for 0.95s (steps - 1 frames) -> still in preLaneChange
      for _ in range(steps - 1):
        dh.update(cs, True, 0.0, auto_lane_change_enabled=True, enable_bsm=True, dm_state=dm)
        self.assertEqual(dh.lane_change_state, LaneChangeState.preLaneChange)
        self.assertEqual(dh.desire, log.Desire.none)

      # At 1.0s (steps-th frame in preLaneChange) -> transitions to laneChangeStarting
      dh.update(cs, True, 0.0, auto_lane_change_enabled=True, enable_bsm=True, dm_state=dm)
      self.assertEqual(dh.lane_change_state, LaneChangeState.laneChangeStarting)
      self.assertEqual(dh.lane_change_direction, expected_dir)
      self.assertEqual(dh.desire, expected_desire)

  def test_immediate_transition_on_directional_torque(self):
    dh = DesireHelper()
    dm = _make_dm_state()

    # Enter preLaneChange left
    dh.update(_make_carstate(left_blinker=True), True, 0.0, auto_lane_change_enabled=True, enable_bsm=True, dm_state=dm)
    self.assertEqual(dh.lane_change_state, LaneChangeState.preLaneChange)

    # Apply left steering torque immediately (well before 1.0 s)
    dh.update(_make_carstate(left_blinker=True, steering_pressed=True, steering_torque=1.0), True, 0.0,
              auto_lane_change_enabled=True, enable_bsm=True, dm_state=dm)
    self.assertEqual(dh.lane_change_state, LaneChangeState.laneChangeStarting)
    self.assertEqual(dh.desire, log.Desire.laneChangeLeft)

  def test_immediate_cancel_on_blinker_off(self):
    dh = DesireHelper()
    dm = _make_dm_state()

    dh.update(_make_carstate(left_blinker=True), True, 0.0, auto_lane_change_enabled=True, enable_bsm=True, dm_state=dm)
    self.assertEqual(dh.lane_change_state, LaneChangeState.preLaneChange)

    # Hold partway then turn blinker off
    for _ in range(5):
      dh.update(_make_carstate(left_blinker=True), True, 0.0, auto_lane_change_enabled=True, enable_bsm=True, dm_state=dm)
    self.assertEqual(dh.lane_change_state, LaneChangeState.preLaneChange)

    dh.update(_make_carstate(left_blinker=False), True, 0.0, auto_lane_change_enabled=True, enable_bsm=True, dm_state=dm)
    self.assertEqual(dh.lane_change_state, LaneChangeState.off)
    self.assertEqual(dh.lane_change_direction, LaneChangeDirection.none)
    self.assertEqual(dh.pre_lane_change_timer, 0.0)

  def test_immediate_cancel_on_opposite_torque_and_no_rearm(self):
    dh = DesireHelper()
    dm = _make_dm_state()

    # Enter preLaneChange left
    dh.update(_make_carstate(left_blinker=True), True, 0.0, auto_lane_change_enabled=True, enable_bsm=True, dm_state=dm)
    self.assertEqual(dh.lane_change_state, LaneChangeState.preLaneChange)

    # Apply opposite (right, negative) steering torque -> cancels immediately
    dh.update(_make_carstate(left_blinker=True, steering_pressed=True, steering_torque=-1.0), True, 0.0,
              auto_lane_change_enabled=True, enable_bsm=True, dm_state=dm)
    self.assertEqual(dh.lane_change_state, LaneChangeState.off)
    self.assertEqual(dh.lane_change_direction, LaneChangeDirection.none)

    # Keeping the same blinker on must not re-arm preLaneChange
    for _ in range(self._steps_for_delay() + 5):
      dh.update(_make_carstate(left_blinker=True), True, 0.0, auto_lane_change_enabled=True, enable_bsm=True, dm_state=dm)
      self.assertEqual(dh.lane_change_state, LaneChangeState.off)

  def test_fallback_to_manual_torque_when_bsm_unavailable_or_dm_distracted(self):
    steps = self._steps_for_delay()
    fallback_cases = [
      ("toggle_disabled", False, True, _make_dm_state()),
      ("bsm_disabled", True, False, _make_dm_state()),
      ("dm_wheeltouch", True, True, _make_dm_state(active_policy=MonitoringPolicy.wheeltouch)),
      ("dm_distracted", True, True, _make_dm_state(alert_level=AlertLevel.one)),
      ("dm_lockout", True, True, _make_dm_state(lockout=True)),
    ]

    for name, auto_enabled, enable_bsm, dm_state in fallback_cases:
      with self.subTest(case=name):
        dh = DesireHelper()
        cs = _make_carstate(left_blinker=True)
        dh.update(cs, True, 0.0, auto_lane_change_enabled=auto_enabled, enable_bsm=enable_bsm, dm_state=dm_state)
        self.assertEqual(dh.lane_change_state, LaneChangeState.preLaneChange)

        # Even well past 1.0 s, stays in preLaneChange without torque
        for _ in range(steps + 10):
          dh.update(cs, True, 0.0, auto_lane_change_enabled=auto_enabled, enable_bsm=enable_bsm, dm_state=dm_state)
          self.assertEqual(dh.lane_change_state, LaneChangeState.preLaneChange)

        # Manual directional torque still triggers immediately
        dh.update(_make_carstate(left_blinker=True, steering_pressed=True, steering_torque=1.0), True, 0.0,
                  auto_lane_change_enabled=auto_enabled, enable_bsm=enable_bsm, dm_state=dm_state)
        self.assertEqual(dh.lane_change_state, LaneChangeState.laneChangeStarting)

  def test_blindspot_blocks_auto_initiation_and_resets_timer(self):
    steps = self._steps_for_delay()
    dh = DesireHelper()
    dm = _make_dm_state()

    # Enter preLaneChange left with blindspot occupied
    dh.update(_make_carstate(left_blinker=True, left_blindspot=True), True, 0.0,
              auto_lane_change_enabled=True, enable_bsm=True, dm_state=dm)
    self.assertEqual(dh.lane_change_state, LaneChangeState.preLaneChange)

    # Blindspot stays occupied past 1.0 s -> never starts
    for _ in range(steps + 10):
      dh.update(_make_carstate(left_blinker=True, left_blindspot=True), True, 0.0,
                auto_lane_change_enabled=True, enable_bsm=True, dm_state=dm)
      self.assertEqual(dh.lane_change_state, LaneChangeState.preLaneChange)
      self.assertEqual(dh.pre_lane_change_timer, 0.0)

    # Once blindspot clears, requires full 1.0 s clear hold before starting
    for _ in range(steps - 1):
      dh.update(_make_carstate(left_blinker=True, left_blindspot=False), True, 0.0,
                auto_lane_change_enabled=True, enable_bsm=True, dm_state=dm)
      self.assertEqual(dh.lane_change_state, LaneChangeState.preLaneChange)

    dh.update(_make_carstate(left_blinker=True, left_blindspot=False), True, 0.0,
              auto_lane_change_enabled=True, enable_bsm=True, dm_state=dm)
    self.assertEqual(dh.lane_change_state, LaneChangeState.laneChangeStarting)

  def _drive(self, dh, frames, *, lateral_active=True, **carstate) -> int:
    """Run frames with auto lane change fully authorized and count the lane changes that start."""
    starts = 0
    for _ in range(frames):
      was_starting = dh.lane_change_state == LaneChangeState.laneChangeStarting
      dh.update(_make_carstate(**carstate), lateral_active, 0.0, auto_lane_change_enabled=True, enable_bsm=True, dm_state=_make_dm_state())
      starts += dh.lane_change_state == LaneChangeState.laneChangeStarting and not was_starting
    return starts

  def test_held_blinker_allows_only_one_auto_change(self):
    dh = DesireHelper()
    self.assertEqual(self._drive(dh, round(30.0 / DT_MDL), left_blinker=True), 1)
    # the driver can still confirm another one with the wheel
    self.assertEqual(dh.lane_change_state, LaneChangeState.preLaneChange)
    self.assertEqual(self._drive(dh, 1, left_blinker=True, steering_pressed=True, steering_torque=1.0), 1)

  def test_manual_change_uses_up_the_auto_change(self):
    dh = DesireHelper()
    self._drive(dh, 1, left_blinker=True)
    self.assertEqual(self._drive(dh, 1, left_blinker=True, steering_pressed=True, steering_torque=1.0), 1)
    self.assertEqual(self._drive(dh, round(5.0 / DT_MDL), left_blinker=True), 0)

  def test_reengaging_with_held_blinker_does_not_restart_auto_change(self):
    dh = DesireHelper()
    self.assertEqual(self._drive(dh, round(3.0 / DT_MDL), left_blinker=True), 1)
    self._drive(dh, 5, left_blinker=True, lateral_active=False)
    self.assertEqual(self._drive(dh, round(5.0 / DT_MDL), left_blinker=True), 0)

  def test_new_blinker_activation_allows_another_auto_change(self):
    for off in ({}, {"left_blinker": True, "right_blinker": True}):
      with self.subTest(off=off):
        dh = DesireHelper()
        self.assertEqual(self._drive(dh, round(3.0 / DT_MDL), left_blinker=True), 1)
        self._drive(dh, 2, **off)
        self.assertEqual(self._drive(dh, round(3.0 / DT_MDL), left_blinker=True), 1)

  def test_blinker_side_switch_is_a_new_activation_with_full_delay(self):
    dh = DesireHelper()
    self.assertEqual(self._drive(dh, round(3.0 / DT_MDL), left_blinker=True), 1)
    self.assertEqual(self._drive(dh, self._steps_for_delay() - 1, right_blinker=True), 0)
    self.assertEqual(self._drive(dh, 2, right_blinker=True), 1)
    self.assertEqual(dh.lane_change_direction, LaneChangeDirection.right)
    self.assertEqual(self._drive(dh, round(5.0 / DT_MDL), right_blinker=True), 0)

  def test_blinker_side_switch_during_a_change(self):
    dh = DesireHelper()
    self.assertEqual(self._drive(dh, self._steps_for_delay() + 1, left_blinker=True), 1)
    self.assertEqual(dh.lane_change_state, LaneChangeState.laneChangeStarting)
    self.assertEqual(self._drive(dh, round(5.0 / DT_MDL), right_blinker=True), 1)
    self.assertEqual(dh.lane_change_direction, LaneChangeDirection.right)


if __name__ == '__main__':
  unittest.main()
