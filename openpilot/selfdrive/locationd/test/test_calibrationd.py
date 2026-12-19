import random

import numpy as np

from openpilot.common.test import OpenpilotTestCase
import openpilot.cereal.messaging as messaging
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.selfdrive.locationd.calibrationd import Calibrator, INPUTS_NEEDED, INPUTS_WANTED, BLOCK_SIZE, MIN_SPEED_FILTER, \
                                                         MAX_YAW_RATE_FILTER, SMOOTH_CYCLES, HEIGHT_INIT, MAX_ALLOWED_PITCH_SPREAD, \
                                                         MAX_ALLOWED_YAW_SPREAD, PITCH_LIMITS, YAW_LIMITS, PITCH_ENTRY_LIMITS, \
                                                         YAW_ENTRY_LIMITS, HYSTERESIS_MARGIN


def process_messages(c, cam_odo_calib, cycles,
                     cam_odo_speed=MIN_SPEED_FILTER + 1,
                     carstate_speed=MIN_SPEED_FILTER + 1,
                     cam_odo_yr=0.0,
                     cam_odo_speed_std=1e-3,
                     cam_odo_height_std=1e-3):
  old_rpy_weight_prev = 0.0
  for _ in range(cycles):
    assert (old_rpy_weight_prev - c.old_rpy_weight < 1/SMOOTH_CYCLES + 1e-3)
    old_rpy_weight_prev = c.old_rpy_weight
    c.handle_v_ego(carstate_speed)
    c.handle_cam_odom([cam_odo_speed,
                       np.sin(cam_odo_calib[2]) * cam_odo_speed,
                       -np.sin(cam_odo_calib[1]) * cam_odo_speed],
                        [0.0, 0.0, cam_odo_yr],
                        [0.0, 0.0, 0.0],
                        [cam_odo_speed_std, cam_odo_speed_std, cam_odo_speed_std],
                        [0.0, 0.0, HEIGHT_INIT.item()],
                        [cam_odo_height_std, cam_odo_height_std, cam_odo_height_std])

