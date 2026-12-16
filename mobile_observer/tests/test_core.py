import numpy as np
import pytest

from mobile_observer.core.jsonl_log import JsonlWriter, read_events
from mobile_observer.core.metrics import curvature_vs_yawrate, speed_error
from mobile_observer.core.phone_camera import intrinsics_from_fov, phone_warp_matrix


def test_log_roundtrip(tmp_path):
  p = tmp_path / "a.jsonl"
  with JsonlWriter(p) as w:
    w.write(0.0, "meta", {"device": "x"})
    w.write(0.1, "gps", {"lat": 45.0, "lon": 9.0, "speed": 12.0})
  evs = list(read_events(p))
  assert [e["type"] for e in evs] == ["meta", "gps"]


def test_log_requires_meta_first(tmp_path):
  p = tmp_path / "b.jsonl"
  with JsonlWriter(p) as w:
    w.write(0.0, "gps", {})
  with pytest.raises(ValueError):
    list(read_events(p))


def test_warp_identity_scale():
  K = intrinsics_from_fov(1920, 1080, 70)
  M = phone_warp_matrix(K)
  assert M.shape == (3, 3) and np.isfinite(M).all()
  assert M[0, 0] == pytest.approx(K[0, 0] / 910.0, rel=1e-6)


def test_metrics():
  assert speed_error(np.array([10., 11.]), np.array([10., 10.]))["bias"] == pytest.approx(0.5)
  r = curvature_vs_yawrate(np.array([0.01]), np.array([0.2]), np.array([20.]))
  assert r["mae"] == pytest.approx(0.0)


def test_shadow_straight_constant_speed():
  from mobile_observer.core.shadow_commands import command_from_plan
  plan = np.zeros((33, 15))
  plan[:, 3] = 15.0  # velocità costante, nessuna rotazione
  c = command_from_plan(plan, v_ego=15.0)
  assert abs(c.curvature) < 1e-6 and abs(c.accel) < 0.1 and c.phase == "MANTIENI"


def test_shadow_braking_and_left_turn():
  from mobile_observer.core.shadow_commands import command_from_plan
  from mobile_observer.core.shadow_commands import T_IDXS
  t = np.array(T_IDXS)
  plan = np.zeros((33, 15))
  plan[:, 3] = np.maximum(15.0 - 2.0 * t, 0)  # decelera 2 m/s^2
  plan[:, 6] = -2.0
  plan[:, 11] = 0.02 * t  # yaw cresce -> sinistra
  plan[:, 14] = 0.02
  c = command_from_plan(plan, v_ego=15.0)
  assert c.phase == "FRENA" and c.curvature > 0 and c.steer_wheel_deg > 0
