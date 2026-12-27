import numpy as np
import pytest

from mobile_observer.core.lead_follow import (
  LEAD_PROB_START, LEAD_START, PLAN_START, Lead, LeadTracker, combine, lead_accel, lead_from_outputs, safe_obstacle_distance,
)

# Casi noti. Gli stessi numeri sono nel test Kotlin LeadFollowTest.
CASES = [
  # (v_ego, d_rel, v_lead, atteso approssimato)
  (15.0, 30.0, 0.0, -3.5),   # auto ferma a 30 m a 54 km/h: frenata massima
  (15.0, 60.0, 15.0, None),  # stessa velocita' a 60 m: nessuna frenata (accel > 0)
  (7.5, 3.5, 7.5, -1.7),     # traffico lento, auto a 3,5 m
  (7.5, 20.0, 7.5, None),    # stessa velocita' a 20 m (> 6 + 1,45*7,5 = 16,9): nessuna frenata
  (25.0, 40.0, 25.0, -0.28), # 90 km/h a 40 m (1,6 s) alla stessa velocita': distanza di sicurezza 42,3 m, frenata lieve
]


def test_safe_distance_matches_openpilot_formula():
  assert safe_obstacle_distance(0.0) == pytest.approx(6.0)
  assert safe_obstacle_distance(10.0) == pytest.approx(100 / 5 + 14.5 + 6)


@pytest.mark.parametrize("v_ego,d,v_l,expected", CASES)
def test_known_cases(v_ego, d, v_l, expected):
  a = lead_accel(Lead(d, v_l, 0.99), v_ego)
  if expected is None:
    assert a > 0.0
  else:
    assert a == pytest.approx(expected, abs=0.1)


def test_no_phantom_braking_without_lead():
  assert combine(0.1, None, 15.0) == (0.1, "modello")


def test_tracker_needs_consecutive_frames():
  t = LeadTracker()
  lead = Lead(10.0, 0.0, 0.9)
  assert t.update(lead) is None and t.update(lead) is None
  assert t.update(lead) is lead
  assert t.update(None) is None
  assert t.update(lead) is None  # il conteggio riparte


def test_combine_takes_minimum():
  lead = Lead(30.0, 0.0, 0.9)
  a, src = combine(0.2, lead, 15.0)
  assert src == "auto davanti" and a < -3.0
  a, src = combine(-5.0, Lead(60.0, 15.0, 0.9), 15.0)
  assert src == "modello" and a == -5.0


def _outputs(prob_logit, x, v, model_v):
  o = np.zeros(2580, np.float32)
  o[LEAD_PROB_START] = prob_logit
  o[LEAD_START] = x
  o[LEAD_START + 2] = v
  o[PLAN_START + 3] = model_v
  return o


def test_lead_from_outputs_threshold_and_geometry():
  assert lead_from_outputs(_outputs(-1.0, 20, 5, 5), 7.0) is None       # prob < 0,5
  assert lead_from_outputs(_outputs(2.0, -1, 5, 5), 7.0) is None        # distanza non valida
  lead = lead_from_outputs(_outputs(2.0, 21.52, 4.0, 6.0), 7.0)
  assert lead is not None
  assert lead.d_rel == pytest.approx(20.0) and lead.v_lead == pytest.approx(5.0)  # 7 + (4 - 6)


def test_indices_match_model_output_slices():
  """Gli indici usati da Python e Kotlin coincidono con output_slices letti dal modello (driving_supercombo.onnx)."""
  from mobile_observer.core.runner_onnx import OUTPUT_SLICES
  assert OUTPUT_SLICES["lead"][0] == LEAD_START
  assert OUTPUT_SLICES["lead_prob"][0] == LEAD_PROB_START
  assert OUTPUT_SLICES["plan"][0] == PLAN_START
