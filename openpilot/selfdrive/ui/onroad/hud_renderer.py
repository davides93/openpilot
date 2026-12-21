import raylib_nb as rl
from dataclasses import dataclass
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.selfdrive.ui.onroad.alert_renderer import get_alert
from openpilot.selfdrive.ui.ui_state import ui_state, UIStatus
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

AlertSize = log.SelfdriveState.AlertSize

# Constants
SET_SPEED_NA = 255
KM_TO_MILE = 0.621371
CRUISE_DISABLED_CHAR = '–'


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


@dataclass(frozen=True)
class FontSizes:
  current_speed: int = 176
  speed_unit: int = 66
  max_speed: int = 40
  set_speed: int = 90


@dataclass(frozen=True)
class Colors:
  WHITE = rl.WHITE
  DISENGAGED = rl.Color(145, 155, 149, 255)
  OVERRIDE = rl.Color(145, 155, 149, 255)  # Added
  ENGAGED = rl.Color(128, 216, 166, 255)
  ENGAGED_BORDER = rl.Color(128, 216, 166, 140)
  LATERAL_ONLY = rl.Color(56, 189, 248, 255)
  LATERAL_ONLY_BORDER = rl.Color(56, 189, 248, 200)
  GREY = rl.Color(166, 166, 166, 255)
  DARK_GREY = rl.Color(114, 114, 114, 255)
  BLACK_TRANSLUCENT = rl.Color(0, 0, 0, 166)
  WHITE_TRANSLUCENT = rl.Color(255, 255, 255, 200)
  BORDER_TRANSLUCENT = rl.Color(255, 255, 255, 75)
  BLOCKED_BG = rl.Color(0, 0, 0, 80)
  BLOCKED_BORDER = rl.Color(255, 255, 255, 30)
  BLOCKED_ICON = rl.Color(166, 166, 166, 85)
  HEADER_GRADIENT_START = rl.Color(0, 0, 0, 114)
  HEADER_GRADIENT_END = rl.BLANK


UI_CONFIG = UIConfig()
FONT_SIZES = FontSizes()
COLORS = Colors()


class HudRenderer(Widget):
  def __init__(self):
    super().__init__()
    """Initialize the HUD renderer."""
    self.is_cruise_set: bool = False
    self.is_cruise_available: bool = True
    self.set_speed: float = SET_SPEED_NA
    self.speed: float = 0.0
    self.v_ego_cluster_seen: bool = False

    self._font_semi_bold: rl.Font = gui_app.font(FontWeight.SEMI_BOLD)
    self._font_bold: rl.Font = gui_app.font(FontWeight.BOLD)
    self._font_medium: rl.Font = gui_app.font(FontWeight.MEDIUM)
    self._wheel_icon: rl.Texture = gui_app.texture("icons/chffr_wheel.png", UI_CONFIG.readiness_icon_size, UI_CONFIG.readiness_icon_size)

  def _update_state(self) -> None:
    """Update HUD state based on car state and controls state."""
    sm = ui_state.sm
    if not ui_state.received_since_started("carState"):
      self.is_cruise_set = False
      self.set_speed = SET_SPEED_NA
      self.speed = 0.0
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

    if not self._has_full_screen_alert():
      self._draw_readiness_indicator(rect)
      if ui_state.status == UIStatus.LATERAL_ONLY:
        self._draw_lateral_only_pill(rect)

    self._draw_current_speed(rect)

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