class TestCalibrationd(OpenpilotTestCase):

  def test_read_saved_params(self):
    msg = messaging.new_message('extrinsicsCalibration')
    msg.extrinsicsCalibration.validBlocks = random.randint(1, 10)
    msg.extrinsicsCalibration.rpyCalib = [random.random() for _ in range(3)]
    msg.extrinsicsCalibration.height = [random.random() for _ in range(1)]
    Params().put("CalibrationParams", msg.to_bytes(), block=True)
    c = Calibrator(param_put=True)

    np.testing.assert_allclose(msg.extrinsicsCalibration.rpyCalib, c.rpy)
    np.testing.assert_allclose(msg.extrinsicsCalibration.height, c.height)
    assert msg.extrinsicsCalibration.validBlocks == c.valid_blocks


  def test_calibration_basics(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * (INPUTS_WANTED + 1))
    assert c.valid_blocks == INPUTS_WANTED
    np.testing.assert_allclose(c.rpy, np.zeros(3))
    np.testing.assert_allclose(c.height, HEIGHT_INIT)
    c.reset()


  def test_calibration_low_speed_reject(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED, cam_odo_speed=MIN_SPEED_FILTER - 1)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED, carstate_speed=MIN_SPEED_FILTER - 1)
    assert c.valid_blocks == 0
    np.testing.assert_allclose(c.rpy, np.zeros(3))
    np.testing.assert_allclose(c.height, HEIGHT_INIT)


  def test_calibration_yaw_rate_reject(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED, cam_odo_yr=MAX_YAW_RATE_FILTER)
    assert c.valid_blocks == 0
    np.testing.assert_allclose(c.rpy, np.zeros(3))
    np.testing.assert_allclose(c.height, HEIGHT_INIT)


  def test_calibration_speed_std_reject(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED, cam_odo_speed_std=1e3)
    assert c.valid_blocks == INPUTS_NEEDED
    np.testing.assert_allclose(c.rpy, np.zeros(3))


  def test_calibration_speed_std_height_reject(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED, cam_odo_height_std=1e3)
    assert c.valid_blocks == INPUTS_NEEDED
    np.testing.assert_allclose(c.rpy, np.zeros(3))


  def test_calibration_auto_reset(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * (INPUTS_NEEDED + 1))
    assert c.valid_blocks == INPUTS_NEEDED
    np.testing.assert_allclose(c.rpy, [0.0, 0.0, 0.0], atol=1e-3)
    process_messages(c, [0.0, MAX_ALLOWED_PITCH_SPREAD*0.9, MAX_ALLOWED_YAW_SPREAD*0.9], BLOCK_SIZE + 10)
    assert c.valid_blocks == INPUTS_NEEDED + 1
    assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated

    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * (INPUTS_NEEDED + 1))
    assert c.valid_blocks == INPUTS_NEEDED
    np.testing.assert_allclose(c.rpy, [0.0, 0.0, 0.0])
    process_messages(c, [0.0, MAX_ALLOWED_PITCH_SPREAD*1.1, 0.0], BLOCK_SIZE + 10)
    assert c.valid_blocks == 0
    assert c.cal_status == log.ExtrinsicsCalibration.Status.recalibrating
    np.testing.assert_allclose(c.rpy, [0.0, MAX_ALLOWED_PITCH_SPREAD*1.1, 0.0], atol=1e-2)

    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * (INPUTS_NEEDED + 1))
    assert c.valid_blocks == INPUTS_NEEDED
    np.testing.assert_allclose(c.rpy, [0.0, 0.0, 0.0])
    process_messages(c, [0.0, 0.0, MAX_ALLOWED_YAW_SPREAD*1.1], BLOCK_SIZE + 10)
    assert c.valid_blocks == 0
    assert c.cal_status == log.ExtrinsicsCalibration.Status.recalibrating
    np.testing.assert_allclose(c.rpy, [0.0, 0.0, MAX_ALLOWED_YAW_SPREAD*1.1], atol=1e-2)


  def test_calibration_hysteresis_no_yaw_boundary_flap(self):
    c = Calibrator(param_put=False)
    # Seed and fill INPUTS_NEEDED blocks near the ~3.96 deg yaw boundary
    boundary_yaw = float(YAW_LIMITS[1])
    process_messages(c, [0.0, 0.0, boundary_yaw - np.radians(0.05)], BLOCK_SIZE * (INPUTS_NEEDED + 1))
    assert c.valid_blocks >= INPUTS_NEEDED
    assert c.cal_status == log.ExtrinsicsCalibration.Status.invalid

    # Oscillate around the outer yaw boundary across repeated update cycles; status must not flap
    statuses = []
    for i in range(10):
      delta = np.radians(0.1) if i % 2 == 0 else -np.radians(0.1)
      c.rpys[:c.valid_blocks, 2] = boundary_yaw + delta
      c.update_status()
      statuses.append(c.cal_status)
    assert all(s == log.ExtrinsicsCalibration.Status.invalid for s in statuses)


  def test_calibration_hysteresis_transitions(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * (INPUTS_NEEDED + 1))
    assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated

    # Drift into the yaw hysteresis deadband (between entry and outer limits): must stay calibrated
    yaw_deadband = float(YAW_ENTRY_LIMITS[1] + 0.5 * HYSTERESIS_MARGIN)
    c.rpys[:c.valid_blocks] = [0.0, 0.0, yaw_deadband]
    c.update_status()
    assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated

    # Drift past outer yaw limit: must transition to invalid
    c.rpys[:c.valid_blocks] = [0.0, 0.0, float(YAW_LIMITS[1]) + np.radians(0.1)]
    c.update_status()
    assert c.cal_status == log.ExtrinsicsCalibration.Status.invalid

    # Return into the deadband: must stay invalid (no flapping)
    c.rpys[:c.valid_blocks] = [0.0, 0.0, yaw_deadband]
    c.update_status()
    assert c.cal_status == log.ExtrinsicsCalibration.Status.invalid

    # Return inside stricter entry band: must recover to calibrated
    c.rpys[:c.valid_blocks] = [0.0, 0.0, float(YAW_ENTRY_LIMITS[1]) - np.radians(0.1)]
    c.update_status()
    assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated

    # Repeat for pitch limits: stay calibrated in deadband, exit on outer limit, stay invalid in deadband, recover inside entry
    pitch_deadband = float(PITCH_ENTRY_LIMITS[0] - 0.5 * HYSTERESIS_MARGIN)
    c.rpys[:c.valid_blocks] = [0.0, pitch_deadband, 0.0]
    c.update_status()
    assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated

    c.rpys[:c.valid_blocks] = [0.0, float(PITCH_LIMITS[0]) - np.radians(0.1), 0.0]
    c.update_status()
    assert c.cal_status == log.ExtrinsicsCalibration.Status.invalid

    c.rpys[:c.valid_blocks] = [0.0, pitch_deadband, 0.0]
    c.update_status()
    assert c.cal_status == log.ExtrinsicsCalibration.Status.invalid

    c.rpys[:c.valid_blocks] = [0.0, float(PITCH_ENTRY_LIMITS[0]) + np.radians(0.1), 0.0]
    c.update_status()
    assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated


  def test_cached_params_hysteresis_and_backward_compat(self):
    yaw_deadband = float(YAW_ENTRY_LIMITS[1] + 0.5 * HYSTERESIS_MARGIN)

    def write_cached(cal_status, rpy):
      msg = messaging.new_message('extrinsicsCalibration')
      msg.extrinsicsCalibration.validBlocks = INPUTS_NEEDED
      msg.extrinsicsCalibration.calStatus = cal_status
      msg.extrinsicsCalibration.rpyCalib = rpy
      msg.extrinsicsCalibration.height = [HEIGHT_INIT.item()]
      Params().put("CalibrationParams", msg.to_bytes(), block=True)

    # Prior calibrated params in deadband (without pauseReason set) stay calibrated on startup
    write_cached(log.ExtrinsicsCalibration.Status.calibrated, [0.0, 0.0, yaw_deadband])
    c = Calibrator(param_put=True)
    assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated
    assert c.pause_reason == log.ExtrinsicsCalibration.PauseReason.none

    # Prior invalid params in deadband stay invalid on startup
    write_cached(log.ExtrinsicsCalibration.Status.invalid, [0.0, 0.0, yaw_deadband])
    c = Calibrator(param_put=True)
    assert c.cal_status == log.ExtrinsicsCalibration.Status.invalid

    # Prior calibrated params outside outer limits evaluate as invalid on startup
    write_cached(log.ExtrinsicsCalibration.Status.calibrated, [0.0, 0.0, float(YAW_LIMITS[1] + np.radians(0.1))])
    c = Calibrator(param_put=True)
    assert c.cal_status == log.ExtrinsicsCalibration.Status.invalid


  def test_calibration_pause_reasons(self):
    c = Calibrator(param_put=False)
    assert c.pause_reason == log.ExtrinsicsCalibration.PauseReason.none

    # Below minimum speed -> lowSpeed
    process_messages(c, [0.0, 0.0, 0.0], 1, carstate_speed=MIN_SPEED_FILTER - 1)
    assert c.pause_reason == log.ExtrinsicsCalibration.PauseReason.lowSpeed
    assert c.get_msg(True).extrinsicsCalibration.pauseReason == log.ExtrinsicsCalibration.PauseReason.lowSpeed

    # Turning above MAX_YAW_RATE_FILTER -> turning
    process_messages(c, [0.0, 0.0, 0.0], 1, carstate_speed=MIN_SPEED_FILTER + 1, cam_odo_yr=MAX_YAW_RATE_FILTER)
    assert c.pause_reason == log.ExtrinsicsCalibration.PauseReason.turning
    assert c.get_msg(True).extrinsicsCalibration.pauseReason == log.ExtrinsicsCalibration.PauseReason.turning

    # Visual odometry speed drop while car speed is above min -> highVariance
    process_messages(c, [0.0, 0.0, 0.0], 1, carstate_speed=MIN_SPEED_FILTER + 1, cam_odo_speed=MIN_SPEED_FILTER - 1)
    assert c.pause_reason == log.ExtrinsicsCalibration.PauseReason.highVariance
    assert c.get_msg(True).extrinsicsCalibration.pauseReason == log.ExtrinsicsCalibration.PauseReason.highVariance

    # Valid frames clear pauseReason to none
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * (INPUTS_NEEDED + 1))
    assert c.pause_reason == log.ExtrinsicsCalibration.PauseReason.none
    assert c.get_msg(True).extrinsicsCalibration.pauseReason == log.ExtrinsicsCalibration.PauseReason.none

    # High odometry variance after calibration -> highVariance
    process_messages(c, [0.0, 0.0, 0.0], 1, cam_odo_speed_std=1e3)
    assert c.pause_reason == log.ExtrinsicsCalibration.PauseReason.highVariance
    process_messages(c, [0.0, 0.0, 0.0], 1, cam_odo_height_std=1e3)
    assert c.pause_reason == log.ExtrinsicsCalibration.PauseReason.highVariance

    # not_car always publishes PauseReason.none
    c.not_car = True
    assert c.get_msg(True).extrinsicsCalibration.pauseReason == log.ExtrinsicsCalibration.PauseReason.none
