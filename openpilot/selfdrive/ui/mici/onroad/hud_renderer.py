import math
import numpy as np
import raylib_nb as rl
from dataclasses import dataclass
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.selfdrive.controls.lib.longitudinal_planner import compute_speed_limit_target
from openpilot.selfdrive.ui.layouts.settings.speed_limit_assist import format_speed_limit_assist_badge
from openpilot.selfdrive.ui.mici.onroad import DIMMED_ICON_ALPHA, glow_highlight_texture
from openpilot.selfdrive.ui.mici.onroad.confidence_ball import SHADOW_ALPHA, SHADOW_OFFSET, SHADOW_SIGMA
from openpilot.selfdrive.ui.mici.onroad.status import StatusFade, lerp_color
from openpilot.selfdrive.ui.mici.onroad.torque_bar import TorqueBar
from openpilot.selfdrive.ui.ui_state import ui_state, UIStatus, ChestnutState
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.common.filter_simple import FirstOrderFilter


# Constants
SET_SPEED_NA = 255
KM_TO_MILE = 0.621371
CRUISE_DISABLED_CHAR = '–'

SET_SPEED_PERSISTENCE = 2.5  # seconds
PERSONALITY_NAMES = ("aggressive", "standard", "relaxed")
WHEEL_SIZE = 52
WHEEL_WHITE = rl.Color(255, 255, 255, 255)
WHEEL_GREEN = rl.Color(0, 255, 64, 255)
WHEEL_CYAN = rl.Color(56, 189, 248, 255)
WHEEL_ORANGE = rl.Color(255, 115, 0, 255)
SPEED_LIMIT_ASSIST_GREEN = rl.Color(52, 211, 153, 255)
SPEED_LIMIT_ASSIST_BORDER = rl.Color(52, 211, 153, 160)
SPEED_LIMIT_OVER_AMBER = rl.Color(245, 158, 11, 255)
SPEED_LIMIT_OVER_RED = rl.Color(239, 68, 68, 255)
SPEED_LIMIT_VIENNA_RED = rl.Color(220, 38, 38, 255)
SPEED_LIMIT_BG = rl.Color(0, 0, 0, 180)
SPEED_LIMIT_BORDER = rl.Color(255, 255, 255, 90)
READY_WHEEL_ALPHA = 1.0
BLOCKED_WHEEL_ALPHA = DIMMED_ICON_ALPHA

SpeedLimitSign = log.NavInstruction.SpeedLimitSign


@dataclass(frozen=True)
class FontSizes:
  max_speed: int = 36
  set_speed: int = 112
  personality: int = 72
  speed_limit_label: int = 13
  speed_limit_value: int = 34
  speed_limit_badge: int = 14


FONT_SIZES = FontSizes()
SHADOW_PAD = 3 * SHADOW_SIGMA
_text_shadows: dict[tuple, np.ndarray] = {}


def _text_shadow(font: rl.Font, text: str, size: int, clip: rl.Rectangle) -> np.ndarray:
  """Blurred alpha of the text at 1x, outside the text. Read back from the screen, which is then restored"""
  rl.cpu.target_raylib()
  screen = rl.cpu.screen()
  k = screen.shape[1] // gui_app.width
  text_size = measure_text_cached(font, text, size)
  w, h = min(int(text_size.x) + 1, gui_app.width), min(int(text_size.y) + 1, gui_app.height)
  region = screen[screen.shape[0] - h * k:, :w * k]
  saved = region.copy()
  region[:] = 0
  rl.begin_scissor_mode(0, 0, w, h)
  rl.draw_text_ex(font, text, rl.Vector2(0, 0), size, 0, rl.WHITE)
  rl.cpu.target_raylib()
  rl.begin_scissor_mode(int(clip.x), int(clip.y), int(clip.width), int(clip.height))
  alpha = np.pad(region[::-1, :, 0].reshape(h, k, w, k).mean(axis=(1, 3)) / 255, SHADOW_PAD)
  region[:] = saved

  ys, xs = (np.arange(n) for n in alpha.shape)
  shadow = np.exp(-np.subtract.outer(ys, ys) ** 2 / (2 * SHADOW_SIGMA ** 2)) @ alpha @ np.exp(-np.subtract.outer(xs, xs) ** 2 / (2 * SHADOW_SIGMA ** 2))
  shadow *= (1 - np.roll(alpha, -SHADOW_OFFSET, axis=0)) / (2 * math.pi * SHADOW_SIGMA ** 2)
  return np.ascontiguousarray(np.rint(255 * shadow), dtype=np.uint8)


