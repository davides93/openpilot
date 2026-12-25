from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL

LaneChangeState = log.LaneChangeState
LaneChangeDirection = log.LaneChangeDirection

LANE_CHANGE_SPEED_MIN = 20 * CV.MPH_TO_MS
LANE_CHANGE_TIME_MAX = 10.
LANE_CHANGE_START_TIME = 0.5
AUTO_LANE_CHANGE_DELAY = 1.0


def has_bsm(CP) -> bool:
  if CP is None:
    return False
  try:
    return bool(CP.enableBsm)
  except AttributeError:
    pass
  deprecated = getattr(CP, "deprecated", None)
  if deprecated is not None:
    try:
      return bool(deprecated.enableBsm)
    except AttributeError:
      pass
  return False


def is_auto_lane_change_available(auto_lane_change_enabled: bool, enable_bsm: bool, dm_state) -> bool:
  if not auto_lane_change_enabled or not enable_bsm or dm_state is None:
    return False
  return bool(
    dm_state.activePolicy == log.DriverMonitoringState.MonitoringPolicy.vision and
    dm_state.alertLevel == log.DriverMonitoringState.AlertLevel.none and
    not dm_state.lockout
  )


class AutoLaneChangeLatch:
  """One automatic lane change per blinker activation.

  Any lane change that starts, automatic or confirmed on the wheel, uses it up. Only a new blinker state (off, left, right)
  gives it back, so neither a blinker left on nor a disengage and re-engage can start another one by itself.
  """
  def __init__(self):
    self.used = False
    self.blinker = (False, False)
    self.prev_state = LaneChangeState.off

  def observe_blinker(self, carstate):
    # both on is the same as both off: no side is requested
    one_blinker = carstate.leftBlinker != carstate.rightBlinker
    blinker = (one_blinker and carstate.leftBlinker, one_blinker and carstate.rightBlinker)
    if blinker != self.blinker:
      self.blinker = blinker
      self.used = False

  def observe_state(self, lane_change_state):
    if lane_change_state == LaneChangeState.laneChangeStarting and self.prev_state != LaneChangeState.laneChangeStarting:
      self.used = True
    self.prev_state = lane_change_state


class DesireHelper:
  def __init__(self):
    self.auto_latch = AutoLaneChangeLatch()
    self.lane_change_state = LaneChangeState.off
    self.lane_change_direction = LaneChangeDirection.none
    self.lane_change_timer = 0.0
    self.pre_lane_change_timer = 0.0
    self.prev_one_blinker = False
    self.prev_steering_pressed = False
    self.steering_pressed = False
    self.desire = log.Desire.none

  @staticmethod
  def get_lane_change_direction(CS):
    return LaneChangeDirection.left if CS.leftBlinker else LaneChangeDirection.right

  def update(self, carstate, lateral_active, lane_change_prob,
             auto_lane_change_enabled=False, enable_bsm=False, dm_state=None):
    v_ego = carstate.vEgo
    one_blinker = carstate.leftBlinker != carstate.rightBlinker
    below_lane_change_speed = v_ego < LANE_CHANGE_SPEED_MIN
    self.auto_latch.observe_blinker(carstate)

    # only count steering presses that start after engaging
    self.steering_pressed = lateral_active and carstate.steeringPressed and (self.steering_pressed or not self.prev_steering_pressed)
    self.prev_steering_pressed = carstate.steeringPressed

    if not lateral_active or self.lane_change_timer > LANE_CHANGE_TIME_MAX:
      self.lane_change_state = LaneChangeState.off
      self.lane_change_direction = LaneChangeDirection.none
      self.lane_change_timer = 0.0
      self.pre_lane_change_timer = 0.0
    else:
      if self.lane_change_state == LaneChangeState.off and one_blinker and not self.prev_one_blinker and not below_lane_change_speed:
        self.lane_change_state = LaneChangeState.preLaneChange
        self.lane_change_timer = 0.0
        self.pre_lane_change_timer = 0.0
        # Initialize lane change direction to prevent UI alert flicker
        self.lane_change_direction = self.get_lane_change_direction(carstate)

      elif self.lane_change_state == LaneChangeState.preLaneChange:
        # Update lane change direction
        prev_direction = self.lane_change_direction
        self.lane_change_direction = self.get_lane_change_direction(carstate)
        if self.lane_change_direction != prev_direction:
          self.pre_lane_change_timer = 0.0

        torque_applied = self.steering_pressed and \
                         ((carstate.steeringTorque > 0 and self.lane_change_direction == LaneChangeDirection.left) or
                          (carstate.steeringTorque < 0 and self.lane_change_direction == LaneChangeDirection.right))

        opposite_torque_applied = self.steering_pressed and \
                                  ((carstate.steeringTorque < 0 and self.lane_change_direction == LaneChangeDirection.left) or
                                   (carstate.steeringTorque > 0 and self.lane_change_direction == LaneChangeDirection.right))

        blindspot_detected = ((carstate.leftBlindspot and self.lane_change_direction == LaneChangeDirection.left) or
                              (carstate.rightBlindspot and self.lane_change_direction == LaneChangeDirection.right))

        auto_lane_change_ready = not self.auto_latch.used and \
                                 is_auto_lane_change_available(auto_lane_change_enabled, enable_bsm, dm_state)

        if not one_blinker or below_lane_change_speed or opposite_torque_applied:
          self.lane_change_state = LaneChangeState.off
          self.lane_change_direction = LaneChangeDirection.none
          self.lane_change_timer = 0.0
          self.pre_lane_change_timer = 0.0
        elif torque_applied and not blindspot_detected:
          self.lane_change_state = LaneChangeState.laneChangeStarting
          self.lane_change_timer = 0.0
          self.pre_lane_change_timer = 0.0
        elif auto_lane_change_ready and not blindspot_detected:
          self.pre_lane_change_timer += DT_MDL
          if self.pre_lane_change_timer >= AUTO_LANE_CHANGE_DELAY - 1e-6:
            self.lane_change_state = LaneChangeState.laneChangeStarting
            self.lane_change_timer = 0.0
            self.pre_lane_change_timer = 0.0
        else:
          self.pre_lane_change_timer = 0.0

      elif self.lane_change_state == LaneChangeState.laneChangeStarting:
        self.lane_change_timer += DT_MDL

        if lane_change_prob < 0.02 and self.lane_change_timer >= LANE_CHANGE_START_TIME:
          self.lane_change_timer = 0.0
          self.pre_lane_change_timer = 0.0
          if one_blinker:
            self.lane_change_state = LaneChangeState.preLaneChange
            self.lane_change_direction = self.get_lane_change_direction(carstate)
          else:
            self.lane_change_state = LaneChangeState.off
            self.lane_change_direction = LaneChangeDirection.none

    self.prev_one_blinker = one_blinker and lateral_active
    self.auto_latch.observe_state(self.lane_change_state)

    self.desire = log.Desire.none
    if self.lane_change_state == LaneChangeState.laneChangeStarting:
      if self.lane_change_direction == LaneChangeDirection.left:
        self.desire = log.Desire.laneChangeLeft
      elif self.lane_change_direction == LaneChangeDirection.right:
        self.desire = log.Desire.laneChangeRight
