"""Metriche offline di confronto modello vs realtà (GPS/IMU)."""
import numpy as np


def speed_error(model_speed: np.ndarray, gps_speed: np.ndarray) -> dict:
  """Errore tra velocità prevista dal plan (m/s) e velocità GPS, campioni allineati."""
  e = np.asarray(model_speed, float) - np.asarray(gps_speed, float)
  return {"mae": float(np.mean(np.abs(e))), "bias": float(np.mean(e)), "p95": float(np.percentile(np.abs(e), 95))}


def curvature_vs_yawrate(pred_curv: np.ndarray, yaw_rate: np.ndarray, speed: np.ndarray, min_speed: float = 3.0) -> dict:
  """Confronta curvatura prevista (1/m) con yaw_rate/v dell'IMU; ignora velocità basse."""
  v = np.asarray(speed, float)
  m = v > min_speed
  if not m.any():
    return {"n": 0, "mae": float("nan")}
  real = np.asarray(yaw_rate, float)[m] / v[m]
  e = np.asarray(pred_curv, float)[m] - real
  return {"n": int(m.sum()), "mae": float(np.mean(np.abs(e))), "bias": float(np.mean(e))}
