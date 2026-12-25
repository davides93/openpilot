from unittest import mock
import warnings

import numpy as np
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.locationd.torqued import MIN_BUCKET_POINTS, STEER_BUCKET_BOUNDS, TorqueEstimator


def make_torque_cp():
  cp = car.CarParams.new_message()
  cp.brand = "toyota"
  cp.carFingerprint = "TEST_CAR"
  cp.lateralTuning.init('torque')
  cp.lateralTuning.torque.latAccelFactor = 2.0
  cp.lateralTuning.torque.friction = 0.2
  return cp.as_reader()


def populate_valid_estimator(est: TorqueEstimator) -> None:
  rng = np.random.default_rng(0)
  for (low, high), min_pts in zip(STEER_BUCKET_BOUNDS, MIN_BUCKET_POINTS, strict=True):
    pts = int(min_pts * 2)
    xs = rng.uniform(low, high, pts)
    ys = 2.0 * xs + rng.normal(scale=0.1, size=pts)
    for x, y in zip(xs, ys, strict=True):
      est.filtered_points.add_point(float(x), float(y))


class TestTorqued(OpenpilotTestCase):
  def test_cal_percent(self):
    est = TorqueEstimator(car.CarParams())
    msg = est.get_msg()
    assert msg.lateralTorqueParameters.calPerc == 0

    for (low, high), min_pts in zip(est.filtered_points.buckets.keys(),
                                    est.filtered_points.buckets_min_points.values(), strict=True):
      for _ in range(int(min_pts)):
        est.filtered_points.add_point((low + high) / 2.0, 0.0)

    # enough bucket points, but not enough total points
    msg = est.get_msg()
    assert msg.lateralTorqueParameters.calPerc == (len(est.filtered_points) / est.min_points_total * 100 + 100) / 2

    # add enough points to bucket with most capacity
    key = list(est.filtered_points.buckets)[0]
    for _ in range(est.min_points_total - len(est.filtered_points)):
      est.filtered_points.add_point((key[0] + key[1]) / 2.0, 0.0)

    msg = est.get_msg()
    assert msg.lateralTorqueParameters.calPerc == 100

  def test_idle_get_msg_skips_svd(self):
    est = TorqueEstimator(make_torque_cp())
    populate_valid_estimator(est)

    first_msg = est.get_msg()
    first_ltp = first_msg.lateralTorqueParameters
    assert first_ltp.valid
    assert not est.filtered_points.dirty
    decay_after_first = est.decay

    with mock.patch.object(est, 'estimate_params', wraps=est.estimate_params) as mock_est:
      for _ in range(5):
        idle_msg = est.get_msg()
        idle_ltp = idle_msg.lateralTorqueParameters
        assert idle_ltp.valid
        assert idle_ltp.latAccelFactorRaw == first_ltp.latAccelFactorRaw
        assert idle_ltp.latAccelOffsetRaw == first_ltp.latAccelOffsetRaw
        assert idle_ltp.frictionCoefficientRaw == first_ltp.frictionCoefficientRaw
        assert est.decay == decay_after_first
      assert mock_est.call_count == 0

      # Out-of-bounds point should not mark buckets dirty or trigger SVD
      est.filtered_points.add_point(1.0, 0.0)
      assert not est.filtered_points.dirty
      est.get_msg()
      assert mock_est.call_count == 0

      # New in-bounds point should mark buckets dirty and trigger a single SVD
      est.filtered_points.add_point(0.15, 0.3)
      assert est.filtered_points.dirty
      updated_msg = est.get_msg()
      assert updated_msg.lateralTorqueParameters.valid
      assert not est.filtered_points.dirty
      assert mock_est.call_count == 1
      assert est.decay > decay_after_first

  def test_cache_restore_skips_idle_svd(self):
    cp = make_torque_cp()
    est = TorqueEstimator(cp)
    populate_valid_estimator(est)
    cached_msg = est.get_msg(with_points=True)
    cached_ltp = cached_msg.lateralTorqueParameters
    assert cached_ltp.valid

    params = Params()
    params.put("CarParamsPrevRoute", cp.as_builder().to_bytes(), block=True)
    params.put("LiveTorqueParameters", cached_msg.to_bytes(), block=True)

    restored = TorqueEstimator(cp)
    assert restored.valid
    assert not restored.filtered_points.dirty

    with mock.patch.object(restored, 'estimate_params', wraps=restored.estimate_params) as mock_est:
      msg = restored.get_msg()
      ltp = msg.lateralTorqueParameters
      assert mock_est.call_count == 0
      assert ltp.valid
      assert np.isclose(ltp.latAccelFactorRaw, cached_ltp.latAccelFactorRaw)
      assert np.isclose(ltp.latAccelOffsetRaw, cached_ltp.latAccelOffsetRaw)
      assert np.isclose(ltp.frictionCoefficientRaw, cached_ltp.frictionCoefficientRaw)
      assert np.isclose(ltp.decay, cached_ltp.decay)

      restored.filtered_points.add_point(0.15, 0.3)
      restored.get_msg()
      assert mock_est.call_count == 1

  def test_invalid_estimate_resets_state(self):
    for bad_estimate in ((np.nan, 0.0, 0.1), (None, None, None)):
      est = TorqueEstimator(make_torque_cp())
      populate_valid_estimator(est)
      valid_msg = est.get_msg()
      assert valid_msg.lateralTorqueParameters.valid
      resets_before = est.resets

      est.filtered_points.add_point(0.15, 0.3)
      with mock.patch.object(est, 'estimate_params', return_value=bad_estimate):
        msg = est.get_msg()
        ltp = msg.lateralTorqueParameters
        assert not ltp.valid
        assert ltp.latAccelFactorRaw == 0.0
        assert ltp.latAccelOffsetRaw == 0.0
        assert ltp.frictionCoefficientRaw == 0.0
        assert est.resets == resets_before + 1.0
        assert not est.filtered_points.dirty
        assert len(est.filtered_points) == 0

  def test_cache_message_reuse_without_warning(self):
    est = TorqueEstimator(make_torque_cp())
    populate_valid_estimator(est)

    with warnings.catch_warnings():
      warnings.simplefilter("error")
      msg = est.get_msg(valid=True, with_points=False)
      pub_bytes = msg.to_bytes()
      msg.clear_write_flag()
      msg.lateralTorqueParameters.points = est.filtered_points.get_points()[:, [0, 2]].tolist()
      cache_bytes = msg.to_bytes()

    with log.Event.from_bytes(pub_bytes) as pub_evt:
      assert len(pub_evt.lateralTorqueParameters.points) == 0
      assert pub_evt.lateralTorqueParameters.valid

    with log.Event.from_bytes(cache_bytes) as cache_evt:
      assert len(cache_evt.lateralTorqueParameters.points) == len(est.filtered_points)
      assert cache_evt.lateralTorqueParameters.valid

