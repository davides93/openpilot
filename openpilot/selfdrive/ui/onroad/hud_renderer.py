import raylib_nb as rl
from dataclasses import dataclass
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.selfdrive.controls.lib.longitudinal_planner import compute_speed_limit_target
from openpilot.selfdrive.ui.layouts.settings.speed_limit_assist import format_speed_limit_assist_badge
from openpilot.selfdrive.ui.onroad.alert_renderer import get_alert
from openpilot.selfdrive.ui.ui_state import ui_state, UIStatus
from openpilot.system.ui.lib.application import gui_app, FontWeight, MousePos
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

AlertSize = log.SelfdriveState.AlertSize
SpeedLimitSign = log.NavInstruction.SpeedLimitSign

# Constants
SET_SPEED_NA = 255
KM_TO_MILE = 0.621371
CRUISE_DISABLED_CHAR = '–'
PERSONALITY_CONFIRM_DURATION = 2.5  # seconds
PERSONALITY_LABELS = ("Aggressive", "Standard", "Relaxed")


@dataclass(frozen=True)
class UIConfig:
  header_height: int = 300
  set_speed_width_metric: int = 200
  set_speed_width_imperial: int = 172
  set_speed_height: int = 204
  readiness_badge_size: int = 136
  readiness_icon_size: int = 80
  readiness_badge_gap: int = 36
  readiness_border_width: int = 6
  speed_limit_width: int = 172
  speed_limit_height: int = 204
  speed_limit_gap: int = 28
  speed_limit_border_width: int = 6
  speed_limit_pill_height: int = 48
  speed_limit_pill_gap: int = 14
  personality_min_width: int = 320
  personality_height: int = 160
  personality_padding_x: int = 52
  personality_border_width: int = 4
  personality_bar_width: int = 44
  personality_bar_height: int = 10
  personality_bar_gap: int = 14


@dataclass(frozen=True)
class FontSizes:
  current_speed: int = 176
  speed_unit: int = 66
  max_speed: int = 40
  set_speed: int = 90
  speed_limit_label: int = 28
  speed_limit_value: int = 78
  speed_limit_badge: int = 24
  personality_name: int = 44
  personality_subtitle: int = 28


@dataclass(frozen=True)
class Colors:
  WHITE = rl.WHITE
  BLACK = rl.BLACK
  DISENGAGED = rl.Color(145, 155, 149, 255)
  OVERRIDE = rl.Color(145, 155, 149, 255)  # Added
  ENGAGED = rl.Color(128, 216, 166, 255)
  ENGAGED_BORDER = rl.Color(128, 216, 166, 140)
  SPEED_LIMIT_ASSIST = rl.Color(52, 211, 153, 255)
  SPEED_LIMIT_ASSIST_BORDER = rl.Color(52, 211, 153, 140)
  SPEED_LIMIT_OVER_AMBER = rl.Color(245, 158, 11, 255)
  SPEED_LIMIT_OVER_RED = rl.Color(239, 68, 68, 255)
  SPEED_LIMIT_VIENNA_RED = rl.Color(220, 38, 38, 255)
  LATERAL_ONLY = rl.Color(56, 189, 248, 255)
  LATERAL_ONLY_BORDER = rl.Color(56, 189, 248, 200)
  GREY = rl.Color(166, 166, 166, 255)
  DARK_GREY = rl.Color(114, 114, 114, 255)
  BLACK_TRANSLUCENT = rl.Color(0, 0, 0, 166)
  WHITE_TRANSLUCENT = rl.Color(255, 255, 255, 200)
  BORDER_TRANSLUCENT = rl.Color(255, 255, 255, 75)
  PERSONALITY_BAR_INACTIVE = rl.Color(255, 255, 255, 64)
  PERSONALITY_SUBTITLE = rl.Color(187, 202, 191, 220)
  PERSONALITY_CONFIRM_BG = rl.Color(16, 92, 62, 205)
  PERSONALITY_CONFIRM_BORDER = rl.Color(78, 222, 163, 255)
  BLOCKED_BG = rl.Color(0, 0, 0, 80)
  BLOCKED_BORDER = rl.Color(255, 255, 255, 30)
  BLOCKED_ICON = rl.Color(166, 166, 166, 85)
  HEADER_GRADIENT_START = rl.Color(0, 0, 0, 114)
  HEADER_GRADIENT_END = rl.BLANK