def _draw_text(font: rl.Font, text: str, pos: rl.Vector2, size: int, alpha: float, clip: rl.Rectangle) -> None:
  key = (font.texture.id, text, size)
  if key not in _text_shadows:
    _text_shadows[key] = _text_shadow(font, text, size, clip)
  shadow = _text_shadows[key]
  h, w = shadow.shape
  rl.cpu.target_raylib()
  rl.cpu.blit(shadow, w, h, w, True, rl.Rectangle(0, 0, w, h), rl.Rectangle(pos.x - SHADOW_PAD, pos.y - SHADOW_PAD + SHADOW_OFFSET, w, h),
              rl.Vector2(0, 0), 0.0, rl.Color(0, 0, 0, int(255 * SHADOW_ALPHA * alpha)), True)
  rl.draw_text_ex(font, text, pos, size, 0, rl.Color(255, 255, 255, int(255 * 0.9 * alpha)))


class HudRenderer(Widget):
  def __init__(self):
    super().__init__()
    """Initialize the HUD renderer."""
    self.is_cruise_set: bool = False
    self.set_speed: float = SET_SPEED_NA
    self.speed: float = 0.0
    self.v_ego_cluster_seen: bool = False
    self.speed_limit_ms: float = 0.0
    self.speed_limit: int = 0
    self.speed_limit_sign = SpeedLimitSign.mutcd
    self.speed_limit_assist_active: bool = False
    self.is_over_speed_limit: bool = False
    self.speed_limit_excess: float = 0.0
    self._set_speed_changed_time: float = 0
    self._personality = ''
    self._show_personality = False
    self._engaged: bool = False
    self._chestnut_fade_time: float = 0

    self._can_draw_top_icons = True
    self._show_wheel_critical = False

    self._font_bold: rl.Font = gui_app.font(FontWeight.BOLD)
    self._font_semi_bold: rl.Font = gui_app.font(FontWeight.SEMI_BOLD)
    self._font_display: rl.Font = gui_app.font(FontWeight.DISPLAY)

    self._torque_bar = TorqueBar()

    self._txt_wheel: rl.Texture = gui_app.texture('icons_mici/wheel.png', WHEEL_SIZE, WHEEL_SIZE)
    self._txt_wheel_highlight = glow_highlight_texture('icons_mici/wheel.png', WHEEL_SIZE)
    self._txt_chestnut: rl.Texture = gui_app.texture('icons_mici/chestnut.png', 48, 36)
    self._txt_chestnut_green: rl.Texture = gui_app.texture('icons_mici/chestnut_green.png', 48, 36)
    self._txt_chestnut_orange: rl.Texture = gui_app.texture('icons_mici/chestnut_orange.png', 61, 36)
    self._chestnut_icon: rl.Texture | None = None
    self._status = StatusFade(0.1)
    self._wheel_critical_filter = FirstOrderFilter(0, 0.1, 1 / gui_app.target_fps)
    self._wheel_angle_filter = FirstOrderFilter(0, 0.1, 1 / gui_app.target_fps)
    self._engageable_filter = FirstOrderFilter(0.0, 0.1, 1 / gui_app.target_fps)

    self._set_speed_alpha_filter = FirstOrderFilter(0.0, 0.1, 1 / gui_app.target_fps)
    self._set_speed_alpha = 0.0
    self._personality_alpha_filter = FirstOrderFilter(0.0, 0.1, 1 / gui_app.target_fps)
    self._chestnut_alpha_filter = FirstOrderFilter(0.0, 0.1, 1 / gui_app.target_fps)

  def set_wheel_critical_icon(self, critical: bool):
    """Set the wheel icon to critical or normal state."""
    self._show_wheel_critical = critical

  def set_torque_bar_hidden(self, hidden: bool):
    self._torque_bar.set_hidden(hidden)

  def set_can_draw_top_icons(self, can_draw_top_icons: bool):
    """Set whether to draw the top part of the HUD."""
    self._can_draw_top_icons = can_draw_top_icons

  def drawing_top_icons(self) -> bool:
    # whether we're drawing any top icons currently
    return bool(self._set_speed_alpha > 1e-2)

  def show_personality(self, personality: int) -> None:
    """Immediately display the 2.5-second personality confirmation overlay."""
    self._personality = PERSONALITY_NAMES[personality % len(PERSONALITY_NAMES)]
    self._set_speed_changed_time = rl.get_time()
    self._show_personality = True

  def _update_state(self) -> None:
    """Update HUD state based on car state and controls state."""
    sm = ui_state.sm
    personality = PERSONALITY_NAMES[ui_state.active_personality()] if ui_state.received_since_started("selfdriveState") else ''
    if self._personality and personality and personality != self._personality:
      self._set_speed_changed_time = rl.get_time()
      self._show_personality = True
    if personality or not self._show_personality:
      self._personality = personality
    if not ui_state.received_since_started("carState"):
      self.is_cruise_set = False
      self.set_speed = SET_SPEED_NA
      self.speed = 0.0
      self.speed_limit_ms = 0.0
      self.speed_limit = 0
      self.speed_limit_assist_active = False
      self.is_over_speed_limit = False
      self.speed_limit_excess = 0.0
      return

    car_state = sm['carState']

    set_speed = car_state.vCruiseCluster
    engaged = sm['selfdriveState'].enabled
    if (set_speed != self.set_speed and engaged) or (engaged and not self._engaged):
      self._set_speed_changed_time = rl.get_time()
      self._show_personality = False
    if self._engaged and not engaged:
      self._set_speed_changed_time = 0
    if engaged != self._engaged:
      self._chestnut_fade_time = rl.get_time() if engaged else 0
    self._engaged = engaged
    self.set_speed = set_speed
    self.is_cruise_set = 0 < self.set_speed < SET_SPEED_NA

    v_ego_cluster = car_state.vEgoCluster
    self.v_ego_cluster_seen = self.v_ego_cluster_seen or v_ego_cluster != 0.0
    v_ego = v_ego_cluster if self.v_ego_cluster_seen else car_state.vEgo
    speed_conversion = CV.MS_TO_KPH if ui_state.is_metric else CV.MS_TO_MPH
    self.speed = max(0.0, v_ego * speed_conversion)

    nav_alive = getattr(sm, 'alive', {}).get('navInstruction', False)
    nav_valid = getattr(sm, 'valid', {}).get('navInstruction', False)
    if nav_alive and nav_valid:
      nav = sm['navInstruction']
      raw_limit_ms = float(nav.speedLimit)
      if raw_limit_ms > 0.0:
        self.speed_limit_ms = raw_limit_ms
        self.speed_limit_sign = nav.speedLimitSign
        self.speed_limit = round(raw_limit_ms * speed_conversion)
      else:
        self.speed_limit_ms = 0.0
        self.speed_limit = 0
    else:
      self.speed_limit_ms = 0.0
      self.speed_limit = 0

    if self.speed_limit_ms > 0.0:
      if ui_state.has_longitudinal_control and ui_state.speed_limit_assist_enabled and self.is_cruise_set and engaged:
        v_limit_target = compute_speed_limit_target(
          self.speed_limit_ms,
          int(ui_state.speed_limit_offset_type or 0),
          int(ui_state.speed_limit_offset or 0),
          ui_state.is_metric,
        )
        set_speed_display = self.set_speed * (1.0 if ui_state.is_metric else KM_TO_MILE)
        target_display = v_limit_target * speed_conversion
        self.speed_limit_assist_active = v_limit_target > 0.0 and target_display <= set_speed_display + 0.5
      else:
        self.speed_limit_assist_active = False
      self.speed_limit_excess = self.speed - self.speed_limit
      self.is_over_speed_limit = (not self.speed_limit_assist_active) and (self.speed_limit_excess > 0.5)
    else:
      self.speed_limit_assist_active = False
      self.speed_limit_excess = 0.0
      self.is_over_speed_limit = False

  def _render(self, rect: rl.Rectangle) -> None:
    """Render HUD elements to the screen."""

    self._torque_bar.render(rect)

    self._draw_set_speed(rect)

    if self.speed_limit > 0 and self._can_draw_top_icons:
      self._draw_speed_limit(rect)

    self._draw_model_source(rect)

  def render_steering_wheel(self, rect: rl.Rectangle) -> None:
    """Draw the steering wheel centered at the bottom of rect, after render() has updated state."""
    self._draw_steering_wheel(rect)

  def _draw_model_source(self, rect: rl.Rectangle) -> None:
    loading = ui_state.chestnut_state == ChestnutState.LOADING
    if loading:
      icon = self._txt_chestnut
      opacity = 0.35 + 0.65 * (0.5 - 0.5 * math.cos(rl.get_time() * 6.0))
    elif ui_state.chestnut_state in (ChestnutState.UNCOMPILED, ChestnutState.FAILED):
      icon = self._txt_chestnut_orange
      opacity = 1.0
    elif ui_state.chestnut_state == ChestnutState.ACTIVE:
      icon = self._txt_chestnut_green
      opacity = 1.0
    else:
      return

    if icon is not self._chestnut_icon:
      self._chestnut_fade_time = rl.get_time()
      self._chestnut_icon = icon
    visible = loading or rl.get_time() - self._chestnut_fade_time < SET_SPEED_PERSISTENCE
    alpha = self._chestnut_alpha_filter.update(visible)
    if alpha < 1e-2:
      return

    pos = rl.Vector2(rect.x + 14, rect.y + rect.height - 10 - icon.height)
    rl.draw_texture_ex(icon, pos, 0.0, 1.0, rl.Color(255, 255, 255, int(255 * opacity * alpha)))

  def _draw_steering_wheel(self, rect: rl.Rectangle) -> None:
    engaged = self._status.weight(UIStatus.ENGAGED)
    lateral_only = self._status.weight(UIStatus.LATERAL_ONLY)
    active_lat = engaged + lateral_only
    critical = self._wheel_critical_filter.update(self._show_wheel_critical) * active_lat
    status_color = self._status.color({
      UIStatus.ENGAGED: WHEEL_GREEN,
      UIStatus.LATERAL_ONLY: WHEEL_CYAN,
      UIStatus.OVERRIDE: WHEEL_WHITE,
      UIStatus.DISENGAGED: WHEEL_WHITE,
    })
    wheel_color = lerp_color(status_color, WHEEL_ORANGE, critical)
    wheel_txt = self._txt_wheel

    # pos
    pos_x = int(rect.x + rect.width / 2)
    pos_y = int(rect.y + rect.height - 10 - wheel_txt.height / 2)
    # ease between the live angle and rest on ignition changes; carState keeps its last angle once stopped
    rotation = -ui_state.sm['carState'].steeringAngleDeg * self._wheel_angle_filter.update(ui_state.started and ui_state.received_since_started('carState'))

    engageable = self._engageable_filter.update(float(ui_state.engageable))
    disengaged_alpha = BLOCKED_WHEEL_ALPHA + (READY_WHEEL_ALPHA - BLOCKED_WHEEL_ALPHA) * engageable
    alpha = 255 * (1 - (1 - disengaged_alpha) * self._status.weight(UIStatus.DISENGAGED))
    rl.draw_texture_pro(wheel_txt, rl.Rectangle(0, 0, wheel_txt.width, wheel_txt.height),
                        rl.Rectangle(pos_x, pos_y, wheel_txt.width, wheel_txt.height),
                        rl.Vector2(wheel_txt.width / 2, wheel_txt.height / 2), rotation, rl.Color(wheel_color.r, wheel_color.g, wheel_color.b, int(alpha)))
    rl.draw_texture_pro(self._txt_wheel_highlight, rl.Rectangle(0, 0, wheel_txt.width, wheel_txt.height),
                        rl.Rectangle(pos_x, pos_y, wheel_txt.width, wheel_txt.height),
                        rl.Vector2(wheel_txt.width / 2, wheel_txt.height / 2), rotation, rl.Color(255, 255, 255, int(alpha * active_lat)))

  def _draw_set_speed(self, rect: rl.Rectangle) -> None:
    """Draw the MAX speed indicator box."""
    visible = 0 < rl.get_time() - self._set_speed_changed_time < SET_SPEED_PERSISTENCE and self._can_draw_top_icons
    engaged = max(0.0, 1 - self._status.weight(UIStatus.DISENGAGED) - self._status.weight(UIStatus.LATERAL_ONLY))
    alpha = self._set_speed_alpha_filter.update(visible and self.is_cruise_set and not self._show_personality) * engaged
    personality_alpha = self._personality_alpha_filter.update(visible and self._show_personality)
    self._set_speed_alpha = max(alpha, personality_alpha)

    if personality_alpha > 1e-2:
      _draw_text(self._font_bold, tr(self._personality), rl.Vector2(rect.x + 17, rect.y + 6), FONT_SIZES.personality, personality_alpha, rect)
      _draw_text(self._font_semi_bold, tr("driving personality"), rl.Vector2(rect.x + 17, rect.y + 88), FONT_SIZES.max_speed, personality_alpha, rect)
    if alpha < 1e-2:
      return

    x = rect.x
    y = rect.y

    set_speed = self.set_speed
    if self.is_cruise_set and not ui_state.is_metric:
      set_speed *= KM_TO_MILE

    set_speed_text = CRUISE_DISABLED_CHAR if not self.is_cruise_set else str(round(set_speed))
    _draw_text(self._font_display, set_speed_text, rl.Vector2(x + 13 + 4, y + 3 - 8 - 3 + 4), FONT_SIZES.set_speed, alpha, rect)
    _draw_text(self._font_semi_bold, tr("MAX"), rl.Vector2(x + 25, y + FONT_SIZES.set_speed - 7 + 4), FONT_SIZES.max_speed, alpha, rect)

  def _get_speed_limit_accent_color(self) -> rl.Color:
    if self.speed_limit_assist_active:
      return SPEED_LIMIT_ASSIST_GREEN
    if self.is_over_speed_limit:
      return SPEED_LIMIT_OVER_RED if self.speed_limit_excess >= 5.0 else SPEED_LIMIT_OVER_AMBER
    return SPEED_LIMIT_BORDER

  def _draw_speed_limit(self, rect: rl.Rectangle) -> None:
    """Draw a compact posted speed limit sign in the top-right corner."""
    accent_color = self._get_speed_limit_accent_color()
    limit_text = str(self.speed_limit)
    sign_w = 68
    sign_h = 78
    x = rect.x + rect.width - sign_w - 14
    y = rect.y + 12
    center_x = x + sign_w / 2
    sign_bottom = y + sign_h

    if self.speed_limit_sign == SpeedLimitSign.vienna:
      radius = 34.0
      center_y = y + radius
      sign_bottom = y + radius * 2
      if self.speed_limit_assist_active or self.is_over_speed_limit:
        rl.draw_ring(rl.Vector2(center_x, center_y), radius + 1, radius + 5, 0, 360, 36, accent_color)
      rl.draw_circle(int(center_x), int(center_y), radius, rl.WHITE)
      rl.draw_ring(rl.Vector2(center_x, center_y), radius - 7, radius, 0, 360, 36, SPEED_LIMIT_VIENNA_RED)
      text_size = measure_text_cached(self._font_bold, limit_text, FONT_SIZES.speed_limit_value - 4)
      rl.draw_text_ex(
        self._font_bold,
        limit_text,
        rl.Vector2(center_x - text_size.x / 2, center_y - text_size.y / 2),
        FONT_SIZES.speed_limit_value - 4,
        0,
        rl.BLACK,
      )
    else:
      outer_rect = rl.Rectangle(x, y, sign_w, sign_h)
      rl.draw_rectangle_rounded(outer_rect, 0.18, 8, SPEED_LIMIT_BG)
      rl.draw_rectangle_rounded_lines_ex(outer_rect, 0.18, 8, 3, accent_color)

      inner_rect = rl.Rectangle(x + 4, y + 4, sign_w - 8, sign_h - 8)
      rl.draw_rectangle_rounded(inner_rect, 0.12, 8, rl.WHITE)
      rl.draw_rectangle_rounded_lines_ex(inner_rect, 0.12, 8, 2, rl.BLACK)

      label_text = tr("LIMIT")
      label_size = measure_text_cached(self._font_semi_bold, label_text, FONT_SIZES.speed_limit_label)
      rl.draw_text_ex(
        self._font_semi_bold,
        label_text,
        rl.Vector2(center_x - label_size.x / 2, inner_rect.y + 7),
        FONT_SIZES.speed_limit_label,
        0,
        rl.BLACK,
      )
      value_size = measure_text_cached(self._font_bold, limit_text, FONT_SIZES.speed_limit_value)
      rl.draw_text_ex(
        self._font_bold,
        limit_text,
        rl.Vector2(center_x - value_size.x / 2, inner_rect.y + 26),
        FONT_SIZES.speed_limit_value,
        0,
        rl.BLACK,
      )

    if self.speed_limit_assist_active:
      badge_text = format_speed_limit_assist_badge(ui_state.speed_limit_offset, ui_state.speed_limit_offset_type)
      badge_size = measure_text_cached(self._font_semi_bold, badge_text, FONT_SIZES.speed_limit_badge)
      pill_w = max(sign_w, badge_size.x + 14)
      pill_h = 22
      pill_x = min(rect.x + rect.width - pill_w - 10, center_x - pill_w / 2)
      pill_rect = rl.Rectangle(pill_x, sign_bottom + 6, pill_w, pill_h)
      rl.draw_rectangle_rounded(pill_rect, 1.0, 8, SPEED_LIMIT_BG)
      rl.draw_rectangle_rounded_lines_ex(pill_rect, 1.0, 8, 2, SPEED_LIMIT_ASSIST_BORDER)
      rl.draw_text_ex(
        self._font_semi_bold,
        badge_text,
        rl.Vector2(pill_rect.x + (pill_w - badge_size.x) / 2, pill_rect.y + (pill_h - badge_size.y) / 2),
        FONT_SIZES.speed_limit_badge,
        0,
        SPEED_LIMIT_ASSIST_GREEN,
      )
