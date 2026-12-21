import raylib_nb as rl

from openpilot.selfdrive.ui.lib.pairing import check_pairing_readiness
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.widgets.pairing_dialog import PairingDialog
from openpilot.selfdrive.ui.widgets.prime_dialog import PrimeDialog
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.wrap_text import wrap_text
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.confirm_dialog import alert_dialog
from openpilot.system.ui.widgets.label import gui_label


class PrimeWidget(Widget):
  """Widget for displaying comma prime subscription status"""

  PRIME_BG_COLOR = rl.Color(51, 51, 51, 255)
  PRIME_PRESSED_BG_COLOR = rl.Color(66, 66, 66, 255)
  SUBTITLE_COLOR = rl.Color(170, 170, 170, 255)
  SUBSCRIBED_GREEN = rl.Color(134, 255, 78, 255)
  ACCENT_BLUE = rl.Color(70, 91, 234, 255)

  def __init__(self):
    super().__init__()
    self._card_rect: rl.Rectangle | None = None

  @property
  def _hit_rect(self) -> rl.Rectangle:
    base_rect = self._card_rect if self._card_rect is not None else self._rect
    if self._parent_rect is None:
      return base_rect
    return rl.get_collision_rec(base_rect, self._parent_rect)

  def _handle_mouse_release(self, mouse_pos):
    super()._handle_mouse_release(mouse_pos)
    self._on_click()

  def _on_click(self):
    if not ui_state.prime_state.is_paired():
      readiness = check_pairing_readiness(ui_state.params)
      if not readiness.ready:
        gui_app.push_widget(alert_dialog(readiness.message))
        return
      gui_app.push_widget(PairingDialog())
    else:
      gui_app.push_widget(PrimeDialog())

  def _get_non_prime_copy(self) -> tuple[str, str, str]:
    if ui_state.prime_state.can_claim_prime_trial():
      return (
        tr("Try comma prime"),
        tr("Claim your 30-day free trial of comma prime at connect.comma.ai"),
        tr("Tap to claim 30-day free trial"),
      )
    if ui_state.prime_state.is_paired():
      return (
        tr("Upgrade Now"),
        tr("Become a comma prime member at connect.comma.ai"),
        tr("Tap to scan QR code"),
      )
    return (
      tr("Upgrade Now"),
      tr("Become a comma prime member at connect.comma.ai"),
      tr("Tap to pair device"),
    )

  def _get_prime_plan_title(self) -> str:
    return tr("comma prime") if ui_state.prime_state.is_full_prime() else tr("comma prime lite")

  def _render(self, rect):
    if ui_state.prime_state.is_prime():
      self._render_for_prime_user(rect)
    else:
      self._render_for_non_prime_users(rect)

  def _render_for_non_prime_users(self, rect: rl.Rectangle):
    """Renders the advertisement for non-Prime users."""

    self._card_rect = rect
    bg_color = self.PRIME_PRESSED_BG_COLOR if self.is_pressed else self.PRIME_BG_COLOR
    rl.draw_rectangle_rounded(rect, 0.025, 10, bg_color)

    # Layout
    x, y = rect.x + 80, rect.y + 80
    w = rect.width - 160

    title, description, cta_text = self._get_non_prime_copy()

    # Title
    gui_label(rl.Rectangle(x, y, w, 90), title, 75, font_weight=FontWeight.BOLD)

    # Description with wrapping
    desc_y = y + 125
    font = gui_app.font(FontWeight.NORMAL)
    wrapped_text = "\n".join(wrap_text(font, description, 54, int(w)))
    text_size = measure_text_cached(font, wrapped_text, 54)
    rl.draw_text_ex(font, wrapped_text, rl.Vector2(x, desc_y), 54, 0, rl.WHITE)

    # Features section
    features_y = desc_y + text_size.y + 45
    gui_label(rl.Rectangle(x, features_y, w, 50), tr("PRIME FEATURES:"), 41, font_weight=FontWeight.BOLD)

    # Feature list
    features = [tr("Remote access"), tr("24/7 LTE connectivity"), tr("1 year of drive storage"), tr("Remote snapshots")]
    for i, feature in enumerate(features):
      item_y = features_y + 70 + i * 62
      gui_label(rl.Rectangle(x, item_y, 100, 60), "✓", 50, color=self.ACCENT_BLUE)
      gui_label(rl.Rectangle(x + 60, item_y, w - 60, 60), feature, 50)

    # Interactive tap hint
    cta_y = rect.y + rect.height - 95
    gui_label(rl.Rectangle(x, cta_y, w, 55), cta_text, 42, color=self.SUBTITLE_COLOR, font_weight=FontWeight.MEDIUM)

  def _render_for_prime_user(self, rect: rl.Rectangle):
    """Renders the prime user widget with subscription status."""

    has_commacare = ui_state.prime_state.has_commacare()
    card_height = 335 if has_commacare else 275
    self._card_rect = rl.Rectangle(rect.x, rect.y, rect.width, card_height)
    bg_color = self.PRIME_PRESSED_BG_COLOR if self.is_pressed else self.PRIME_BG_COLOR
    rl.draw_rectangle_rounded(self._card_rect, 0.1, 10, bg_color)

    x = rect.x + 56
    y = rect.y + 40
    w = rect.width - 112

    bold_font = gui_app.font(FontWeight.BOLD)
    medium_font = gui_app.font(FontWeight.MEDIUM)

    rl.draw_text_ex(bold_font, tr("✓ SUBSCRIBED"), rl.Vector2(x, y), 41, 0, self.SUBSCRIBED_GREEN)
    rl.draw_text_ex(bold_font, self._get_prime_plan_title(), rl.Vector2(x, y + 61), 75, 0, rl.WHITE)

    next_y = y + 150
    if has_commacare:
      rl.draw_text_ex(medium_font, tr("✓ commacare"), rl.Vector2(x, next_y), 44, 0, self.SUBSCRIBED_GREEN)
      next_y += 60

    gui_label(rl.Rectangle(x, next_y, w, 50), tr("Tap to manage"), 40, color=self.SUBTITLE_COLOR, font_weight=FontWeight.MEDIUM)
