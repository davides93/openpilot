from collections.abc import Callable
import raylib_nb as rl

from openpilot.common.qrcode import make_texture
from openpilot.common.swaglog import cloudlog
from openpilot.system.ui.lib.application import FontWeight, FONT_SCALE, MousePos, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.wrap_text import wrap_text
from openpilot.system.ui.widgets import Widget


class QR(Widget):
  def __init__(
    self,
    url: str | None,
    width: int = 170,
    retry_callback: Callable[[], None] | None = None,
    error_text: str | None = None,
  ):
    super().__init__()
    self._url: str | None = url
    self._retry_callback = retry_callback
    self._error_text = error_text
    self._texture: rl.Texture | None = None

    if self._url:
      self._texture = self._generate_qr_code()

    self.set_rect(rl.Rectangle(0, 0, width, width))

  def _unload_texture(self) -> None:
    if self._texture and self._texture.id != 0:
      rl.unload_texture(self._texture)
    self._texture = None

  def set_url(self, url: str | None) -> bool:
    self._unload_texture()
    self._url = url
    if self._url:
      self._texture = self._generate_qr_code()
    return self._texture is not None

  def set_error_text(self, error_text: str | None) -> None:
    self._error_text = error_text

  def set_retry_callback(self, retry_callback: Callable[[], None] | None) -> None:
    self._retry_callback = retry_callback

  def _generate_qr_code(self) -> rl.Texture | None:
    if not self._url:
      return None
    try:
      return make_texture(self._url, inverted=True)
    except Exception as e:
      cloudlog.warning(f"QR code generation failed: {e}")
      return None

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)
    if not self._texture:
      if self._retry_callback is not None:
        self._retry_callback()
      elif self._url:
        self.set_url(self._url)

  def _render(self, rect: rl.Rectangle):
    if not self._texture:
      self._render_error(rect)
      return
    scale = rect.height / self._texture.height
    pos = rl.Vector2(round(rect.x), round(rect.y))
    rl.draw_texture_ex(self._texture, pos, 0.0, scale, rl.WHITE)

  def _render_error(self, rect: rl.Rectangle) -> None:
    rl.draw_rectangle_rounded(rect, 0.12, 12, rl.Color(40, 40, 40, 255))
    rl.draw_rectangle_rounded_lines_ex(rect, 0.12, 12, 2, rl.Color(90, 90, 90, 255))

    pad = 14
    content_w = max(int(rect.width - pad * 2), 40)
    center_x = rect.x + rect.width / 2

    btn_h = 46
    btn_w = max(rect.width - pad * 2, 60)
    btn_rect = rl.Rectangle(rect.x + pad, rect.y + rect.height - btn_h - pad, btn_w, btn_h)

    text_area_h = btn_rect.y - rect.y - pad * 2
    msg_font = gui_app.font(FontWeight.NORMAL)
    msg_size = 20
    message = self._error_text or tr("QR code unavailable. Tap Retry.")
    wrapped = wrap_text(msg_font, message, msg_size, content_w)
    max_lines = max(1, int(text_area_h // (msg_size * FONT_SCALE)))
    wrapped = wrapped[:max_lines]

    total_text_h = len(wrapped) * msg_size * FONT_SCALE
    y = rect.y + pad + max(0.0, (text_area_h - total_text_h) / 2)
    for line in wrapped:
      line_size = measure_text_cached(msg_font, line, msg_size)
      rl.draw_text_ex(msg_font, line, rl.Vector2(center_x - line_size.x / 2, y), msg_size, 0.0, rl.Color(240, 240, 240, 255))
      y += msg_size * FONT_SCALE

    btn_color = rl.Color(48, 73, 244, 255) if self.is_pressed else rl.Color(70, 91, 234, 255)
    rl.draw_rectangle_rounded(btn_rect, 0.3, 10, btn_color)
    btn_font = gui_app.font(FontWeight.BOLD)
    retry_text = tr("Retry")
    retry_size = measure_text_cached(btn_font, retry_text, 24)
    rl.draw_text_ex(
      btn_font,
      retry_text,
      rl.Vector2(btn_rect.x + (btn_rect.width - retry_size.x) / 2, btn_rect.y + (btn_rect.height - retry_size.y) / 2),
      24,
      0.0,
      rl.WHITE,
    )

  def __del__(self):
    self._unload_texture()
