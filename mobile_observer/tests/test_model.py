import os
from pathlib import Path

import numpy as np
import pytest

from mobile_observer.core.frame6 import frame_to_model_input
from mobile_observer.core.phone_camera import intrinsics_from_fov, phone_warp_matrix

MODEL = Path(__file__).parents[2] / "openpilot/selfdrive/modeld/models/driving_supercombo.onnx"
real_model = MODEL.exists() and MODEL.stat().st_size > 1_000_000
pytestmark = pytest.mark.skipif(not real_model, reason="pesi LFS non scaricati (python3 lfs.py pull)")


def synthetic_road(w=1280, h=720):
  img = np.full((h, w, 3), 90, np.uint8)
  img[: h // 2] = (150, 180, 230)  # cielo
  for y in range(h // 2, h):  # carreggiata con prospettiva
    half = int((y - h // 2) * 0.9)
    img[y, max(0, w // 2 - half): w // 2 + half] = (70, 70, 75)
  return img


def test_frame6_shape():
  M = phone_warp_matrix(intrinsics_from_fov(1280, 720, 70))
  f = frame_to_model_input(synthetic_road(), M)
  assert f.shape == (6, 128, 256) and f.dtype == np.uint8 and f.std() > 5


def test_model_runs_and_states_advance():
  from mobile_observer.core.runner_onnx import DrivingModel, action_to_command
  m = DrivingModel(str(MODEL))
  f = frame_to_model_input(synthetic_road(), phone_warp_matrix(intrinsics_from_fov(1280, 720, 70)))
  outs = [m.step(f) for _ in range(3)]
  for o in outs:
    assert np.isfinite(o["action"]).all() and np.isfinite(o["plan_mu"]).all()
    assert o["plan_mu"].shape == (33, 15)
  curv, acc = action_to_command(outs[-1]["action"], 15.0)
  assert abs(curv) < 0.2 and abs(acc) < 10
  for i, o in enumerate(outs):
    print("STEP", i, "action", o["action"], "plan[:3]", o["plan_mu"][:3, 3:6].ravel(), "hid_sum", float(np.abs(o["hidden_state"]).sum()),
          "lane_prob", o["lane_lines_prob"][:4])
  diffs = [float(np.abs(outs[i]["hidden_state"] - outs[i + 1]["hidden_state"]).max()) for i in range(2)]
  print("DIFF hidden", diffs)
  print("NOTE hidden diffs", diffs)
  print("ACTION", outs[-1]["action"], "curv", curv, "acc", acc)


def test_diagnostic_dependence():
  """Diagnostica (solo stampe): il modello dipende da immagine e stati?"""
  from mobile_observer.core.runner_onnx import DrivingModel
  M = phone_warp_matrix(intrinsics_from_fov(1280, 720, 70))
  rng = np.random.default_rng(0)
  noise = frame_to_model_input(rng.integers(0, 255, (720, 1280, 3), dtype=np.uint8), M)
  road = frame_to_model_input(synthetic_road(), M)
  a, b = DrivingModel(str(MODEL)), DrivingModel(str(MODEL))
  oa, ob = a.step(road), b.step(noise)
  print("DEP action road", oa["action"], "noise", ob["action"])
  print("DEP plan diff", float(np.abs(oa["plan"] - ob["plan"]).max()), "lane_prob", oa["lane_lines_prob"][:4], ob["lane_lines_prob"][:4])
  before = {k: v.copy() for k, v in a.state.items()}
  a.step(road)
  for k in before:
    print("DEP state", k, "changed by", float(np.abs(a.state[k].astype(np.float32) - before[k].astype(np.float32)).max()),
          "absmax", float(np.abs(a.state[k].astype(np.float32)).max()))
  print("DEP frame6 stats", road.shape, int(road.min()), int(road.max()), float(road.mean()))