UI_CONFIG = UIConfig()
FONT_SIZES = FontSizes()
COLORS = Colors()


def _lerp_color(a: rl.Color, b: rl.Color, t: float) -> rl.Color:
  t = max(0.0, min(1.0, t))
  return rl.Color(
    round(a.r + (b.r - a.r) * t),
    round(a.g + (b.g - a.g) * t),
    round(a.b + (b.b - a.b) * t),
    round(a.a + (b.a - a.a) * t),
  )


class HudRenderer(Widget):
  def __init__(self):
    super().__init__()
    """Initialize the HUD renderer."""
    self.is_cruise_set: bool = False
    self.is_cruise_available: bool = True
    self.set_speed: float = SET_SPEED_NA
    self.speed: float = 0.0
    self.v_ego_cluster_seen: bool = False
    self.speed_limit_ms: float = 0.0
    self.speed_limit: int = 0
    self.speed_limit_sign = SpeedLimitSign.mutcd
    self.speed_limit_assist_active: bool = False
    self.is_over_speed_limit: bool = False
    self.speed_limit_excess: float = 0.0
    self._personality: int | None = None
    self._personality_confirm_time: float = -PERSONALITY_CONFIRM_DURATION
    self._personality_rect: rl.Rectangle | None = None

    self._font_semi_bold: rl.Font = gui_app.font(FontWeight.SEMI_BOLD)
    self._font_bold: rl.Font = gui_app.font(FontWeight.BOLD)
    self._font_medium: rl.Font = gui_app.font(FontWeight.MEDIUM)
    self._wheel_icon: rl.Texture = gui_app.texture("icons/chffr_wheel.png", UI_CONFIG.readiness_icon_size, UI_CONFIG.readiness_icon_size)

  @property
  def personality_rect(self) -> rl.Rectangle | None:
    return self._personality_rect

  def _personality_confirm_weight(self) -> float:
    elapsed = rl.get_time() - self._personality_confirm_time
    if elapsed < 0.0 or elapsed >= PERSONALITY_CONFIRM_DURATION:
      return 0.0
    return 1.0 - elapsed / PERSONALITY_CONFIRM_DURATION

  def handle_personality_tap(self, mouse_pos: MousePos) -> bool:
    """Cycle driving personality if tap falls inside the visible personality badge."""
    if not ui_state.has_longitudinal_control or self._has_full_screen_alert() or self._personality_rect is None:
      return False
    if not rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._personality_rect):
      return False

    new_personality = ui_state.cycle_personality()
    if new_personality is not None:
      self._personality = new_personality
      self._personality_confirm_time = rl.get_time()
    return True

  def _update_state(self) -> None:
    """Update HUD state based on car state and controls state."""
    current_personality = ui_state.active_personality()
    if self._personality is not None and current_personality != self._personality:
      self._personality_confirm_time = rl.get_time()
    self._personality = current_personality

    sm = ui_state.sm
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

    self.set_speed = car_state.vCruiseCluster
    self.is_cruise_set = 0 < self.set_speed < SET_SPEED_NA
    self.is_cruise_available = self.set_speed != -1

    if self.is_cruise_set and not ui_state.is_metric:
      self.set_speed *= KM_TO_MILE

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
      if ui_state.has_longitudinal_control and ui_state.speed_limit_assist_enabled and self.is_cruise_set and ui_state.status == UIStatus.ENGAGED:
        v_limit_target = compute_speed_limit_target(
          self.speed_limit_ms,
          int(ui_state.speed_limit_offset_type or 0),
          int(ui_state.speed_limit_offset or 0),
          ui_state.is_metric,
        )
        target_display = v_limit_target * speed_conversion
        self.speed_limit_assist_active = v_limit_target > 0.0 and target_display <= self.set_speed + 0.5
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
    # Draw the header background
    rl.draw_rectangle_gradient_v(
      int(rect.x),
      int(rect.y),
      int(rect.width),
      UI_CONFIG.header_height,
      COLORS.HEADER_GRADIENT_START,
      COLORS.HEADER_GRADIENT_END,
    )

    if self.is_cruise_available:
      self._draw_set_speed(rect)

    has_full_alert = self._has_full_screen_alert()
    if not has_full_alert:
      self._draw_readiness_indicator(rect)
      if self.speed_limit > 0:
        self._draw_speed_limit(rect)
      if ui_state.status == UIStatus.LATERAL_ONLY:
        self._draw_lateral_only_pill(rect)

    self._draw_current_speed(rect)

    if ui_state.has_longitudinal_control and not has_full_alert:
      self._draw_personality_badge(rect)
    else:
      self._personality_rect = None

  def _draw_personality_badge(self, rect: rl.Rectangle) -> None:
    """Draw the tappable personality pill in the top-right header area."""
    personality = self._personality if self._personality is not None else ui_state.active_personality()
    name_text = tr(PERSONALITY_LABELS[personality % len(PERSONALITY_LABELS)])
    subtitle_text = tr("Personality")

    name_size = measure_text_cached(self._font_semi_bold, name_text, FONT_SIZES.personality_name)
    subtitle_size = measure_text_cached(self._font_medium, subtitle_text, FONT_SIZES.personality_subtitle)

    pill_height = UI_CONFIG.personality_height
    bars_total_width = 3 * UI_CONFIG.personality_bar_width + 2 * UI_CONFIG.personality_bar_gap
    content_width = max(name_size.x, subtitle_size.x, bars_total_width)
    pill_width = max(float(UI_CONFIG.personality_min_width), content_width + 2 * UI_CONFIG.personality_padding_x)

    center_y = rect.y + 45 + UI_CONFIG.set_speed_height / 2
    pill_x = rect.x + rect.width - 60 - pill_width
    pill_y = center_y - pill_height / 2
    pill_rect = rl.Rectangle(pill_x, pill_y, pill_width, pill_height)
    self._personality_rect = pill_rect

    confirm_weight = self._personality_confirm_weight()
    base_border = COLORS.ENGAGED_BORDER if ui_state.status == UIStatus.ENGAGED else COLORS.BORDER_TRANSLUCENT
    bg_color = _lerp_color(COLORS.BLACK_TRANSLUCENT, COLORS.PERSONALITY_CONFIRM_BG, confirm_weight)
    border_color = _lerp_color(base_border, COLORS.PERSONALITY_CONFIRM_BORDER, confirm_weight)

    rl.draw_rectangle_rounded(pill_rect, 1.0, 24, bg_color)
    rl.draw_rectangle_rounded_lines_ex(pill_rect, 1.0, 24, UI_CONFIG.personality_border_width, border_color)

    # Three compact horizontal distance bars (1=Aggressive, 2=Standard, 3=Relaxed)
    bars_x = pill_x + (pill_width - bars_total_width) / 2
    bars_y = pill_y + 28
    lit_bars = (personality % len(PERSONALITY_LABELS)) + 1
    active_bar_color = _lerp_color(COLORS.WHITE, COLORS.PERSONALITY_CONFIRM_BORDER, confirm_weight * 0.6)
    for i in range(3):
      bar_rect = rl.Rectangle(
        bars_x + i * (UI_CONFIG.personality_bar_width + UI_CONFIG.personality_bar_gap),
        bars_y,
        UI_CONFIG.personality_bar_width,
        UI_CONFIG.personality_bar_height,
      )
      rl.draw_rectangle_rounded(bar_rect, 1.0, 8, active_bar_color if i < lit_bars else COLORS.PERSONALITY_BAR_INACTIVE)

    # Localized personality label
    name_pos = rl.Vector2(pill_x + (pill_width - name_size.x) / 2, pill_y + 56)
    rl.draw_text_ex(self._font_semi_bold, name_text, name_pos, FONT_SIZES.personality_name, 0, COLORS.WHITE)

    # Subtitle ("Personality")
    subtitle_pos = rl.Vector2(pill_x + (pill_width - subtitle_size.x) / 2, pill_y + 108)
    rl.draw_text_ex(self._font_medium, subtitle_text, subtitle_pos, FONT_SIZES.personality_subtitle, 0, COLORS.PERSONALITY_SUBTITLE)

  def _has_full_screen_alert(self) -> bool:
    alert = get_alert(ui_state.sm)
    return alert is not None and alert.size == AlertSize.full

  def _get_readiness_colors(self) -> tuple[rl.Color, rl.Color, rl.Color]:
    if ui_state.status == UIStatus.ENGAGED:
      return COLORS.BLACK_TRANSLUCENT, COLORS.ENGAGED_BORDER, COLORS.ENGAGED
    if ui_state.status == UIStatus.LATERAL_ONLY:
      return COLORS.BLACK_TRANSLUCENT, COLORS.LATERAL_ONLY_BORDER, COLORS.LATERAL_ONLY
    if ui_state.status == UIStatus.OVERRIDE:
      return COLORS.BLACK_TRANSLUCENT, COLORS.BORDER_TRANSLUCENT, COLORS.OVERRIDE
    if ui_state.engageable:
      return COLORS.BLACK_TRANSLUCENT, COLORS.BORDER_TRANSLUCENT, COLORS.WHITE
    return COLORS.BLOCKED_BG, COLORS.BLOCKED_BORDER, COLORS.BLOCKED_ICON

  def _draw_readiness_indicator(self, rect: rl.Rectangle) -> None:
    """Draw the circular steering wheel readiness badge next to the MAX speed box."""
    radius = UI_CONFIG.readiness_badge_size / 2
    if self.is_cruise_available:
      set_speed_width = UI_CONFIG.set_speed_width_metric if ui_state.is_metric else UI_CONFIG.set_speed_width_imperial
      set_speed_x = rect.x + 60 + (UI_CONFIG.set_speed_width_imperial - set_speed_width) // 2
      center_x = set_speed_x + set_speed_width + UI_CONFIG.readiness_badge_gap + radius
    else:
      center_x = rect.x + 60 + radius
    center_y = rect.y + 45 + UI_CONFIG.set_speed_height / 2

    bg_color, border_color, icon_color = self._get_readiness_colors()
    rl.draw_circle(int(center_x), int(center_y), radius, bg_color)
    rl.draw_ring(
      rl.Vector2(center_x, center_y),
      radius - UI_CONFIG.readiness_border_width,
      radius,
      0,
      360,
      36,
      border_color,
    )
    icon_pos = rl.Vector2(center_x - self._wheel_icon.width / 2, center_y - self._wheel_icon.height / 2)
    rl.draw_texture_v(self._wheel_icon, icon_pos, icon_color)

  def _draw_lateral_only_pill(self, rect: rl.Rectangle) -> None:
    """Draw a compact mode pill below the top-left HUD cluster while in lateral-only mode."""
    label = tr("Steering Only · Manual Speed")
    font_size = 32
    text_size = measure_text_cached(self._font_medium, label, font_size)
    dot_radius = 8
    pad_x = 24
    pad_y = 14
    dot_gap = 14
    pill_width = pad_x * 2 + dot_radius * 2 + dot_gap + text_size.x
    pill_height = text_size.y + pad_y * 2
    x = rect.x + 60
    y = rect.y + 45 + UI_CONFIG.set_speed_height + 24
    if self.speed_limit > 0:
      y += UI_CONFIG.speed_limit_gap + UI_CONFIG.speed_limit_height  # below the speed limit sign

    pill_rect = rl.Rectangle(x, y, pill_width, pill_height)
    rl.draw_rectangle_rounded(pill_rect, 1.0, 12, COLORS.BLACK_TRANSLUCENT)
    rl.draw_rectangle_rounded_lines_ex(pill_rect, 1.0, 12, 3, COLORS.LATERAL_ONLY_BORDER)
    rl.draw_circle(int(x + pad_x + dot_radius), int(y + pill_height / 2), dot_radius, COLORS.LATERAL_ONLY)
    text_pos = rl.Vector2(x + pad_x + dot_radius * 2 + dot_gap, y + (pill_height - text_size.y) / 2)
    rl.draw_text_ex(self._font_medium, label, text_pos, font_size, 0, COLORS.WHITE_TRANSLUCENT)

  def _draw_set_speed(self, rect: rl.Rectangle) -> None:
    """Draw the MAX speed indicator box."""
    set_speed_width = UI_CONFIG.set_speed_width_metric if ui_state.is_metric else UI_CONFIG.set_speed_width_imperial
    x = rect.x + 60 + (UI_CONFIG.set_speed_width_imperial - set_speed_width) // 2
    y = rect.y + 45

    set_speed_rect = rl.Rectangle(x, y, set_speed_width, UI_CONFIG.set_speed_height)
    rl.draw_rectangle_rounded(set_speed_rect, 0.35, 10, COLORS.BLACK_TRANSLUCENT)
    rl.draw_rectangle_rounded_lines_ex(set_speed_rect, 0.35, 10, 6, COLORS.BORDER_TRANSLUCENT)

    cruise_active = self.is_cruise_set and ui_state.status != UIStatus.LATERAL_ONLY
    max_color = COLORS.GREY
    set_speed_color = COLORS.DARK_GREY
    if cruise_active:
      set_speed_color = COLORS.WHITE
      if ui_state.status == UIStatus.ENGAGED:
        max_color = COLORS.ENGAGED
      elif ui_state.status == UIStatus.DISENGAGED:
        max_color = COLORS.DISENGAGED
      elif ui_state.status == UIStatus.OVERRIDE:
        max_color = COLORS.OVERRIDE

    max_text = tr("MAX")
    max_text_width = measure_text_cached(self._font_semi_bold, max_text, FONT_SIZES.max_speed).x
    rl.draw_text_ex(
      self._font_semi_bold,
      max_text,
      rl.Vector2(x + (set_speed_width - max_text_width) / 2, y + 27),
      FONT_SIZES.max_speed,
      0,
      max_color,
    )

    set_speed_text = CRUISE_DISABLED_CHAR if not cruise_active else str(round(self.set_speed))
    speed_text_width = measure_text_cached(self._font_bold, set_speed_text, FONT_SIZES.set_speed).x
    rl.draw_text_ex(
      self._font_bold,
      set_speed_text,
      rl.Vector2(x + (set_speed_width - speed_text_width) / 2, y + 77),
      FONT_SIZES.set_speed,
      0,
      set_speed_color,
    )

  def _get_speed_limit_accent_color(self) -> rl.Color:
    if self.speed_limit_assist_active:
      return COLORS.SPEED_LIMIT_ASSIST
    if self.is_over_speed_limit:
      return COLORS.SPEED_LIMIT_OVER_RED if self.speed_limit_excess >= 5.0 else COLORS.SPEED_LIMIT_OVER_AMBER
    return COLORS.BORDER_TRANSLUCENT

  def _draw_speed_limit(self, rect: rl.Rectangle) -> None:
    """Draw the posted speed limit sign (MUTCD or Vienna) and optional active Assist badge."""
    set_speed_width = UI_CONFIG.set_speed_width_metric if ui_state.is_metric else UI_CONFIG.set_speed_width_imperial
    base_x = rect.x + 60 + (UI_CONFIG.set_speed_width_imperial - set_speed_width) // 2
    center_x = base_x + set_speed_width / 2
    y = rect.y + 45 + (UI_CONFIG.set_speed_height + UI_CONFIG.speed_limit_gap if self.is_cruise_available else 0)

    accent_color = self._get_speed_limit_accent_color()
    limit_text = str(self.speed_limit)
    sign_bottom = y + UI_CONFIG.speed_limit_height

    if self.speed_limit_sign == SpeedLimitSign.vienna:
      radius = UI_CONFIG.speed_limit_width / 2
      center_y = y + radius
      sign_bottom = y + UI_CONFIG.speed_limit_width
      if self.speed_limit_assist_active or self.is_over_speed_limit:
        outer_radius = radius + 8
        rl.draw_ring(
          rl.Vector2(center_x, center_y),
          outer_radius - UI_CONFIG.speed_limit_border_width,
          outer_radius,
          0,
          360,
          48,
          accent_color,
        )
      rl.draw_circle(int(center_x), int(center_y), radius, COLORS.WHITE)
      rl.draw_ring(
        rl.Vector2(center_x, center_y),
        radius - 16,
        radius,
        0,
        360,
        48,
        COLORS.SPEED_LIMIT_VIENNA_RED,
      )
      text_size = measure_text_cached(self._font_bold, limit_text, FONT_SIZES.speed_limit_value)
      rl.draw_text_ex(
        self._font_bold,
        limit_text,
        rl.Vector2(center_x - text_size.x / 2, center_y - text_size.y / 2),
        FONT_SIZES.speed_limit_value,
        0,
        COLORS.BLACK,
      )
    else:
      sign_x = center_x - UI_CONFIG.speed_limit_width / 2
      outer_rect = rl.Rectangle(sign_x, y, UI_CONFIG.speed_limit_width, UI_CONFIG.speed_limit_height)
      rl.draw_rectangle_rounded(outer_rect, 0.2, 10, COLORS.BLACK_TRANSLUCENT)
      rl.draw_rectangle_rounded_lines_ex(outer_rect, 0.2, 10, UI_CONFIG.speed_limit_border_width, accent_color)

      inset = 10
      inner_rect = rl.Rectangle(
        outer_rect.x + inset,
        outer_rect.y + inset,
        outer_rect.width - 2 * inset,
        outer_rect.height - 2 * inset,
      )
      rl.draw_rectangle_rounded(inner_rect, 0.14, 10, COLORS.WHITE)
      rl.draw_rectangle_rounded_lines_ex(inner_rect, 0.14, 10, 4, COLORS.BLACK)

      speed_label = tr("SPEED")
      limit_label = tr("LIMIT")
      speed_label_size = measure_text_cached(self._font_semi_bold, speed_label, FONT_SIZES.speed_limit_label)
      limit_label_size = measure_text_cached(self._font_semi_bold, limit_label, FONT_SIZES.speed_limit_label)
      rl.draw_text_ex(
        self._font_semi_bold,
        speed_label,
        rl.Vector2(center_x - speed_label_size.x / 2, inner_rect.y + 14),
        FONT_SIZES.speed_limit_label,
        0,
        COLORS.BLACK,
      )
      rl.draw_text_ex(
        self._font_semi_bold,
        limit_label,
        rl.Vector2(center_x - limit_label_size.x / 2, inner_rect.y + 44),
        FONT_SIZES.speed_limit_label,
        0,
        COLORS.BLACK,
      )

      value_size = measure_text_cached(self._font_bold, limit_text, FONT_SIZES.speed_limit_value)
      rl.draw_text_ex(
        self._font_bold,
        limit_text,
        rl.Vector2(center_x - value_size.x / 2, inner_rect.y + 84),
        FONT_SIZES.speed_limit_value,
        0,
        COLORS.BLACK,
      )

    if self.speed_limit_assist_active:
      badge_text = format_speed_limit_assist_badge(ui_state.speed_limit_offset, ui_state.speed_limit_offset_type)
      badge_size = measure_text_cached(self._font_semi_bold, badge_text, FONT_SIZES.speed_limit_badge)
      pill_w = max(UI_CONFIG.speed_limit_width, badge_size.x + 36)
      pill_h = UI_CONFIG.speed_limit_pill_height
      pill_rect = rl.Rectangle(center_x - pill_w / 2, sign_bottom + UI_CONFIG.speed_limit_pill_gap, pill_w, pill_h)
      rl.draw_rectangle_rounded(pill_rect, 1.0, 10, COLORS.BLACK_TRANSLUCENT)
      rl.draw_rectangle_rounded_lines_ex(pill_rect, 1.0, 10, 3, COLORS.SPEED_LIMIT_ASSIST_BORDER)
      rl.draw_text_ex(
        self._font_semi_bold,
        badge_text,
        rl.Vector2(center_x - badge_size.x / 2, pill_rect.y + (pill_h - badge_size.y) / 2),
        FONT_SIZES.speed_limit_badge,
        0,
        COLORS.SPEED_LIMIT_ASSIST,
      )

  def _draw_current_speed(self, rect: rl.Rectangle) -> None:
    """Draw the current vehicle speed and unit."""
    speed_text = str(round(self.speed))
    speed_text_size = measure_text_cached(self._font_bold, speed_text, FONT_SIZES.current_speed)
    speed_pos = rl.Vector2(rect.x + rect.width / 2 - speed_text_size.x / 2, 180 - speed_text_size.y / 2)
    rl.draw_text_ex(self._font_bold, speed_text, speed_pos, FONT_SIZES.current_speed, 0, COLORS.WHITE)

    unit_text = tr("km/h") if ui_state.is_metric else tr("mph")
    unit_text_size = measure_text_cached(self._font_medium, unit_text, FONT_SIZES.speed_unit)
    unit_pos = rl.Vector2(rect.x + rect.width / 2 - unit_text_size.x / 2, 290 - unit_text_size.y / 2)
    rl.draw_text_ex(self._font_medium, unit_text, unit_pos, FONT_SIZES.speed_unit, 0, COLORS.WHITE_TRANSLUCENT)
