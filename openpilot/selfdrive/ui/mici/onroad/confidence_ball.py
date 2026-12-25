import functools
import math
import numpy as np
import raylib_nb as rl
from openpilot.selfdrive.ui.ui_state import ui_state, UIStatus
from openpilot.selfdrive.ui.mici.onroad.status import StatusFade
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.lib.application import gui_app
from openpilot.common.filter_simple import FirstOrderFilter


# drop shadow: offset (0, 2), blur 8, black at 75%. Stacked discs at gaussian quantiles approximate the blur
SHADOW_OFFSET, SHADOW_SIGMA, SHADOW_ALPHA = 2, 4, 0.75
SHADOW_QUANTILES = (-1.53, -0.89, -0.49, -0.16, 0.16, 0.49, 0.89, 1.53)
SHADOW_LAYER_COLOR = rl.Color(0, 0, 0, round(255 * (1 - (1 - SHADOW_ALPHA) ** (1 / len(SHADOW_QUANTILES)))))


def _create_rgba_texture(pixel_size: int, logical_size: int, rgba: np.ndarray | None = None) -> rl.Texture:
  texture = rl.load_texture_from_image(
    rl.Image(None, pixel_size, pixel_size, 1, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8A8)
  )
  if rgba is not None:
    rl.update_texture(texture, rgba)
  rl.set_texture_filter(texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
  rl.set_texture_wrap(texture, rl.TextureWrap.TEXTURE_WRAP_CLAMP)
  texture.width = texture.height = logical_size
  return texture


@functools.cache
def _shadow_texture(radius: float, scale: float) -> rl.Texture:
  logical_size = 2 * (math.ceil(radius + max(SHADOW_QUANTILES) * SHADOW_SIGMA) + 1)
  pixel_size = max(1, round(logical_size * scale))
  pixel_step = logical_size / pixel_size
  coords = (np.arange(pixel_size, dtype=np.float32) + 0.5) * pixel_step - logical_size / 2
  dist = np.hypot(coords[None, :], coords[:, None])

  layer_alpha = SHADOW_LAYER_COLOR.a / 255.0
  shadow_alpha = np.zeros((pixel_size, pixel_size), dtype=np.float32)
  for z in SHADOW_QUANTILES:
    layer_radius = radius + z * SHADOW_SIGMA
    if layer_radius <= 0:
      continue
    cov = np.clip((layer_radius - dist) / pixel_step + 0.5, 0.0, 1.0)
    a = cov * layer_alpha
    shadow_alpha = a + shadow_alpha * (1.0 - a)

  rgba = np.zeros((pixel_size, pixel_size, 4), dtype=np.uint8)
  rgba[..., 3] = np.clip(np.rint(shadow_alpha * 255.0), 0, 255)
  return _create_rgba_texture(pixel_size, logical_size, rgba)


class _DiscCache:
  def __init__(self, radius: float, scale: float):
    self.logical_size = 2 * (math.ceil(radius) + 1)
    self.pixel_size = max(1, round(self.logical_size * scale))
    pixel_step = self.logical_size / self.pixel_size
    coords = (np.arange(self.pixel_size, dtype=np.float32) + 0.5) * pixel_step - self.logical_size / 2
    dist = np.hypot(coords[None, :], coords[:, None])

    self.mask = np.clip((radius - dist) / pixel_step + 0.5, 0.0, 1.0).astype(np.float32)
    self.t = np.clip((radius - coords[:, None]) / (2.0 * radius), 0.0, 1.0).astype(np.float32)
    self.rgba = np.empty((self.pixel_size, self.pixel_size, 4), dtype=np.uint8)
    self.texture = _create_rgba_texture(self.pixel_size, self.logical_size)
    self.colors: tuple[tuple[int, int, int, int], tuple[int, int, int, int]] | None = None

  def update(self, top: rl.Color, bottom: rl.Color) -> rl.Texture:
    colors = ((top.r, top.g, top.b, top.a), (bottom.r, bottom.g, bottom.b, bottom.a))
    if colors != self.colors:
      top_rgba = np.array(colors[0], dtype=np.float32)
      bottom_rgba = np.array(colors[1], dtype=np.float32)
      row_rgba = bottom_rgba + self.t * (top_rgba - bottom_rgba)
      self.rgba[..., :3] = np.clip(np.rint(row_rgba[:, None, :3]), 0, 255)
      self.rgba[..., 3] = np.clip(np.rint(row_rgba[:, None, 3] * self.mask), 0, 255)
      self.texture.width = self.texture.height = self.pixel_size
      rl.update_texture(self.texture, self.rgba)
      self.texture.width = self.texture.height = self.logical_size
      self.colors = colors
    return self.texture


@functools.cache
def _disc_cache(radius: float, scale: float) -> _DiscCache:
  return _DiscCache(radius, scale)


def draw_circle_gradient(center_x: float, center_y: float, radius: float,
                         top: rl.Color, bottom: rl.Color, alpha: float = 1.0) -> None:
  if radius <= 0 or alpha <= 0:
    return
  tint_alpha = round(255 * min(alpha, 1.0))
  if tint_alpha <= 0:
    return

  scale = gui_app._scale
  tint = rl.Color(255, 255, 255, tint_alpha)

  shadow = _shadow_texture(radius, scale)
  rl.draw_texture_ex(shadow, rl.Vector2(center_x - shadow.width / 2, center_y + SHADOW_OFFSET - shadow.height / 2), 0.0, 1.0, tint)

  disc = _disc_cache(radius, scale).update(top, bottom)
  rl.draw_texture_ex(disc, rl.Vector2(center_x - disc.width / 2, center_y - disc.height / 2), 0.0, 1.0, tint)


class ConfidenceBall(Widget):
  def __init__(self):
    super().__init__()
    self._confidence_filter = FirstOrderFilter(0.0, 0.5, 1 / gui_app.target_fps)
    self._alpha_filter = FirstOrderFilter(1.0, 0.05, 1 / gui_app.target_fps)
    self._status = StatusFade(0.1)
    self._hidden = False

  def set_hidden(self, hidden: bool):
    self._hidden = hidden

  def _update_state(self):
    # rests at the bottom while disengaged
    predictions = ui_state.sm['modelV2'].meta.disengagePredictions
    self._confidence_filter.update(ui_state.status != UIStatus.DISENGAGED and
                                   (1 - max(predictions.brakeDisengageProbs or [1])) * (1 - max(predictions.steerOverrideProbs or [1])))

  def _render(self, _):
    alpha = self._alpha_filter.update(0.0 if self._hidden else 1.0)
    if alpha < 1e-2:
      return

    # drawn over the right edge of the camera view
    status_dot_radius = 16
    margin = 10
    dot_x = self._rect.x + self._rect.width - margin - status_dot_radius
    dot_height = (1 - self._confidence_filter.x) * (self._rect.height - 2 * (status_dot_radius + margin)) + status_dot_radius + margin
    dot_height = self._rect.y + dot_height

    # confidence zones while engaged, top and bottom gradient colors
    if self._confidence_filter.x > 0.5:
      engaged = (rl.Color(0, 255, 204, 255), rl.Color(0, 255, 38, 255))
    elif self._confidence_filter.x > 0.2:
      engaged = (rl.Color(255, 200, 0, 255), rl.Color(255, 115, 0, 255))
    else:
      engaged = (rl.Color(255, 0, 21, 255), rl.Color(255, 0, 89, 255))
    lateral_only = (rl.Color(142, 213, 255, 255), rl.Color(56, 189, 248, 255))
    override = (rl.Color(255, 255, 255, 255), rl.Color(82, 82, 82, 255))
    disengaged = (rl.Color(102, 102, 102, 255), rl.Color(26, 26, 26, 255))
    top_dot_color, bottom_dot_color = (
      self._status.color({UIStatus.ENGAGED: e, UIStatus.LATERAL_ONLY: l, UIStatus.OVERRIDE: o, UIStatus.DISENGAGED: d})
      for e, l, o, d in zip(engaged, lateral_only, override, disengaged, strict=True)
    )

    draw_circle_gradient(dot_x, dot_height, status_dot_radius,
                         top_dot_color, bottom_dot_color, alpha)
