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
