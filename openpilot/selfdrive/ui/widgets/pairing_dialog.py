import weakref
import raylib_nb as rl

from openpilot.selfdrive.ui.lib.pairing import PairingController, PairingState
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.widgets.qr_code_dialog import QrCodeDialog
from openpilot.system.ui.lib.application import FONT_SCALE, FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.wrap_text import wrap_text
from openpilot.system.ui.widgets.button import Button, ButtonStyle


class PairingDialog(QrCodeDialog):
  """Dialog for device pairing with QR code."""

  QR_REFRESH_INTERVAL = PairingController.QR_REFRESH_INTERVAL
  ERROR_RETRY_INTERVAL = PairingController.ERROR_RETRY_INTERVAL
  PAIRED_CONFIRM_DURATION = PairingController.PAIRED_CONFIRM_DURATION

  def __init__(self):
    super().__init__()
    self._controller = PairingController(url_provider=ui_state.prime_state.get_pairing_url)
    self._dismissed = False
    self_ref = weakref.ref(self)

    def on_retry() -> None:
      if (dlg := self_ref()) is not None:
        dlg._retry_qr()

    self._retry_btn = Button(lambda: tr("Retry"), on_retry, font_size=48, button_style=ButtonStyle.PRIMARY)

  def _get_qr_url(self) -> str | None:
    return self._controller.pairing_url

  def _on_qr_generation_error(self) -> None:
    self._controller.mark_qr_error()

  def _retry_qr(self) -> None:
    if self._controller.retry():
      self._generate_qr_code()
    else:
      self._unload_qr_texture()

  def _get_dialog_copy(self) -> tuple[str, list[str]]:
    return (
      tr("Pair your device to your comma account"),
      [
        tr("Go to https://connect.comma.ai on your phone"),
        tr("Click \"add new device\" and scan the QR code on the right"),
        tr("Bookmark connect.comma.ai to your home screen to use it like an app"),
      ],
    )

  def _update_state(self):
    if self._controller.update(ui_state.prime_state.is_paired()):
      self._generate_qr_code()
    elif self._controller.state != PairingState.READY:
      self._unload_qr_texture()

    if self._controller.should_dismiss and not self._dismissed:
      self._dismissed = True
      gui_app.pop_widget()

  def _render_override(self, content_rect: rl.Rectangle) -> bool:
    if self._controller.state == PairingState.PAIRED:
      self._render_paired_confirmation(content_rect)
      return True
    return False

  def _render_paired_confirmation(self, rect: rl.Rectangle) -> None:
    card_w = min(rect.width - 120, 1200)
    card_h = min(rect.height - 160, 560)
    card_rect = rl.Rectangle(
      rect.x + (rect.width - card_w) / 2,
      rect.y + (rect.height - card_h) / 2,
      card_w,
      card_h,
    )
    rl.draw_rectangle_rounded(card_rect, 0.06, 20, rl.Color(245, 245, 245, 255))

    center_x = card_rect.x + card_rect.width / 2
    y = card_rect.y + 80

    # Success badge
    badge_radius = 52
    badge_y = y + badge_radius
    rl.draw_circle(int(center_x), int(badge_y), badge_radius, rl.Color(46, 125, 50, 255))
    bold_font = gui_app.font(FontWeight.BOLD)
    check_size = measure_text_cached(bold_font, "✓", 64)
    rl.draw_text_ex(
      bold_font,
      "✓",
      rl.Vector2(center_x - check_size.x / 2, badge_y - check_size.y / 2),
      64,
      0.0,
      rl.WHITE,
    )

    y = badge_y + badge_radius + 45

    title = tr("Device Paired")
    title_size = measure_text_cached(bold_font, title, 72)
    rl.draw_text_ex(bold_font, title, rl.Vector2(center_x - title_size.x / 2, y), 72, 0.0, rl.BLACK)
    y += title_size.y + 30

    subtitle_font = gui_app.font(FontWeight.NORMAL)
    subtitle = tr("Your device is now paired with comma connect.")
    wrapped = wrap_text(subtitle_font, subtitle, 46, int(card_rect.width - 120))
    for line in wrapped:
      line_size = measure_text_cached(subtitle_font, line, 46)
      rl.draw_text_ex(subtitle_font, line, rl.Vector2(center_x - line_size.x / 2, y), 46, 0.0, rl.Color(70, 70, 70, 255))
      y += 46 * FONT_SCALE

  def _render_qr_code(self, rect: rl.Rectangle) -> None:
    if self._controller.state == PairingState.ERROR or not self.qr_texture:
      self._render_qr_error(rect)
      return
    super()._render_qr_code(rect)

  def _render_qr_error(self, rect: rl.Rectangle) -> None:
    rl.draw_rectangle_rounded(rect, 0.06, 20, rl.Color(240, 240, 240, 255))
    pad = 50
    content_w = int(rect.width - pad * 2)
    center_x = rect.x + rect.width / 2

    error_font = gui_app.font(FontWeight.BOLD)
    body_font = gui_app.font(FontWeight.NORMAL)

    title = tr("QR Code Error")
    message = self._controller.error_message or tr("Unable to generate pairing code. Tap Retry to try again.")
    wrapped_msg = wrap_text(body_font, message, 38, content_w)

    title_h = 54
    msg_h = len(wrapped_msg) * 38 * FONT_SCALE
    btn_w = min(content_w, 360)
    btn_h = 110
    total_h = title_h + 28 + msg_h + 48 + btn_h
    y = rect.y + max(pad, (rect.height - total_h) / 2)

    title_size = measure_text_cached(error_font, title, 52)
    rl.draw_text_ex(error_font, title, rl.Vector2(center_x - title_size.x / 2, y), 52, 0.0, rl.Color(198, 40, 40, 255))
    y += title_h + 28

    for line in wrapped_msg:
      line_size = measure_text_cached(body_font, line, 38)
      rl.draw_text_ex(body_font, line, rl.Vector2(center_x - line_size.x / 2, y), 38, 0.0, rl.Color(60, 60, 60, 255))
      y += 38 * FONT_SCALE

    y += 48
    retry_rect = rl.Rectangle(center_x - btn_w / 2, y, btn_w, btn_h)
    self._retry_btn.render(retry_rect)


if __name__ == "__main__":
  gui_app.init_window("pairing device")
  pairing = PairingDialog()
  gui_app.push_widget(pairing)
  try:
    for _ in gui_app.render():
      pass
  finally:
    del pairing
