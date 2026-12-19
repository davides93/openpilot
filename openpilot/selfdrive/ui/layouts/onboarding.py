from enum import IntEnum

import raylib_nb as rl
from openpilot.common.qrcode import make_texture
from openpilot.common.swaglog import cloudlog
from openpilot.system.ui.lib.application import FontWeight, gui_app, TextAlignment, TextAlignmentVertical
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.button import Button, ButtonStyle
from openpilot.system.ui.widgets.label import Label, gui_label
from openpilot.selfdrive.ui.layouts.training_guide import TrainingGuide
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.common.version import terms_version, training_version

DEBUG = False
TERMS_URL = "https://comma.ai/terms"


class OnboardingState(IntEnum):
  TERMS = 0
  ONBOARDING = 1
  DECLINE = 2


class TermsPage(Widget):
  def __init__(self, on_accept=None, on_decline=None):
    super().__init__()
    self._on_accept = on_accept
    self._on_decline = on_decline

    self._title = Label(tr("Welcome to openpilot"), font_size=90, font_weight=FontWeight.BOLD, text_alignment=TextAlignment.LEFT)
    self._desc = Label(tr("You must accept the Terms and Conditions to use openpilot. Read the latest terms at https://comma.ai/terms before continuing."),
                       font_size=72, font_weight=FontWeight.MEDIUM, text_alignment=TextAlignment.LEFT,
                       text_alignment_vertical=TextAlignmentVertical.TOP)

    self._decline_btn = Button(tr("Decline"), click_callback=on_decline)
    self._accept_btn = Button(tr("Agree"), button_style=ButtonStyle.PRIMARY, click_callback=on_accept)
    self._qr_texture: rl.Texture | None = None
    self._qr_failed = False

  def _ensure_qr_texture(self) -> None:
    if self._qr_texture is not None or self._qr_failed:
      return
    try:
      self._qr_texture = make_texture(TERMS_URL)
    except Exception:
      cloudlog.exception("Terms QR code generation failed")
      self._qr_failed = True
      self._qr_texture = None

  def _unload_qr_texture(self) -> None:
    if self._qr_texture and self._qr_texture.id != 0:
      rl.unload_texture(self._qr_texture)
    self._qr_texture = None

  def hide_event(self):
    super().hide_event()
    self._unload_qr_texture()

  def __del__(self):
    self._unload_qr_texture()

  def _render(self, _):
    margin_x = 165
    welcome_x = self._rect.x + margin_x
    welcome_y = self._rect.y + 120
    content_width = self._rect.width - 2 * margin_x
    welcome_rect = rl.Rectangle(welcome_x, welcome_y, content_width, 95)
    self._title.render(welcome_rect)

    btn_y = self._rect.y + self._rect.height - 160 - 45
    content_y = welcome_y + welcome_rect.height + 50
    qr_size = 460
    qr_gap = 80
    qr_x = self._rect.x + self._rect.width - margin_x - qr_size
    qr_y = content_y
    qr_rect = rl.Rectangle(qr_x, qr_y, qr_size, qr_size)

    desc_x = welcome_x
    desc_y = content_y
    desc_width = max(qr_x - desc_x - qr_gap, 1.0)
    desc_height = max(btn_y - desc_y - 45, 1.0)
    desc_rect = rl.Rectangle(desc_x, desc_y, desc_width, desc_height)
    self._desc.render(desc_rect)

    self._ensure_qr_texture()
    if self._qr_texture:
      source = rl.Rectangle(0, 0, self._qr_texture.width, self._qr_texture.height)
      rl.draw_texture_pro(self._qr_texture, source, qr_rect, rl.Vector2(0, 0), 0.0, rl.WHITE)
    else:
      rl.draw_rectangle_rounded(qr_rect, 0.1, 16, rl.Color(60, 60, 60, 255))
      gui_label(qr_rect, tr("QR Code Error"), font_size=36, color=rl.RED,
                font_weight=FontWeight.BOLD, alignment=TextAlignment.CENTER)

    qr_hint_rect = rl.Rectangle(qr_x, qr_y + qr_size + 18, qr_size, 48)
    gui_label(qr_hint_rect, tr("Scan to read terms"), font_size=36, color=rl.Color(200, 200, 200, 255),
              font_weight=FontWeight.MEDIUM, alignment=TextAlignment.CENTER)

    btn_width = (self._rect.width - 45 * 3) / 2
    self._decline_btn.render(rl.Rectangle(self._rect.x + 45, btn_y, btn_width, 160))
    self._accept_btn.render(rl.Rectangle(self._rect.x + 45 * 2 + btn_width, btn_y, btn_width, 160))

    if DEBUG:
      rl.draw_rectangle_lines_ex(welcome_rect, 3, rl.RED)
      rl.draw_rectangle_lines_ex(desc_rect, 3, rl.RED)
      rl.draw_rectangle_lines_ex(qr_rect, 3, rl.RED)

    return -1


