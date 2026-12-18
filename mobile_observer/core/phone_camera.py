"""Matrice di warp per camera di smartphone verso il frame virtuale del modello.

Riusa get_warp_matrix di openpilot: il telefono fornisce solo intrinseche
(focale/centro ottico in pixel del frame registrato) e angoli di calibrazione.
"""
import numpy as np

from openpilot.common.transformations.model import get_warp_matrix


def intrinsics_from_fov(width: int, height: int, hfov_deg: float) -> np.ndarray:
  """Stima grezza delle intrinseche da FOV orizzontale (da sostituire con calibrazione reale)."""
  f = (width / 2) / np.tan(np.radians(hfov_deg) / 2)
  return np.array([[f, 0, width / 2], [0, f, height / 2], [0, 0, 1]], dtype=np.float64)


def phone_warp_matrix(intrinsics: np.ndarray, rpy_calib=(0.0, 0.0, 0.0), wide: bool = False) -> np.ndarray:
  return get_warp_matrix(np.asarray(rpy_calib, dtype=np.float64), intrinsics, wide)
