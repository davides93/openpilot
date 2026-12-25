import math
from enum import StrEnum, auto

from openpilot.cereal import log, messaging
from opendbc.car.structs import car
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.locationd.helpers import Pose
from opendbc.car import ACCELERATION_DUE_TO_GRAVITY
from opendbc.car.lateral import ISO_LATERAL_ACCEL
from opendbc.car.interfaces import ACCEL_MIN, ACCEL_MAX

MIN_EXCESSIVE_ACTUATION_COUNT = int(0.25 / DT_CTRL)
MIN_ENGAGE_BUFFER = int(1 / DT_CTRL)

LEAD_DEPARTURE_MAX_ARM_DIST = 12.0  # m
LEAD_DEPARTURE_STOPPED_SPEED = 0.5  # m/s
LEAD_DEPARTURE_ARM_DWELL_TIME = 1.5  # s
LEAD_DEPARTURE_MIN_DIST_INCREASE = 2.0  # m
LEAD_DEPARTURE_MIN_SPEED = 1.0  # m/s
LEAD_DEPARTURE_DISAPPEAR_DWELL_TIME = 0.5  # s
LEAD_DEPARTURE_MIN_MODEL_PROB = 0.5

FORWARD_GEARS = (
  car.CarState.GearShifter.drive,
  car.CarState.GearShifter.sport,
  car.CarState.GearShifter.low,
  car.CarState.GearShifter.brake,
  car.CarState.GearShifter.eco,
  car.CarState.GearShifter.manumatic,
)


class LeadDepartureDetector:
  def __init__(self):
    self._armed = False
    self._disarmed_until_stop = False
    self._stopped_time = 0.0
    self._arm_d_rel = 0.0
    self._departing_time = 0.0

  @property
  def armed(self) -> bool:
    return self._armed

  def reset(self) -> None:
    self._armed = False
    self._disarmed_until_stop = False
    self._stopped_time = 0.0
    self._arm_d_rel = 0.0
    self._departing_time = 0.0

  def _disarm(self) -> None:
    self._armed = False
    self._stopped_time = 0.0
    self._arm_d_rel = 0.0
    self._departing_time = 0.0

  def _trigger_and_disarm(self) -> None:
    self._disarm()
    self._disarmed_until_stop = True

  def update(self, CS: car.CarState, radar_state: log.RadarState, radar_valid: bool,
             enabled: bool, dt: float = DT_CTRL) -> bool:
    if not enabled:
      self.reset()
      return False

    if not CS.standstill:
      self.reset()
      return False

    if CS.gasPressed or CS.gearShifter not in FORWARD_GEARS:
      self._disarm()
      return False

    if self._disarmed_until_stop:
      return False

    if not radar_valid:
      self._disarm()
      return False

    lead = radar_state.leadOne
    lead_confident = bool(lead.present) and (bool(lead.radar) or lead.modelProb >= LEAD_DEPARTURE_MIN_MODEL_PROB)

    if not self._armed:
      if lead_confident and 0.0 < lead.dRel <= LEAD_DEPARTURE_MAX_ARM_DIST and lead.vLead < LEAD_DEPARTURE_STOPPED_SPEED:
        self._stopped_time += dt
        if self._stopped_time >= LEAD_DEPARTURE_ARM_DWELL_TIME:
          self._armed = True
          self._arm_d_rel = lead.dRel
          self._departing_time = 0.0
      else:
        self._stopped_time = 0.0
      return False

    if lead_confident:
      dist_increase = lead.dRel - self._arm_d_rel
      if dist_increase >= LEAD_DEPARTURE_MIN_DIST_INCREASE and lead.vLead >= LEAD_DEPARTURE_MIN_SPEED:
        self._trigger_and_disarm()
        return True

      if lead.vLead >= LEAD_DEPARTURE_MIN_SPEED and dist_increase > 0.0:
        self._departing_time += dt
      elif lead.vLead < LEAD_DEPARTURE_STOPPED_SPEED:
        self._departing_time = 0.0
        if lead.dRel <= LEAD_DEPARTURE_MAX_ARM_DIST:
          self._arm_d_rel = min(self._arm_d_rel, lead.dRel)
      return False

    if self._departing_time >= LEAD_DEPARTURE_DISAPPEAR_DWELL_TIME:
      self._trigger_and_disarm()
      return True

    self._disarm()
    return False


class ExcessiveActuationType(StrEnum):
  LONGITUDINAL = auto()
  LATERAL = auto()


class ExcessiveActuationCheck:
  def __init__(self):
    self._excessive_counter = 0
    self._long_engaged_counter = 0
    self._lat_engaged_counter = 0

  def update(self, sm: messaging.SubMaster, CS: car.CarState, calibrated_pose: Pose) -> ExcessiveActuationType | None:
    # CS.aEgo can be noisy to bumps in the road, transitioning from standstill, losing traction, etc.
    # longitudinal
    accel_calibrated = calibrated_pose.acceleration.x
    self._long_engaged_counter = self._long_engaged_counter + 1 if sm['carControl'].longActive else 0
    excessive_long_actuation = self._long_engaged_counter > MIN_ENGAGE_BUFFER and (accel_calibrated > ACCEL_MAX * 2 or accel_calibrated < ACCEL_MIN * 2)

    # lateral
    yaw_rate = calibrated_pose.angular_velocity.yaw
    roll = sm['vehicleParameters'].roll
    roll_compensated_lateral_accel = (CS.vEgo * yaw_rate) - (math.sin(roll) * ACCELERATION_DUE_TO_GRAVITY)

    # A loose mount can give a false yaw rate, so the steering angle must agree. Both need a valid paramsd roll and angle offset
    steering_lateral_accel = (CS.vEgo ** 2 * sm['controlsState'].curvature) - (math.sin(roll) * ACCELERATION_DUE_TO_GRAVITY)
    steering_agrees = roll_compensated_lateral_accel * steering_lateral_accel > 0 and abs(steering_lateral_accel) > ISO_LATERAL_ACCEL

    # Prevent false positives after overriding
    excessive_lat_actuation = False
    self._lat_engaged_counter = self._lat_engaged_counter + 1 if sm['carControl'].latActive and not CS.steeringPressed and sm['vehicleParameters'].valid else 0
    if self._lat_engaged_counter > MIN_ENGAGE_BUFFER:
      if abs(roll_compensated_lateral_accel) > ISO_LATERAL_ACCEL * 2 and steering_agrees:
        excessive_lat_actuation = True

    # deviceMotion acceleration can be noisy due to bad mounting or aliased deviceMotion measurements
    device_motion_valid = abs(CS.aEgo - accel_calibrated) < 2
    self._excessive_counter = self._excessive_counter + 1 if device_motion_valid and (excessive_long_actuation or excessive_lat_actuation) else 0

    excessive_type = None
    if self._excessive_counter > MIN_EXCESSIVE_ACTUATION_COUNT:
      if excessive_long_actuation:
        excessive_type = ExcessiveActuationType.LONGITUDINAL
      else:
        excessive_type = ExcessiveActuationType.LATERAL

    return excessive_type
