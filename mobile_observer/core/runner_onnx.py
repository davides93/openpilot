"""Runner ONNX del modello di guida (openpilot 1.0 'driving_supercombo').

Ingressi: new_img [2,6,128,256] u8 (road + wide), desire [8], traffic_convention [1,2],
action_t [1,2], e stati ricorrenti state_img_q / state_desire_q / state_feat_q.
Uscita 'outputs' [1,2580] affettata con OUTPUT_SLICES; l'azione (curvatura scalata, accelerazione)
e' direttamente nello slice 'action'.
"""
import numpy as np

OUTPUT_SLICES = {
  'lane_lines': (0, 528), 'lane_lines_prob': (528, 536), 'road_edges': (536, 800), 'meta': (800, 855),
  'desire_pred': (855, 887), 'pose': (887, 899), 'wide_from_device_euler': (899, 905), 'road_transform': (905, 917),
  'plan': (917, 1907), 'lead': (1907, 2051), 'lead_prob': (2051, 2054), 'desire_state': (2054, 2062),
  'action': (2062, 2066), 'hidden_state': (2066, 2578),
}
PLAN_N, PLAN_W = 33, 15


class DrivingModel:
  def __init__(self, path: str, lhd_traffic_right: bool = True):
    import onnxruntime as ort
    self.s = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
    shapes = {i.name: i.shape for i in self.s.get_inputs()}
    self.state = {n: np.zeros(shapes[n], dtype=np.uint8 if n == "state_img_q" else np.float32)
                  for n in ("state_img_q", "state_desire_q", "state_feat_q")}
    # guida a destra con volante a sinistra (Italia): traffic_convention = [1, 0]
    self.traffic = np.array([[1, 0]] if lhd_traffic_right else [[0, 1]], dtype=np.float32)

  def step(self, frame6: np.ndarray, action_t=(0.35, 0.35)) -> dict:
    """frame6: (6,128,256) u8. Con una sola camera lo stesso frame va su road e wide."""
    new_img = np.stack([frame6, frame6])
    out = self.s.run(None, {
      "new_img": new_img, "desire": np.zeros(8, np.float32), "traffic_convention": self.traffic,
      "action_t": np.array([action_t], dtype=np.float32), **self.state})
    names = [o.name for o in self.s.get_outputs()]
    res = dict(zip(names, out, strict=True))
    for n in self.state:
      self.state[n] = res[f"next_{n}"]
    flat = res["outputs"][0]
    parsed = {k: flat[a:b] for k, (a, b) in OUTPUT_SLICES.items()}
    parsed["plan_mu"] = parsed["plan"][:PLAN_N * PLAN_W].reshape(PLAN_N, PLAN_W)
    return parsed


def action_to_command(action: np.ndarray, v_ego: float) -> tuple[float, float]:
  """Come modeld.py: curvatura = a[0] / max(2.5, v)^2, accelerazione = a[1]."""
  return float(action[0] / max(2.5, v_ego) ** 2), float(action[1])
