from collections.abc import Callable

import raylib_nb as rl

from openpilot.common.qrcode import make_texture
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.wrap_text import wrap_text
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.button import Button, ButtonStyle, IconButton
from openpilot.system.ui.widgets.label import gui_label


class NotificationDialog(Widget):
  """Full-screen modal displaying notification details, QR codes, and a dismiss action."""

  BG_COLOR = rl.Color(224, 224, 224, 255)
  BODY_TEXT_COLOR = rl.Color(60, 60, 60, 255)
  QR_ERROR_BG = rl.Color(240, 240, 240, 255)

  def __init__(self, notification: dict, on_dismiss: Callable[[], None] | None = None):
    super().__init__()
    self._notification = notification
    self._on_dismiss = on_dismiss

    self._qr_urls: list[str] = []
    self._info_cards: list[tuple[str, str]] = []
    self._has_dismiss_card = False
    self._parse_menu(notification.get("menu"))

    self._qr_textures: list[rl.Texture | None] = []
    self._qr_generated = False

    self._close_btn = IconButton(gui_app.texture("icons/close.png", 80, 80))
    self._close_btn.set_click_callback(self._close)

    self._dismiss_btn = Button(
      tr("Dismiss"),
      click_callback=self._dismiss,
      font_size=48,
      button_style=ButtonStyle.NORMAL,
      border_radius=20,
    )

  def _parse_menu(self, menu: object) -> None:
    if menu is None:
      return
    if not isinstance(menu, list):
      cloudlog.warning(f"Malformed notification menu: {menu}")
      return

    for card in menu:
      if not isinstance(card, dict):
        cloudlog.warning(f"Malformed notification menu card: {card}")
        continue

      if "qr" in card:
        qr_value = card.get("qr")
        if isinstance(qr_value, str) and qr_value:
          self._qr_urls.append(qr_value)
        else:
          cloudlog.warning(f"Malformed notification QR card: {card}")
      elif "title" in card:
        title = card.get("title")
        text = card.get("text", "")
        if isinstance(title, str) and isinstance(text, str):
          self._info_cards.append((title, text))
        else:
          cloudlog.warning(f"Malformed notification info card: {card}")
      elif card.get("button") == "dismiss":
        self._has_dismiss_card = True
      else:
        cloudlog.warning(f"Unknown notification menu card: {card}")

  def _generate_qr_textures(self) -> None:
    self._unload_qr_textures()
    for url in self._qr_urls:
      try:
        self._qr_textures.append(make_texture(url))
      except Exception:
        cloudlog.exception("QR code generation failed")
        self._qr_textures.append(None)
    self._qr_generated = True

  def _unload_qr_textures(self) -> None:
    for texture in self._qr_textures:
      if texture and texture.id != 0:
        rl.unload_texture(texture)
    self._qr_textures = []
    self._qr_generated = False

  def _close(self) -> None:
    self._unload_qr_textures()
    gui_app.pop_widget()

  def _dismiss(self) -> None:
    notification_id = self._notification.get("id")
    if notification_id is not None:
      ui_state.notifications.dismiss(notification_id)
    self._close()
    if self._on_dismiss:
      self._on_dismiss()

  def hide_event(self) -> None:
    super().hide_event()
    self._unload_qr_textures()

  def _render(self, rect: rl.Rectangle) -> int:
    rl.clear_background(self.BG_COLOR)

    if self._qr_urls and not self._qr_generated:
      self._generate_qr_textures()

    margin = 70
    content_rect = rl.Rectangle(rect.x + margin, rect.y + margin, rect.width - 2 * margin, rect.height - 2 * margin)

    # Close button
    close_size = 80
    pad = 20
    close_rect = rl.Rectangle(content_rect.x - pad, content_rect.y - pad, close_size + pad * 2, close_size + pad * 2)
    self._close_btn.render(close_rect)

    body_top = content_rect.y + close_size + 40
    dismiss_height = 110
    dismiss_width = 360
    dismiss_y = content_rect.y + content_rect.height - dismiss_height
    info_height = max(0.0, dismiss_y - body_top - 30)

    if self._qr_urls:
      left_width = int(content_rect.width * 0.5 - 20)
      right_width = content_rect.width - left_width - 40

      self._render_info_cards(rl.Rectangle(content_rect.x, body_top, left_width, info_height))
      self._dismiss_btn.render(rl.Rectangle(content_rect.x, dismiss_y, min(dismiss_width, left_width), dismiss_height))

      qr_area = rl.Rectangle(content_rect.x + left_width + 40, content_rect.y, right_width, content_rect.height)
      self._render_qr_codes(qr_area)
    else:
      self._render_info_cards(rl.Rectangle(content_rect.x, body_top, content_rect.width, info_height))
      self._dismiss_btn.render(rl.Rectangle(content_rect.x, dismiss_y, min(dismiss_width, content_rect.width), dismiss_height))

    return -1

  def _render_info_cards(self, rect: rl.Rectangle) -> None:
    title_font = gui_app.font(FontWeight.BOLD)
    body_font = gui_app.font(FontWeight.NORMAL)
    y = rect.y
    max_y = rect.y + rect.height
    width = max(int(rect.width), 1)

    cards = self._info_cards or [(tr("Notification"), tr("Dismiss this notification to return to your home screen."))]
    title_size = 64 if len(cards) == 1 else 52
    body_size = 44

    for title, text in cards:
      if y >= max_y:
        break

      if title:
        title_wrapped = wrap_text(title_font, title, title_size, width)
        rl.draw_text_ex(title_font, "\n".join(title_wrapped), rl.Vector2(rect.x, y), title_size, 0.0, rl.BLACK)
        y += len(title_wrapped) * title_size + 24

      if text and y < max_y:
        body_wrapped = wrap_text(body_font, text, body_size, width)
        rl.draw_text_ex(body_font, "\n".join(body_wrapped), rl.Vector2(rect.x, y), body_size, 0.0, self.BODY_TEXT_COLOR)
        y += len(body_wrapped) * body_size + 44

  def _render_qr_codes(self, rect: rl.Rectangle) -> None:
    count = len(self._qr_textures)
    if count == 0:
      return

    if count == 1:
      qr_size = min(rect.width, rect.height) - 40
      qr_x = rect.x + (rect.width - qr_size) // 2
      qr_y = rect.y + (rect.height - qr_size) // 2
      self._render_qr_code(self._qr_textures[0], rl.Rectangle(qr_x, qr_y, qr_size, qr_size))
      return

    spacing = 30
    slot_height = (rect.height - spacing * (count - 1)) / count
    qr_size = max(min(rect.width, slot_height) - 20, 1.0)
    total_height = count * qr_size + spacing * (count - 1)
    start_y = rect.y + (rect.height - total_height) / 2
    qr_x = rect.x + (rect.width - qr_size) / 2

    for i, texture in enumerate(self._qr_textures):
      qr_y = start_y + i * (qr_size + spacing)
      self._render_qr_code(texture, rl.Rectangle(qr_x, qr_y, qr_size, qr_size))

  def _render_qr_code(self, texture: rl.Texture | None, rect: rl.Rectangle) -> None:
    if not texture:
      rl.draw_rectangle_rounded(rect, 0.1, 20, self.QR_ERROR_BG)
      error_font = gui_app.font(FontWeight.BOLD)
      rl.draw_text_ex(
        error_font, tr("QR Code Error"), rl.Vector2(rect.x + 20, rect.y + rect.height // 2 - 15), 30, 0.0, rl.RED
      )
      return

    source = rl.Rectangle(0, 0, texture.width, texture.height)
    rl.draw_texture_pro(texture, source, rect, rl.Vector2(0, 0), 0.0, rl.WHITE)

  def __del__(self):
    self._unload_qr_textures()


class NotificationWidget(Widget):
  """Clickable home-screen notification card that opens a NotificationDialog on tap."""

  CARD_BG_COLOR = rl.Color(51, 51, 51, 255)
  CARD_PRESSED_BG_COLOR = rl.Color(66, 66, 66, 255)
  SUBTITLE_COLOR = rl.Color(170, 170, 170, 255)
  PRESSED_TINT = rl.Color(220, 220, 220, 255)

  def __init__(self, on_dismiss: Callable[[], None] | None = None):
    super().__init__()
    self._notification: dict | None = None
    self._on_dismiss = on_dismiss
    self._image_path: str | None = None
    self._texture: rl.Texture | None = None
    self._image_load_failed = False

  @property
  def notification(self) -> dict | None:
    return self._notification

  def set_notification(self, notification: dict | None) -> None:
    self._notification = notification
    image_path = notification.get("image") if isinstance(notification, dict) else None
    if image_path != self._image_path:
      self._image_path = image_path
      self._texture = None
      self._image_load_failed = False

  def _get_texture(self) -> rl.Texture | None:
    if self._texture is not None or self._image_load_failed:
      return self._texture

    if not isinstance(self._image_path, str) or not self._image_path:
      cloudlog.warning(f"Notification missing image path: {self._notification}")
      self._image_load_failed = True
      return None

    try:
      texture = gui_app.texture(self._image_path)
    except Exception as e:
      cloudlog.warning(f"Failed to load notification image {self._image_path}: {e}")
      self._image_load_failed = True
      return None

    if not texture or getattr(texture, "id", 0) == 0 or getattr(texture, "width", 0) <= 0 or getattr(texture, "height", 0) <= 0:
      cloudlog.warning(f"Failed to load notification image: {self._image_path}")
      self._image_load_failed = True
      return None

    self._texture = texture
    return texture

  def _handle_mouse_release(self, mouse_pos):
    super()._handle_mouse_release(mouse_pos)
    self._on_click()

  def _on_click(self) -> None:
    if self._notification is not None:
      gui_app.push_widget(NotificationDialog(self._notification, on_dismiss=self._on_dismiss))

  def _get_fallback_title(self) -> str:
    if isinstance(self._notification, dict):
      menu = self._notification.get("menu")
      if isinstance(menu, list):
        for card in menu:
          if isinstance(card, dict) and isinstance(card.get("title"), str) and card["title"]:
            return card["title"]
    return tr("Notification")

  def _render(self, rect: rl.Rectangle) -> None:
    if self._notification is None:
      return

    texture = self._get_texture()
    if texture is not None:
      scale = min(rect.width / texture.width, rect.height / texture.height, 1.0)
      draw_w = texture.width * scale
      draw_h = texture.height * scale
      draw_x = rect.x + (rect.width - draw_w) / 2
      draw_y = rect.y + (rect.height - draw_h) / 2
      source = rl.Rectangle(0, 0, texture.width, texture.height)
      dest = rl.Rectangle(draw_x, draw_y, draw_w, draw_h)
      tint = self.PRESSED_TINT if self.is_pressed else rl.WHITE
      rl.draw_texture_pro(texture, source, dest, rl.Vector2(0, 0), 0.0, tint)
      return

    bg_color = self.CARD_PRESSED_BG_COLOR if self.is_pressed else self.CARD_BG_COLOR
    rl.draw_rectangle_rounded(rect, 0.025, 10, bg_color)

    x, y = rect.x + 80, rect.y + 80
    w = rect.width - 160
    gui_label(rl.Rectangle(x, y, w, 90), self._get_fallback_title(), 64, font_weight=FontWeight.BOLD)
    cta_y = rect.y + rect.height - 95
    gui_label(rl.Rectangle(x, cta_y, w, 55), tr("Tap to view or dismiss"), 42, color=self.SUBTITLE_COLOR, font_weight=FontWeight.MEDIUM)
