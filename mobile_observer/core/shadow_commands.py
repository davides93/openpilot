"""Modalità shadow: converte l'output del modello nei comandi che openpilot darebbe.

Nessun comando viene mai inviato al veicolo: servono solo per l'overlay e le metriche.
Logica allineata a get_action_from_model (selfdrive/modeld/modeld.py).
"""
from dataclasses import dataclass

import numpy as np

# Copie autonome (senza dipendenze di sistema) di selfdrive/controls/lib/drive_helpers.py
# e selfdrive/modeld/constants.py, allineate a openpilot 1.0. Se cambiano upstream, aggiornare qui.
DT_MDL = 0.05
MIN_SPEED = 1.0
MIN_STABLE_DELAY = 0.3
LONG_SMOOTH_SECONDS = 0.3
MIN_LAT_CONTROL_SPEED = 0.3
T_IDXS = [10.0 * (i / 32) ** 2 for i in range(33)]


class Plan:
  VELOCITY = slice(3, 6)
  ACCELERATION = slice(6, 9)
  T_FROM_CURRENT_EULER = slice(9, 12)
  ORIENTATION_RATE = slice(12, 15)


def should_stop(v_ego, a_target):
  return bool(v_ego < 0.3 and a_target < 0.1)


def smooth_value(val, prev_val, tau, dt=DT_MDL):
  alpha = 1 - np.exp(-dt / tau) if tau > 0 else 1
  return alpha * val + (1 - alpha) * prev_val


def get_accel_from_plan(speeds, accels, t_idxs, action_t=DT_MDL):
  v_now, a_now = speeds[0], accels[0]
  if action_t < MIN_STABLE_DELAY:
    v_target = v_now + (action_t / MIN_STABLE_DELAY) * (np.interp(MIN_STABLE_DELAY, t_idxs, speeds) - v_now)
  else:
    v_target = np.interp(action_t, t_idxs, speeds)
  return 2 * (v_target - v_now) / action_t - a_now


def get_curvature_from_plan(yaws, yaw_rates, t_idxs, vego, action_t):
  if action_t < MIN_STABLE_DELAY:
    psi_target = (action_t / MIN_STABLE_DELAY) * np.interp(MIN_STABLE_DELAY, t_idxs, yaws)
  else:
    psi_target = np.interp(action_t, t_idxs, yaws)
  vego = max(vego, MIN_SPEED)
  return 2 * psi_target / (vego * action_t) - yaw_rates[0] / vego


@dataclass
class VehicleGeometry:
  """Geometria usata solo per mostrare l'angolo volante. Valori Clio V NON verificati: da misurare/confermare."""
  wheelbase: float = 2.583
  steer_ratio: float = 14.5


@dataclass
class ShadowCommand:
  curvature: float  # 1/m, positivo = sinistra (convenzione openpilot)
  accel: float  # m/s^2
  should_stop: bool
  steer_wheel_deg: float  # angolo volante equivalente (cinematico)

  @property
  def phase(self) -> str:
    if self.should_stop:
      return "STOP"
    return "FRENA" if self.accel < -0.3 else "ACCELERA" if self.accel > 0.3 else "MANTIENI"


def command_from_plan(plan: np.ndarray, v_ego: float, prev: "ShadowCommand | None" = None,
                      lat_action_t: float = 0.35, long_action_t: float = 0.35,
                      geom: VehicleGeometry | None = None) -> ShadowCommand:
  """plan: array (33, 15) del modello (ipotesi selezionata)."""
  if geom is None:
    geom = VehicleGeometry()
  accel = get_accel_from_plan(plan[:, Plan.VELOCITY][:, 0], plan[:, Plan.ACCELERATION][:, 0], T_IDXS, action_t=long_action_t)
  curv = get_curvature_from_plan(plan[:, Plan.T_FROM_CURRENT_EULER][:, 2], plan[:, Plan.ORIENTATION_RATE][:, 2],
                                 T_IDXS, v_ego, lat_action_t)
  stop = should_stop(v_ego, accel)
  if prev is not None:
    accel = smooth_value(accel, prev.accel, LONG_SMOOTH_SECONDS)
    if v_ego <= MIN_LAT_CONTROL_SPEED:
      curv = prev.curvature
  steer = float(np.degrees(np.arctan(curv * geom.wheelbase)) * geom.steer_ratio)
  return ShadowCommand(float(curv), float(accel), bool(stop), steer)
