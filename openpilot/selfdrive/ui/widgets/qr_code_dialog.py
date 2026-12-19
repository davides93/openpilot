import abc
import raylib_nb as rl

from openpilot.common.qrcode import make_texture
from openpilot.common.swaglog import cloudlog
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.wrap_text import wrap_text
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.button import IconButton


class QrCodeDialog(Widget):
  """Base dialog displaying a two-column layout with numbered instructions and a QR code."""

  def __init__(self):
    super().__init__()
    self.qr_texture: rl.Texture | None = None
    self._close_btn = IconButton(gui_app.texture("icons/close.png", 80, 80))
    self._close_btn.set_click_callback(gui_app.pop_widget)

  @abc.abstractmethod
  def _get_qr_url(self) -> str | None:
    """Return the URL to encode in the QR code, or None if unavailable."""

  def _ensure_qr_code(self) -> None:
    """Optionally generate or refresh the QR code texture before rendering."""

  @abc.abstractmethod
  def _get_dialog_copy(self) -> tuple[str, list[str]]:
    """Return the dialog title and numbered instruction strings."""

  def _update_state(self):
    """Optionally check dialog state and auto-dismiss when appropriate."""

  def _on_qr_generation_error(self) -> None:
    """Optional hook invoked when QR texture generation raises an exception."""

  def _render_override(self, content_rect: rl.Rectangle) -> bool:
    """Optionally render alternate content after the close button. Return True to skip default layout."""
    return False

  def _unload_qr_texture(self) -> None:
    if self.qr_texture and self.qr_texture.id != 0:
      rl.unload_texture(self.qr_texture)
    self.qr_texture = None

  def _generate_qr_code(self) -> None:
    url = self._get_qr_url()
    if not url:
      self._unload_qr_texture()
      return

    try:
      self._unload_qr_texture()
      self.qr_texture = make_texture(url)
    except Exception:
      cloudlog.exception("QR code generation failed")
      self._unload_qr_texture()
      self._on_qr_generation_error()

  def _render(self, rect: rl.Rectangle) -> int:
    rl.clear_background(rl.Color(224, 224, 224, 255))

    self._ensure_qr_code()

    margin = 70
    content_rect = rl.Rectangle(rect.x + margin, rect.y + margin, rect.width - 2 * margin, rect.height - 2 * margin)
    y = content_rect.y

    # Close button
    close_size = 80
    pad = 20
    close_rect = rl.Rectangle(content_rect.x - pad, y - pad, close_size + pad * 2, close_size + pad * 2)
    self._close_btn.render(close_rect)

    if self._render_override(content_rect):
      return -1

    y += close_size + 40

    # Title
    title, instructions = self._get_dialog_copy()
    title_font = gui_app.font(FontWeight.NORMAL)
    left_width = int(content_rect.width * 0.5 - 15)

    title_wrapped = wrap_text(title_font, title, 75, left_width)
    rl.draw_text_ex(title_font, "\n".join(title_wrapped), rl.Vector2(content_rect.x, y), 75, 0.0, rl.BLACK)
    y += len(title_wrapped) * 75 + 60

    # Two columns: instructions and QR code
    remaining_height = content_rect.height - (y - content_rect.y)
    right_width = content_rect.width // 2 - 20

    # Instructions
    self._render_instructions(rl.Rectangle(content_rect.x, y, left_width, remaining_height), instructions)

    # QR code
    qr_size = min(right_width, content_rect.height) - 40
    qr_x = content_rect.x + left_width + 40 + (right_width - qr_size) // 2
    qr_y = content_rect.y
    self._render_qr_code(rl.Rectangle(qr_x, qr_y, qr_size, qr_size))

    return -1

  def _render_instructions(self, rect: rl.Rectangle, instructions: list[str]) -> None:
    font = gui_app.font(FontWeight.BOLD)
    y = rect.y

    for i, text in enumerate(instructions):
      circle_radius = 25
      circle_x = rect.x + circle_radius + 15
      text_x = rect.x + circle_radius * 2 + 40
      text_width = rect.width - (circle_radius * 2 + 40)

      wrapped = wrap_text(font, text, 47, int(text_width))
      text_height = len(wrapped) * 47
      circle_y = y + text_height // 2

      # Circle and number
      rl.draw_circle(int(circle_x), int(circle_y), circle_radius, rl.Color(70, 70, 70, 255))
      number = str(i + 1)
      number_size = measure_text_cached(font, number, 30)
      rl.draw_text_ex(font, number, rl.Vector2(int(circle_x - number_size.x // 2), int(circle_y - number_size.y // 2)), 30, 0, rl.WHITE)

      # Text
      rl.draw_text_ex(font, "\n".join(wrapped), rl.Vector2(text_x, y), 47, 0.0, rl.BLACK)
      y += text_height + 50

  def _render_qr_error(self, rect: rl.Rectangle) -> None:
    rl.draw_rectangle_rounded(rect, 0.1, 20, rl.Color(240, 240, 240, 255))
    error_font = gui_app.font(FontWeight.BOLD)
    rl.draw_text_ex(
      error_font, tr("QR Code Error"), rl.Vector2(rect.x + 20, rect.y + rect.height // 2 - 15), 30, 0.0, rl.RED
    )

  def _render_qr_code(self, rect: rl.Rectangle) -> None:
    if not self.qr_texture:
      self._render_qr_error(rect)
      return

    source = rl.Rectangle(0, 0, self.qr_texture.width, self.qr_texture.height)
    rl.draw_texture_pro(self.qr_texture, source, rect, rl.Vector2(0, 0), 0, rl.WHITE)

  def __del__(self):
    self._unload_qr_texture()
