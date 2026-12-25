import random
import numpy as np
import time
import unittest
from unittest import mock

from openpilot.common.test import OpenpilotTestCase
from openpilot.common.parameterized import parameterized
from openpilot.cereal import messaging, log
from opendbc.car.structs import car
from openpilot.selfdrive.locationd.lagd import LateralLagEstimator, retrieve_initial_lag, masked_normalized_cross_correlation, \
                                               BLOCK_NUM_NEEDED, BLOCK_SIZE, MIN_LAT_ACCEL_RANGE, MIN_OKAY_WINDOW_SEC, VERSION, MIN_LAG, MAX_LAG
from openpilot.common.params import Params
from openpilot.common.hardware import PC

MAX_ERR_FRAMES = 1
DT = 0.05
LAGD_MIN_LAG_FRAMES, LAGD_MAX_LAG_FRAMES = int(round(MIN_LAG / DT)), int(round(MAX_LAG / DT))


def get_test_car_params():
  return car.CarParams(carFingerprint="HONDA_CIVIC", steerActuatorDelay=0.1).as_reader()


def process_messages(estimator, lag_frames, n_frames, vego=25.0, rejection_threshold=0.0):
  for i in range(n_frames):
    t = i * estimator.dt
    desired_la = np.cos(10 * t) * 0.3
    actual_la = np.cos(10 * (t - lag_frames * estimator.dt)) * 0.3

    # if sample is masked out, set it to desired value (no lag)
    rejected = random.uniform(0, 1) < rejection_threshold
    if rejected:
      actual_la = desired_la

    desired_cuvature = float(desired_la / (vego ** 2))
    actual_yr = float(actual_la / vego)
    msgs = [
      (t, "carControl", car.CarControl(latActive=not rejected)),
      (t, "carState", car.CarState(vEgo=vego, steeringPressed=False)),
      (t, "controlsState", log.ControlsState(desiredCurvature=desired_cuvature)),
      (t, "deviceMotion", log.DeviceMotion(angularVelocityDevice=log.DeviceMotion.XYZMeasurement(z=actual_yr, valid=True),
                                   posenetOK=True, inputsOK=True)),
      (t, "extrinsicsCalibration", log.ExtrinsicsCalibration(rpyCalib=[0, 0, 0], calStatus=log.ExtrinsicsCalibration.Status.calibrated)),
    ]
    for t, w, m in msgs:
      estimator.handle_log(t, w, m)
    estimator.update_points()
    estimator.update_estimate()