class DeclinePage(Widget):
  def __init__(self, back_callback=None):
    super().__init__()
    self._text = Label(tr("You must accept the Terms and Conditions in order to use openpilot."),
                       font_size=90, font_weight=FontWeight.MEDIUM, text_alignment=TextAlignment.LEFT)
    self._back_btn = Button(tr("Back"), click_callback=back_callback)
    self._uninstall_btn = Button(tr("Decline, uninstall openpilot"), button_style=ButtonStyle.DANGER,
                                 click_callback=self._on_uninstall_clicked)

  def _on_uninstall_clicked(self):
    ui_state.params.put_bool("DoUninstall", True, block=True)
    gui_app.request_close()

  def _render(self, _):
    btn_y = self._rect.y + self._rect.height - 160 - 45
    btn_width = (self._rect.width - 45 * 3) / 2
    self._back_btn.render(rl.Rectangle(self._rect.x + 45, btn_y, btn_width, 160))
    self._uninstall_btn.render(rl.Rectangle(self._rect.x + 45 * 2 + btn_width, btn_y, btn_width, 160))

    # text rect in middle of top and button
    text_height = btn_y - (200 + 45)
    text_rect = rl.Rectangle(self._rect.x + 165, self._rect.y + (btn_y - text_height) / 2 + 10, self._rect.width - (165 * 2), text_height)
    if DEBUG:
      rl.draw_rectangle_lines_ex(text_rect, 3, rl.RED)
    self._text.render(text_rect)


class OnboardingWindow(Widget):
  def __init__(self):
    super().__init__()
    self._accepted_terms: bool = ui_state.params.get("HasAcceptedTerms") == terms_version
    self._training_done: bool = ui_state.params.get("CompletedTrainingVersion") == training_version

    self._state = OnboardingState.TERMS if not self._accepted_terms else OnboardingState.ONBOARDING

    # Windows
    self._terms = TermsPage(on_accept=self._on_terms_accepted, on_decline=self._on_terms_declined)
    self._training_guide: TrainingGuide | None = None
    self._decline_page = DeclinePage(back_callback=self._on_decline_back)

  @property
  def completed(self) -> bool:
    return self._accepted_terms and self._training_done

  def _on_terms_declined(self):
    self._state = OnboardingState.DECLINE

  def _on_decline_back(self):
    self._state = OnboardingState.TERMS

  def _on_terms_accepted(self):
    ui_state.params.put("HasAcceptedTerms", terms_version, block=True)
    self._terms._unload_qr_texture()
    self._state = OnboardingState.ONBOARDING
    if self._training_done:
      gui_app.pop_widget()

  def _on_completed_training(self):
    ui_state.params.put("CompletedTrainingVersion", training_version, block=True)

  def _render(self, _):
    if self._training_guide is None:
      self._training_guide = TrainingGuide(completed_callback=self._on_completed_training)

    if self._state == OnboardingState.TERMS:
      self._terms.render(self._rect)
    elif self._state == OnboardingState.ONBOARDING:
      self._training_guide.render(self._rect)
    elif self._state == OnboardingState.DECLINE:
      self._decline_page.render(self._rect)
    return -1
