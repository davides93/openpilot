"""Auto davanti -> accelerazione di frenata (solo shadow mode, nessun comando al veicolo).

Riferimento: selfdrive/controls/radard.py (lead dal modello di visione) e
selfdrive/controls/lib/longitudinal_mpc_lib/long_mpc.py (distanza di sicurezza). In openpilot il piano
longitudinale prende il minimo tra MPC (che considera il lead), cruise e accelerazione del modello; l'app
mostrava solo quest'ultima.

NON e' l'MPC di openpilot (acados non e' eseguibile su telefono): usa la sua stessa distanza di sicurezza
e riporta il divario a zero su un orizzonte fisso. Per la fedelta' completa si rieseguono i log con l'MPC vero.
Il codice Kotlin (LeadFollow.kt) e' una copia di questo file: i test condividono gli stessi numeri.
"""
from dataclasses import dataclass

import numpy as np

# long_mpc.py
STOP_DISTANCE = 6.0
COMFORT_BRAKE = 2.5
T_FOLLOW = 1.45  # personalita' standard (get_T_FOLLOW)
# radard.py
RADAR_TO_CAMERA = 1.52
LEAD_PROB_MIN = 0.5
# limiti di accelerazione di openpilot (opendbc car.interfaces)
ACCEL_MIN = -3.5
ACCEL_MAX = 2.0
# scelte dell'app (non di openpilot): orizzonte per chiudere il divario e filtro anti frenata fantasma
HORIZON_S = 4.0
MIN_CONSECUTIVE_FRAMES = 3
MAX_LEAD_DISTANCE = 120.0

LEAD_START, LEAD_MU_LEN = 1907, 72   # slice 'lead': mu (3 selezioni x 6 tempi x 4: x, y, v, a), poi le deviazioni
LEAD_PROB_START = 2051               # 3 logit (offset 0, 2, 4 s)
PLAN_START = 917                     # piano (33 x 15): velocita' x all'indice 3


@dataclass
class Lead:
  d_rel: float   # m, dal paraurti
  v_lead: float  # m/s
  prob: float


def sigmoid(x: float) -> float:
  return 1.0 / (1.0 + float(np.exp(-np.clip(x, -50, 50))))


def lead_from_outputs(outputs: np.ndarray, v_ego: float) -> "Lead | None":
  """outputs: vettore 'outputs' del modello (2580). Come radard.get_RadarState_from_vision, selezione 0."""
  prob = sigmoid(float(outputs[LEAD_PROB_START]))
  if prob <= LEAD_PROB_MIN:
    return None
  mu = outputs[LEAD_START:LEAD_START + LEAD_MU_LEN].reshape(3, 6, 4)
  x0, v0 = float(mu[0, 0, 0]), float(mu[0, 0, 2])
  model_v_ego = float(outputs[PLAN_START + 3])
  d_rel = x0 - RADAR_TO_CAMERA
  v_lead = max(0.0, v_ego + (v0 - model_v_ego))
  if not np.isfinite(d_rel) or d_rel <= 0.0 or d_rel > MAX_LEAD_DISTANCE:
    return None
  return Lead(d_rel, v_lead, prob)


def safe_obstacle_distance(v_ego: float) -> float:
  return v_ego ** 2 / (2 * COMFORT_BRAKE) + T_FOLLOW * v_ego + STOP_DISTANCE


def lead_accel(lead: Lead, v_ego: float) -> float:
  """Accelerazione che riporta a zero in HORIZON_S il margine rispetto alla distanza di sicurezza.
  Il margine e' calcolato come in long_mpc: ostacolo = d + v_lead^2/(2*COMFORT_BRAKE)."""
  gap = (lead.d_rel + lead.v_lead ** 2 / (2 * COMFORT_BRAKE)) - safe_obstacle_distance(v_ego)
  a = 2.0 * (gap + (lead.v_lead - v_ego) * HORIZON_S) / HORIZON_S ** 2
  return float(np.clip(a, ACCEL_MIN, ACCEL_MAX))


class LeadTracker:
  """Anti frenata fantasma: il lead conta solo dopo MIN_CONSECUTIVE_FRAMES frame consecutivi."""

  def __init__(self):
    self.count = 0

  def update(self, lead: "Lead | None") -> "Lead | None":
    self.count = self.count + 1 if lead is not None else 0
    return lead if self.count >= MIN_CONSECUTIVE_FRAMES else None


def combine(model_accel: float, lead: "Lead | None", v_ego: float) -> tuple[float, str]:
  """min(accelerazione del modello, accelerazione per l'auto davanti), come longitudinal_planner."""
  if lead is None:
    return model_accel, "modello"
  a_lead = lead_accel(lead, v_ego)
  return (a_lead, "auto davanti") if a_lead < model_accel else (model_accel, "modello")