class TestLagd(OpenpilotTestCase):
  def test_read_saved_params(self):
    params = Params()

    CP = get_test_car_params()

    msg = messaging.new_message('lateralDelay')
    msg.lateralDelay.lateralDelayEstimate = random.random()
    msg.lateralDelay.validBlocks = random.randint(1, 10)
    msg.lateralDelay.version = VERSION
    params.put("LiveDelay", msg.to_bytes(), block=True)
    params.put("CarParamsPrevRoute", CP.as_builder().to_bytes(), block=True)

    saved_lag_params = retrieve_initial_lag(params, CP)
    assert saved_lag_params is not None

    lag, valid_blocks = saved_lag_params
    assert lag == msg.lateralDelay.lateralDelayEstimate
    assert valid_blocks == msg.lateralDelay.validBlocks

  def test_read_invalid_saved_params(self, subtests):
    params = Params()

    CP = get_test_car_params()

    for msg_dict in [{'version': 0}, {'status': 'invalid'}, {'validBlocks': 100}]:
      with subtests.test(msg=f"lateralDelay={msg_dict}"):
        msg = messaging.new_message('lateralDelay')
        msg.lateralDelay = msg_dict
        params.put("LiveDelay", msg.to_bytes(), block=True)
        params.put("CarParamsPrevRoute", CP.as_builder().to_bytes(), block=True)
        assert retrieve_initial_lag(params, CP) is None

  def test_ncc(self):
    rng = np.random.default_rng()
    lag_frames = random.randint(1, 19)

    desired_sig = np.sin(np.arange(0.0, 10.0, 0.1))
    actual_sig = np.sin(np.arange(0.0, 10.0, 0.1) - lag_frames * 0.1)
    mask = np.ones(len(desired_sig), dtype=bool)

    corr = masked_normalized_cross_correlation(desired_sig, actual_sig, mask, 200)[len(desired_sig) - 1:len(desired_sig) + 20]
    assert np.argmax(corr) == lag_frames

    # add some noise
    desired_sig += rng.normal(0, 0.05, len(desired_sig))
    actual_sig += rng.normal(0, 0.05, len(actual_sig))
    corr = masked_normalized_cross_correlation(desired_sig, actual_sig, mask, 200)[len(desired_sig) - 1:len(desired_sig) + 20]
    assert np.argmax(corr)  in range(lag_frames - MAX_ERR_FRAMES, lag_frames + MAX_ERR_FRAMES + 1)

    # mask out 40% of the values, and make them noise
    mask = rng.choice([True, False], size=len(desired_sig), p=[0.6, 0.4])
    desired_sig[~mask] = rng.normal(0, 1, size=np.sum(~mask))
    actual_sig[~mask] = rng.normal(0, 1, size=np.sum(~mask))
    corr = masked_normalized_cross_correlation(desired_sig, actual_sig, mask, 200)[len(desired_sig) - 1:len(desired_sig) + 20]
    assert np.argmax(corr) in range(lag_frames - MAX_ERR_FRAMES, lag_frames + MAX_ERR_FRAMES + 1)

  def test_empty_estimator(self):
    mocked_CP = car.CarParams(steerActuatorDelay=0.5)
    estimator = LateralLagEstimator(mocked_CP, DT)
    msg = estimator.get_msg(True)
    assert msg.lateralDelay.status == 'unestimated'
    assert np.allclose(msg.lateralDelay.lateralDelay, estimator.initial_lag)
    assert np.allclose(msg.lateralDelay.lateralDelayEstimate, estimator.initial_lag)
    assert msg.lateralDelay.validBlocks == 0
    assert msg.lateralDelay.calPerc == 0

  @parameterized.expand([LAGD_MIN_LAG_FRAMES, (LAGD_MIN_LAG_FRAMES + LAGD_MAX_LAG_FRAMES) // 2, LAGD_MAX_LAG_FRAMES - 2],
                        ids=lambda lag_frames: f"lag_frames_{lag_frames}")
  def test_estimator_basics(self, lag_frames):
    mocked_CP = car.CarParams(steerActuatorDelay=0.5)
    estimator = LateralLagEstimator(mocked_CP, DT, min_recovery_buffer_sec=0.0, min_yr=0.0)
    process_messages(estimator, lag_frames, int(MIN_OKAY_WINDOW_SEC / DT) + BLOCK_NUM_NEEDED * BLOCK_SIZE)
    msg = estimator.get_msg(True)
    assert msg.lateralDelay.status == 'estimated'
    assert np.allclose(msg.lateralDelay.lateralDelay, lag_frames * DT, atol=0.01)
    assert np.allclose(msg.lateralDelay.lateralDelayEstimate, lag_frames * DT, atol=0.01)
    assert np.allclose(msg.lateralDelay.lateralDelayEstimateStd, 0.0, atol=0.01)
    assert msg.lateralDelay.validBlocks == BLOCK_NUM_NEEDED
    assert msg.lateralDelay.calPerc == 100

  def test_estimator_masking(self):
    mocked_CP, lag_frames = car.CarParams(steerActuatorDelay=0.5), random.randint(LAGD_MIN_LAG_FRAMES, LAGD_MAX_LAG_FRAMES - 1)
    estimator = LateralLagEstimator(mocked_CP, DT, min_recovery_buffer_sec=0.0, min_yr=0.0, min_valid_block_count=1)
    process_messages(estimator, lag_frames, (int(MIN_OKAY_WINDOW_SEC / DT) + BLOCK_SIZE) * 2, rejection_threshold=0.4)
    msg = estimator.get_msg(True)
    assert np.allclose(msg.lateralDelay.lateralDelayEstimate, lag_frames * DT, atol=0.01)
    assert np.allclose(msg.lateralDelay.lateralDelayEstimateStd, 0.0, atol=0.01)
    assert msg.lateralDelay.calPerc == 100

  def test_update_estimate_early_return_insufficient_valid_points(self):
    mocked_CP = car.CarParams(steerActuatorDelay=0.5)
    estimator = LateralLagEstimator(mocked_CP, DT)

    min_valid_points = int(MIN_OKAY_WINDOW_SEC / DT)
    for i in range(min_valid_points - 1):
      t = (i + 1) * DT
      val = float(np.cos(10 * t) * 0.5)
      estimator.points.update(t, val, val, True)

    assert not estimator.points_valid()
    with mock.patch.object(estimator.points, "get", wraps=estimator.points.get) as mock_get, \
         mock.patch("openpilot.selfdrive.locationd.lagd.masked_symmetric_moving_average") as mock_smooth, \
         mock.patch.object(LateralLagEstimator, "actuator_delay") as mock_delay:
      estimator.update_estimate()
      mock_get.assert_not_called()
      mock_smooth.assert_not_called()
      mock_delay.assert_not_called()

  def test_update_estimate_early_return_low_lat_accel_range(self):
    mocked_CP = car.CarParams(steerActuatorDelay=0.5)
    estimator = LateralLagEstimator(mocked_CP, DT)

    min_valid_points = int(MIN_OKAY_WINDOW_SEC / DT)
    low_amp = MIN_LAT_ACCEL_RANGE * 0.25
    for i in range(min_valid_points):
      t = (i + 1) * DT
      val = float(np.cos(10 * t) * low_amp)
      estimator.points.update(t, val, val, True)

    assert estimator.points_valid()
    with mock.patch("openpilot.selfdrive.locationd.lagd.masked_symmetric_moving_average") as mock_smooth, \
         mock.patch.object(LateralLagEstimator, "actuator_delay") as mock_delay:
      estimator.update_estimate()
      mock_smooth.assert_not_called()
      mock_delay.assert_not_called()

  def test_update_estimate_early_return_no_new_valid_points(self):
    mocked_CP = car.CarParams(steerActuatorDelay=0.5)
    estimator = LateralLagEstimator(mocked_CP, DT)

    min_valid_points = int(MIN_OKAY_WINDOW_SEC / DT)
    for i in range(min_valid_points):
      t = (i + 1) * DT
      val = float(np.cos(10 * t) * 0.5)
      estimator.points.update(t, val, val, True)

    estimator.last_estimate_t = estimator.points.times[-1]

    with mock.patch("openpilot.selfdrive.locationd.lagd.masked_symmetric_moving_average") as mock_smooth, \
         mock.patch.object(LateralLagEstimator, "actuator_delay") as mock_delay:
      # No newer timestamps since last_estimate_t (new_values_start_idx == 0)
      estimator.update_estimate()
      mock_smooth.assert_not_called()
      mock_delay.assert_not_called()

      # Newer timestamps exist, but none are marked okay
      for i in range(5):
        t = estimator.last_estimate_t + (i + 1) * DT
        val = float(np.cos(10 * t) * 0.5)
        estimator.points.update(t, val, val, False)
      estimator.update_estimate()
      mock_smooth.assert_not_called()
      mock_delay.assert_not_called()

  @unittest.skipIf(PC, "only on device")
  def test_estimator_performance(self):
    mocked_CP = car.CarParams(steerActuatorDelay=0.5)

    # Benchmark invalid-window fast path
    invalid_estimator = LateralLagEstimator(mocked_CP, DT)
    ds_invalid = []
    for _ in range(1000):
      st = time.perf_counter()
      invalid_estimator.update_points()
      invalid_estimator.update_estimate()
      ds_invalid.append(time.perf_counter() - st)
    assert np.mean(ds_invalid) < DT

    # Benchmark valid-window DSP path (smoothing + cross-correlation FFTs)
    valid_estimator = LateralLagEstimator(mocked_CP, DT, min_recovery_buffer_sec=0.0, min_yr=0.0)
    lag_frames = (LAGD_MIN_LAG_FRAMES + LAGD_MAX_LAG_FRAMES) // 2
    vego = 25.0
    warmup_frames = int(MIN_OKAY_WINDOW_SEC / DT)
    process_messages(valid_estimator, lag_frames, warmup_frames, vego=vego)

    ds_valid = []
    for i in range(warmup_frames, warmup_frames + 1000):
      t = i * DT
      desired_la = np.cos(10 * t) * 0.3
      actual_la = np.cos(10 * (t - lag_frames * DT)) * 0.3
      valid_estimator.t = t
      valid_estimator.desired_curvature = float(desired_la / (vego ** 2))
      valid_estimator.yaw_rate = float(actual_la / vego)
      st = time.perf_counter()
      valid_estimator.update_points()
      valid_estimator.update_estimate()
      ds_valid.append(time.perf_counter() - st)

    assert valid_estimator.last_estimate_t > 0
    assert np.mean(ds_valid) < DT
