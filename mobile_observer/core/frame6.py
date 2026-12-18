"""Da immagine RGB del telefono al tensore a 6 canali (128x256) atteso dal modello.

Il frame virtuale del modello e' 512x256 (YUV420); i 6 canali sono Y a 4 sotto-campioni
(0::2,0::2 / 1::2,0::2 / 0::2,1::2 / 1::2,1::2) piu' U e V (128x256 ciascuno).
M = get_warp_matrix(...): mappa pixel del frame modello -> pixel della camera.
"""
import numpy as np

W, H = 512, 256


def warp_rgb(rgb: np.ndarray, M: np.ndarray) -> np.ndarray:
  """Campionamento bilineare inverso: ritorna (H, W, 3) float32 in [0, 255]."""
  ys, xs = np.mgrid[0:H, 0:W].astype(np.float64)
  pts = np.stack([xs.ravel(), ys.ravel(), np.ones(H * W)])
  src = M @ pts
  sx, sy = src[0] / src[2], src[1] / src[2]
  h, w = rgb.shape[:2]
  x0 = np.floor(sx).astype(int)
  y0 = np.floor(sy).astype(int)
  fx, fy = (sx - x0)[:, None], (sy - y0)[:, None]
  inside = (sx >= 0) & (sx <= w - 1) & (sy >= 0) & (sy <= h - 1)
  x0c, y0c = np.clip(x0, 0, w - 2), np.clip(y0, 0, h - 2)
  img = rgb.astype(np.float32)
  top = img[y0c, x0c] * (1 - fx) + img[y0c, x0c + 1] * fx
  bot = img[y0c + 1, x0c] * (1 - fx) + img[y0c + 1, x0c + 1] * fx
  out = top * (1 - fy) + bot * fy
  out[~inside] = 0
  return out.reshape(H, W, 3)


def rgb_to_6ch(rgb_model: np.ndarray) -> np.ndarray:
  r, g, b = rgb_model[..., 0], rgb_model[..., 1], rgb_model[..., 2]
  y = 0.299 * r + 0.587 * g + 0.114 * b
  u = (b - y) * 0.564 + 128
  v = (r - y) * 0.713 + 128
  u = (u[0::2, 0::2] + u[1::2, 0::2] + u[0::2, 1::2] + u[1::2, 1::2]) / 4
  v = (v[0::2, 0::2] + v[1::2, 0::2] + v[0::2, 1::2] + v[1::2, 1::2]) / 4
  ch = np.stack([y[0::2, 0::2], y[1::2, 0::2], y[0::2, 1::2], y[1::2, 1::2], u, v])
  return np.clip(ch, 0, 255).astype(np.uint8)  # (6, 128, 256)


def frame_to_model_input(rgb: np.ndarray, M: np.ndarray) -> np.ndarray:
  return rgb_to_6ch(warp_rgb(rgb, M))
