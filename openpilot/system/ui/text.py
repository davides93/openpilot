#!/usr/bin/env python3
import argparse
from dataclasses import dataclass
from enum import IntEnum
import json
import re
import sys
from typing import TextIO

import raylib_nb as rl
from openpilot.common.hardware import HARDWARE, PC
from openpilot.common.qrcode import make_texture
from openpilot.system.ui.lib.application import BIG_UI, FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.lib.scroll_panel import GuiScrollPanel
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.button import Button, ButtonStyle

if BIG_UI:
  MARGIN = 50
  SPACING = 40
  FONT_SIZE = 72
  LINE_HEIGHT = 80
  BUTTON_SIZE = rl.Vector2(310, 160)
else:
  MARGIN = 20
  SPACING = 30
  FONT_SIZE = 25
  LINE_HEIGHT = 25
  BUTTON_SIZE = rl.Vector2(150, 80)

DEFAULT_SUPPORT_URL = "https://flash.comma.ai"
DEFAULT_TITLE = tr_noop("openpilot recovery")
DEFAULT_SUMMARY = tr_noop("openpilot encountered an error during startup.")
NO_DETAILS_TEXT = tr_noop("No technical details were captured.")

# Known caller messages from build.py and manager.py registered for translation extraction.
_KNOWN_RECOVERY_MESSAGES = (
  tr_noop("openpilot failed to build"),
  tr_noop("openpilot could not finish building. Try rebooting, or uninstall and reset the device if this keeps happening."),
  tr_noop("openpilot failed to start"),
  tr_noop("openpilot encountered a startup error. Try rebooting, or uninstall and reset the device if this keeps happening."),
)

CARD_BG = rl.Color(27, 27, 27, 255)
LOG_BG = rl.Color(20, 20, 20, 255)
BORDER_COLOR = rl.Color(68, 68, 68, 255)
SUBTEXT_COLOR = rl.Color(215, 215, 215, 255)
MUTED_COLOR = rl.Color(158, 158, 158, 255)

DEMO_TEXT = """This is a sample text that will be wrapped and scrolled if necessary.
            The text is long enough to demonstrate scrolling and word wrapping.""" * 30


class RecoveryView(IntEnum):
  SUMMARY = 0
  DETAILS = 1
  HELP_QR = 2
  CONFIRM_UNINSTALL = 3


@dataclass(frozen=True)
class LayoutMetrics:
  margin: int
  action_bar_height: int
  action_gap: int
  content_bottom_gap: int
  title_font_size: int
  title_line_height: int
  summary_font_size: int
  summary_line_height: int
  hint_font_size: int
  hint_line_height: int
  details_header_size: int
  details_header_height: int
  details_font_size: int
  details_line_height: int
  details_padding: int
  button_font_size: int
  button_padding: int
  button_radius: int
  card_radius: int
  card_padding: int
  qr_side_width: int
  qr_side_gap: int
  confirm_margin_x: int
  confirm_margin_y: int
  confirm_button_height: int
  confirm_gap: int
  uninstall_label: str
  confirm_uninstall_label: str


@dataclass(frozen=True)
class RecoveryLayout:
  content_rect: rl.Rectangle
  action_rects: tuple[rl.Rectangle, ...]
  details_header_rect: rl.Rectangle
  details_box_rect: rl.Rectangle
  confirm_card_rect: rl.Rectangle
  confirm_cancel_rect: rl.Rectangle
  confirm_ok_rect: rl.Rectangle


def get_layout_metrics(big_ui: bool = BIG_UI) -> LayoutMetrics:
  if big_ui:
    return LayoutMetrics(
      margin=60,
      action_bar_height=140,
      action_gap=24,
      content_bottom_gap=36,
      title_font_size=84,
      title_line_height=96,
      summary_font_size=54,
      summary_line_height=68,
      hint_font_size=42,
      hint_line_height=54,
      details_header_size=48,
      details_header_height=64,
      details_font_size=40,
      details_line_height=50,
      details_padding=24,
      button_font_size=44,
      button_padding=16,
      button_radius=12,
      card_radius=20,
      card_padding=44,
      qr_side_width=540,
      qr_side_gap=60,
      confirm_margin_x=180,
      confirm_margin_y=140,
      confirm_button_height=150,
      confirm_gap=40,
      uninstall_label=tr("Uninstall / Reset"),
      confirm_uninstall_label=tr("Confirm Uninstall"),
    )
  return LayoutMetrics(
    margin=12,
    action_bar_height=54,
    action_gap=8,
    content_bottom_gap=10,
    title_font_size=30,
    title_line_height=34,
    summary_font_size=24,
    summary_line_height=28,
    hint_font_size=20,
    hint_line_height=24,
    details_header_size=20,
    details_header_height=24,
    details_font_size=20,
    details_line_height=24,
    details_padding=8,
    button_font_size=22,
    button_padding=6,
    button_radius=8,
    card_radius=12,
    card_padding=14,
    qr_side_width=0,
    qr_side_gap=0,
    confirm_margin_x=16,
    confirm_margin_y=12,
    confirm_button_height=54,
    confirm_gap=12,
    uninstall_label=tr("Uninstall"),
    confirm_uninstall_label=tr("Confirm Reset"),
  )


def compute_recovery_layout(rect: rl.Rectangle, big_ui: bool = BIG_UI) -> RecoveryLayout:
  m = get_layout_metrics(big_ui)
  usable_x = rect.x + m.margin
  usable_y = rect.y + m.margin
  usable_w = max(0.0, rect.width - m.margin * 2)
  usable_h = max(0.0, rect.height - m.margin * 2)

  action_count = 3 if m.qr_side_width > 0 else 4
  action_y = rect.y + rect.height - m.margin - m.action_bar_height
  btn_w = max(0.0, (usable_w - m.action_gap * (action_count - 1)) / action_count)
  action_rects = tuple(
    rl.Rectangle(usable_x + (btn_w + m.action_gap) * i, action_y, btn_w, m.action_bar_height)
    for i in range(action_count)
  )

  content_h = max(0.0, usable_h - m.action_bar_height - m.content_bottom_gap)
  content_rect = rl.Rectangle(usable_x, usable_y, usable_w, content_h)

  details_header_rect = rl.Rectangle(content_rect.x, content_rect.y, content_rect.width, m.details_header_height)
  details_gap = 12 if big_ui else 4
  details_box_y = details_header_rect.y + details_header_rect.height + details_gap
  details_box_h = max(0.0, content_rect.y + content_rect.height - details_box_y)
  details_box_rect = rl.Rectangle(content_rect.x, details_box_y, content_rect.width, details_box_h)

  confirm_card_rect = rl.Rectangle(
    rect.x + m.confirm_margin_x,
    rect.y + m.confirm_margin_y,
    max(0.0, rect.width - m.confirm_margin_x * 2),
    max(0.0, rect.height - m.confirm_margin_y * 2),
  )
  confirm_inner_w = max(0.0, confirm_card_rect.width - m.card_padding * 2)
  confirm_btn_w = max(0.0, (confirm_inner_w - m.confirm_gap) / 2.0)
  confirm_btn_y = confirm_card_rect.y + confirm_card_rect.height - m.card_padding - m.confirm_button_height
  confirm_cancel_rect = rl.Rectangle(confirm_card_rect.x + m.card_padding, confirm_btn_y, confirm_btn_w, m.confirm_button_height)
  confirm_ok_rect = rl.Rectangle(
    confirm_card_rect.x + m.card_padding + confirm_btn_w + m.confirm_gap,
    confirm_btn_y,
    confirm_btn_w,
    m.confirm_button_height,
  )

  return RecoveryLayout(
    content_rect=content_rect,
    action_rects=action_rects,
    details_header_rect=details_header_rect,
    details_box_rect=details_box_rect,
    confirm_card_rect=confirm_card_rect,
    confirm_cancel_rect=confirm_cancel_rect,
    confirm_ok_rect=confirm_ok_rect,
  )


def _split_long_token(token: str, font: rl.Font, font_size: int, max_width: float) -> list[str]:
  if not token or max_width <= 0:
    return [token] if token else []
  parts: list[str] = []
  chunk = ""
  for ch in token:
    candidate = chunk + ch
    if chunk and measure_text_cached(font, candidate, font_size).x > max_width:
      parts.append(chunk)
      chunk = ch
    else:
      chunk = candidate
  if chunk:
    parts.append(chunk)
  return parts


def wrap_text(text: str, font_size: int, max_width: float, font: rl.Font | None = None) -> list[str]:
  lines: list[str] = []
  font = font if font is not None else gui_app.font()

  for paragraph in text.split("\n"):
    if not paragraph.strip():
      # Don't add empty lines first, ensuring wrap_text("") returns []
      if lines:
        lines.append("")
      continue
    indent = paragraph[:len(paragraph) - len(paragraph.lstrip())]
    current_line = indent
    tokens = re.split(r"(\s+|-)", paragraph[len(indent):])
    while len(tokens):
      word = tokens.pop(0)
      sep = tokens.pop(0) if tokens else ""
      piece = word + sep
      test_line = current_line + piece
      if measure_text_cached(font, test_line, font_size).x <= max_width:
        current_line = test_line
      else:
        if current_line.strip():
          lines.append(current_line.rstrip())
          current_line = ""
        if measure_text_cached(font, piece.rstrip(), font_size).x <= max_width:
          current_line = piece
        else:
          chunks = _split_long_token(piece.rstrip(), font, font_size, max_width)
          if chunks:
            lines.extend(chunks[:-1])
            current_line = chunks[-1] + (sep if sep.isspace() else "")
    current_line = current_line.rstrip()
    if current_line:
      lines.append(current_line)

  return lines


def _draw_rounded_card(rect: rl.Rectangle, radius: int, fill: rl.Color, border: rl.Color | None = None) -> None:
  min_side = min(rect.width, rect.height)
  roundness = min(1.0, radius / (min_side / 2.0)) if min_side > 0 else 0.0
  rl.draw_rectangle_rounded(rect, roundness, 10, fill)
  if border is not None:
    rl.draw_rectangle_rounded_lines_ex(rect, roundness, 10, 2, border)


class TextWindow(Widget):
  def __init__(self, text: str = "", *, title: str | None = None, summary: str | None = None,
               details: str | None = None, support_url: str | None = None, big_ui: bool | None = None):
    super().__init__()
    self._big_ui = BIG_UI if big_ui is None else big_ui
    self._structured = any(v is not None for v in (title, summary, details, support_url))
    self._metrics = get_layout_metrics(self._big_ui)
    self._view = RecoveryView.SUMMARY
    self._prev_view = RecoveryView.SUMMARY

    self._title = tr(title if title is not None else DEFAULT_TITLE)
    self._summary = tr(summary if summary is not None else DEFAULT_SUMMARY)
    raw_details = details if details is not None else text
    self._details_text = raw_details if raw_details.strip() else tr(NO_DETAILS_TEXT)
    self._support_url = support_url if support_url is not None else DEFAULT_SUPPORT_URL
    self._plain_text = text

    self._scroll_panel = GuiScrollPanel()
    self._qr_texture: rl.Texture | None = None
    self._qr_attempted = False

    self._details_wrap_width: float | None = None
    self._details_lines: list[str] = []
    self._details_content_rect = rl.Rectangle(0, 0, 0, 0)

    self._summary_wrap_width: float | None = None
    self._title_lines: list[str] = []
    self._summary_lines: list[str] = []
    self._hint_lines: list[str] = []
    self._confirm_wrap_width: float | None = None
    self._confirm_lines: list[str] = []

    button_text = tr("Exit") if PC else tr("Reboot")
    if not self._structured:
      self._textarea_rect = rl.Rectangle(MARGIN, MARGIN, gui_app.width - MARGIN * 2,
                                         max(0.0, gui_app.height - MARGIN * 2 - BUTTON_SIZE.y - SPACING // 2))
      self._wrapped_lines = wrap_text(text, FONT_SIZE, max(20.0, self._textarea_rect.width - 20))
      self._content_rect = rl.Rectangle(0, 0, max(20.0, self._textarea_rect.width - 20), len(self._wrapped_lines) * LINE_HEIGHT)
      self._scroll_panel._offset_filter_y.x = -max(self._content_rect.height - self._textarea_rect.height, 0)
      self._button = Button(button_text, click_callback=self._on_reboot_clicked, button_style=ButtonStyle.TRANSPARENT_WHITE_BORDER, font_size=FONT_SIZE)
    else:
      m = self._metrics
      self._reboot_button = Button(
        button_text,
        click_callback=self._on_reboot_clicked,
        button_style=ButtonStyle.PRIMARY,
        font_size=m.button_font_size,
        text_padding=m.button_padding,
        border_radius=m.button_radius,
      )
      self._uninstall_button = Button(
        m.uninstall_label,
        click_callback=self._on_uninstall_clicked,
        button_style=ButtonStyle.DANGER,
        font_size=m.button_font_size,
        text_padding=m.button_padding,
        border_radius=m.button_radius,
      )
      self._details_button = Button(
        tr("Details"),
        click_callback=self._on_details_toggled,
        button_style=ButtonStyle.NORMAL,
        font_size=m.button_font_size,
        text_padding=m.button_padding,
        border_radius=m.button_radius,
      )
      self._help_qr_button = Button(
        tr("Help QR"),
        click_callback=self._on_help_qr_toggled,
        button_style=ButtonStyle.NORMAL,
        font_size=m.button_font_size,
        text_padding=m.button_padding,
        border_radius=m.button_radius,
      )
      self._confirm_cancel_button = Button(
        tr("Cancel"),
        click_callback=self._on_confirm_cancel,
        button_style=ButtonStyle.NORMAL,
        font_size=m.button_font_size,
        text_padding=m.button_padding,
        border_radius=m.button_radius,
      )
      self._confirm_uninstall_button = Button(
        m.confirm_uninstall_label,
        click_callback=self._on_confirm_uninstall,
        button_style=ButtonStyle.DANGER,
        font_size=m.button_font_size,
        text_padding=m.button_padding,
        border_radius=m.button_radius,
      )

  @property
  def view(self) -> RecoveryView:
    return self._view

  @property
  def structured(self) -> bool:
    return self._structured

  @staticmethod
  def _on_reboot_clicked():
    gui_app.request_close()
    if not PC:
      HARDWARE.reboot()

  def _on_uninstall_clicked(self):
    if self._view != RecoveryView.CONFIRM_UNINSTALL:
      self._prev_view = self._view
      self._view = RecoveryView.CONFIRM_UNINSTALL

  def _on_confirm_cancel(self):
    self._view = self._prev_view if self._prev_view != RecoveryView.CONFIRM_UNINSTALL else RecoveryView.SUMMARY
    self._sync_toggle_buttons()

  def _on_confirm_uninstall(self):
    gui_app.request_close()
    if PC:
      print("PC mode: Uninstall/Reset confirmed; closing without modifying host files.")
    else:
      HARDWARE.uninstall()

  def _on_details_toggled(self):
    self._view = RecoveryView.SUMMARY if self._view == RecoveryView.DETAILS else RecoveryView.DETAILS
    self._sync_toggle_buttons()

  def _on_help_qr_toggled(self):
    if self._metrics.qr_side_width > 0:
      return
    self._view = RecoveryView.SUMMARY if self._view == RecoveryView.HELP_QR else RecoveryView.HELP_QR
    self._sync_toggle_buttons()

  def _sync_toggle_buttons(self):
    if not self._structured:
      return
    if self._view == RecoveryView.DETAILS:
      self._details_button.set_text(tr("Summary"))
      self._details_button.set_button_style(ButtonStyle.TRANSPARENT_WHITE_BORDER)
    else:
      self._details_button.set_text(tr("Details"))
      self._details_button.set_button_style(ButtonStyle.NORMAL)

    if self._metrics.qr_side_width == 0:
      if self._view == RecoveryView.HELP_QR:
        self._help_qr_button.set_text(tr("Summary"))
        self._help_qr_button.set_button_style(ButtonStyle.TRANSPARENT_WHITE_BORDER)
      else:
        self._help_qr_button.set_text(tr("Help QR"))
        self._help_qr_button.set_button_style(ButtonStyle.NORMAL)

  def _ensure_qr_texture(self) -> rl.Texture | None:
    if not self._qr_attempted:
      self._qr_attempted = True
      try:
        self._qr_texture = make_texture(self._support_url, inverted=False)
      except Exception:
        self._qr_texture = None
    return self._qr_texture

  def _draw_qr(self, rect: rl.Rectangle) -> None:
    texture = self._ensure_qr_texture()
    if texture is None or texture.height <= 0 or texture.width <= 0:
      fallback = tr("Visit {}").format(self._support_url)
      rl.draw_text_ex(gui_app.font(), fallback, rl.Vector2(rect.x, rect.y), self._metrics.hint_font_size, 0, SUBTEXT_COLOR)
      return
    side = min(rect.width, rect.height)
    scale = side / texture.height
    pos = rl.Vector2(round(rect.x + (rect.width - side) / 2.0), round(rect.y + (rect.height - side) / 2.0))
    rl.draw_texture_ex(texture, pos, 0.0, scale, rl.WHITE)

  def _ensure_summary_wrapped(self, max_width: float) -> None:
    if self._summary_wrap_width == max_width:
      return
    m = self._metrics
    self._summary_wrap_width = max_width
    self._title_lines = wrap_text(self._title, m.title_font_size, max_width, font=gui_app.font(FontWeight.BOLD))
    self._summary_lines = wrap_text(self._summary, m.summary_font_size, max_width, font=gui_app.font())
    if self._big_ui:
      hint = tr("Tap Details to inspect technical logs, or Uninstall / Reset to restore your device.")
      self._hint_lines = wrap_text(hint, m.hint_font_size, max_width, font=gui_app.font())
    else:
      self._hint_lines = []

  def _ensure_details_wrapped(self, log_rect: rl.Rectangle) -> None:
    m = self._metrics
    inner_w = max(20.0, log_rect.width - m.details_padding * 2)
    if self._details_wrap_width == inner_w:
      return
    self._details_wrap_width = inner_w
    self._details_lines = wrap_text(self._details_text, m.details_font_size, inner_w, font=gui_app.font())
    self._details_content_rect = rl.Rectangle(0, 0, inner_w, len(self._details_lines) * m.details_line_height)
    inner_h = max(0.0, log_rect.height - m.details_padding * 2)
    self._scroll_panel._offset_filter_y.x = -max(self._details_content_rect.height - inner_h, 0.0)

  def _render_plain(self, rect: rl.Rectangle) -> None:
    scroll = self._scroll_panel.update(self._textarea_rect, self._content_rect)
    rl.begin_scissor_mode(int(self._textarea_rect.x), int(self._textarea_rect.y), int(self._textarea_rect.width), int(self._textarea_rect.height))
    for i, line in enumerate(self._wrapped_lines):
      position = rl.Vector2(self._textarea_rect.x, self._textarea_rect.y + scroll + i * LINE_HEIGHT)
      if position.y + LINE_HEIGHT < self._textarea_rect.y or position.y > self._textarea_rect.y + self._textarea_rect.height:
        continue
      rl.draw_text_ex(gui_app.font(), line, position, FONT_SIZE, 0, rl.WHITE)
    rl.end_scissor_mode()

    button_bounds = rl.Rectangle(rect.width - MARGIN - BUTTON_SIZE.x - SPACING, rect.height - MARGIN - BUTTON_SIZE.y, BUTTON_SIZE.x, BUTTON_SIZE.y)
    self._button.render(button_bounds)

  def _render_summary(self, content_rect: rl.Rectangle) -> None:
    m = self._metrics
    text_width = content_rect.width - (m.qr_side_width + m.qr_side_gap if m.qr_side_width > 0 else 0)
    self._ensure_summary_wrapped(max(60.0, text_width))

    rl.begin_scissor_mode(int(content_rect.x), int(content_rect.y), int(text_width), int(content_rect.height))
    y = content_rect.y
    bold_font = gui_app.font(FontWeight.BOLD)
    regular_font = gui_app.font()

    for line in self._title_lines:
      rl.draw_text_ex(bold_font, line, rl.Vector2(content_rect.x, y), m.title_font_size, 0, rl.WHITE)
      y += m.title_line_height

    y += 28 if self._big_ui else 8
    for line in self._summary_lines:
      if y + m.summary_line_height > content_rect.y + content_rect.height:
        break
      rl.draw_text_ex(regular_font, line, rl.Vector2(content_rect.x, y), m.summary_font_size, 0, SUBTEXT_COLOR)
      y += m.summary_line_height

    if self._hint_lines:
      y += 24
      for line in self._hint_lines:
        if y + m.hint_line_height > content_rect.y + content_rect.height:
          break
        rl.draw_text_ex(regular_font, line, rl.Vector2(content_rect.x, y), m.hint_font_size, 0, MUTED_COLOR)
        y += m.hint_line_height
    rl.end_scissor_mode()

    if m.qr_side_width > 0:
      panel_rect = rl.Rectangle(
        content_rect.x + content_rect.width - m.qr_side_width,
        content_rect.y,
        m.qr_side_width,
        content_rect.height,
      )
      _draw_rounded_card(panel_rect, m.card_radius, CARD_BG, BORDER_COLOR)
      qr_size = min(panel_rect.width - m.card_padding * 2, panel_rect.height - m.card_padding * 2 - 140)
      qr_rect = rl.Rectangle(
        panel_rect.x + (panel_rect.width - qr_size) / 2.0,
        panel_rect.y + m.card_padding,
        qr_size,
        qr_size,
      )
      self._draw_qr(qr_rect)
      label_y = qr_rect.y + qr_rect.height + 24
      heading = tr("Recovery Help")
      heading_max_w = max(40.0, panel_rect.width - m.card_padding)
      heading_size = 44
      heading_w = measure_text_cached(bold_font, heading, heading_size).x
      if heading_w > heading_max_w:
        heading_size = max(24, int(heading_size * (heading_max_w / heading_w)))
        heading_w = measure_text_cached(bold_font, heading, heading_size).x
      rl.draw_text_ex(bold_font, heading, rl.Vector2(panel_rect.x + (panel_rect.width - heading_w) / 2.0, label_y), heading_size, 0, rl.WHITE)
      url_short = self._support_url.removeprefix("https://").removeprefix("http://")
      url_w = measure_text_cached(regular_font, url_short, 38).x
      rl.draw_text_ex(regular_font, url_short, rl.Vector2(panel_rect.x + (panel_rect.width - url_w) / 2.0, label_y + 54), 38, 0, MUTED_COLOR)

  def _render_details(self, layout: RecoveryLayout) -> None:
    m = self._metrics
    bold_font = gui_app.font(FontWeight.BOLD)
    regular_font = gui_app.font()

    header_text = tr("{} - Technical Details").format(self._title) if self._big_ui else tr("Technical Details")
    rl.draw_text_ex(bold_font, header_text, rl.Vector2(layout.details_header_rect.x, layout.details_header_rect.y), m.details_header_size, 0, SUBTEXT_COLOR)

    log_rect = layout.details_box_rect
    _draw_rounded_card(log_rect, m.card_radius, LOG_BG, BORDER_COLOR)
    self._ensure_details_wrapped(log_rect)

    viewport = rl.Rectangle(
      log_rect.x + m.details_padding,
      log_rect.y + m.details_padding,
      max(0.0, log_rect.width - m.details_padding * 2),
      max(0.0, log_rect.height - m.details_padding * 2),
    )
    scroll = self._scroll_panel.update(viewport, self._details_content_rect)
    rl.begin_scissor_mode(int(viewport.x), int(viewport.y), int(viewport.width), int(viewport.height))
    for i, line in enumerate(self._details_lines):
      position = rl.Vector2(viewport.x, viewport.y + scroll + i * m.details_line_height)
      if position.y + m.details_line_height < viewport.y or position.y > viewport.y + viewport.height:
        continue
      rl.draw_text_ex(regular_font, line, position, m.details_font_size, 0, rl.WHITE)
    rl.end_scissor_mode()

  def _render_help_qr(self, content_rect: rl.Rectangle) -> None:
    m = self._metrics
    bold_font = gui_app.font(FontWeight.BOLD)
    regular_font = gui_app.font()
    _draw_rounded_card(content_rect, m.card_radius, CARD_BG, BORDER_COLOR)

    pad = m.card_padding
    inner_h = max(0.0, content_rect.height - pad * 2)
    qr_size = min(inner_h, 480.0 if self._big_ui else 132.0)
    qr_rect = rl.Rectangle(
      content_rect.x + pad,
      content_rect.y + (content_rect.height - qr_size) / 2.0,
      qr_size,
      qr_size,
    )
    self._draw_qr(qr_rect)

    text_x = qr_rect.x + qr_rect.width + (48 if self._big_ui else 16)
    text_w = max(40.0, content_rect.x + content_rect.width - pad - text_x)
    text_y = content_rect.y + pad

    rl.begin_scissor_mode(int(text_x), int(content_rect.y + pad), int(text_w), int(inner_h))
    heading = tr("Recovery & Support") if self._big_ui else tr("Recovery Help")
    heading_size = 70 if self._big_ui else 28
    heading_lh = 84 if self._big_ui else 32
    rl.draw_text_ex(bold_font, heading, rl.Vector2(text_x, text_y), heading_size, 0, rl.WHITE)
    y = text_y + heading_lh + (20 if self._big_ui else 6)

    if self._big_ui:
      body = tr("Scan the QR code with your phone or visit {} for recovery and reflash instructions.").format(self._support_url)
    else:
      url_short = self._support_url.removeprefix("https://").removeprefix("http://")
      body = tr("Scan QR or visit:\n{}").format(url_short)
    body_size = 48 if self._big_ui else 22
    body_lh = 60 if self._big_ui else 26
    for line in wrap_text(body, body_size, text_w, font=regular_font):
      if y + body_lh > content_rect.y + content_rect.height - pad:
        break
      rl.draw_text_ex(regular_font, line, rl.Vector2(text_x, y), body_size, 0, SUBTEXT_COLOR)
      y += body_lh
    rl.end_scissor_mode()

  def _render_confirm_uninstall(self, layout: RecoveryLayout) -> None:
    m = self._metrics
    bold_font = gui_app.font(FontWeight.BOLD)
    regular_font = gui_app.font()
    card = layout.confirm_card_rect
    _draw_rounded_card(card, m.card_radius, CARD_BG, BORDER_COLOR)

    pad = m.card_padding
    text_w = max(40.0, card.width - pad * 2)
    text_x = card.x + pad
    y = card.y + pad

    heading = tr("Uninstall & Reset Device?") if self._big_ui else tr("Uninstall & Reset?")
    heading_size = 74 if self._big_ui else 28
    heading_lh = 88 if self._big_ui else 32
    rl.draw_text_ex(bold_font, heading, rl.Vector2(text_x, y), heading_size, 0, rl.WHITE)
    y += heading_lh + (24 if self._big_ui else 6)

    if self._confirm_wrap_width != text_w:
      self._confirm_wrap_width = text_w
      if self._big_ui:
        body = tr("This will reboot into the factory reset screen so you can erase and reinstall openpilot. Saved routes and settings may be erased.")
        if PC:
          body += "\n\n" + tr("(PC mode: closes without modifying host files.)")
      else:
        body = tr("Reboot into factory reset to erase & reinstall openpilot?")
        if PC:
          body = tr("PC mode: closes without modifying host files.")
      self._confirm_lines = wrap_text(body, m.summary_font_size, text_w, font=regular_font)

    max_text_y = layout.confirm_cancel_rect.y - (20 if self._big_ui else 8)
    for line in self._confirm_lines:
      if y + m.summary_line_height > max_text_y:
        break
      rl.draw_text_ex(regular_font, line, rl.Vector2(text_x, y), m.summary_font_size, 0, SUBTEXT_COLOR)
      y += m.summary_line_height

    self._confirm_cancel_button.render(layout.confirm_cancel_rect)
    self._confirm_uninstall_button.render(layout.confirm_ok_rect)

  def _render(self, rect: rl.Rectangle):
    if not self._structured:
      self._render_plain(rect)
      return

    layout = compute_recovery_layout(rect, self._big_ui)
    if self._view == RecoveryView.CONFIRM_UNINSTALL:
      self._render_confirm_uninstall(layout)
      return

    if self._view == RecoveryView.SUMMARY:
      self._render_summary(layout.content_rect)
    elif self._view == RecoveryView.DETAILS:
      self._render_details(layout)
    elif self._view == RecoveryView.HELP_QR and self._metrics.qr_side_width == 0:
      self._render_help_qr(layout.content_rect)

    self._reboot_button.render(layout.action_rects[0])
    self._uninstall_button.render(layout.action_rects[1])
    self._details_button.render(layout.action_rects[2])
    if self._metrics.qr_side_width == 0:
      self._help_qr_button.render(layout.action_rects[3])

  def __del__(self):
    if self._qr_texture is not None and self._qr_texture.id != 0:
      try:
        rl.unload_texture(self._qr_texture)
      except Exception:
        pass


def parse_args(argv: list[str], stdin: TextIO | None = None) -> dict[str, str | None]:
  parser = argparse.ArgumentParser(description="Display boot recovery or plain text viewer.")
  parser.add_argument("text", nargs="?", default=None, help="Plain text message to display.")
  parser.add_argument("--json", action="store_true", help="Read structured recovery JSON payload from stdin.")
  parser.add_argument("--title", default=None, help="Structured recovery heading.")
  parser.add_argument("--summary", default=None, help="Structured recovery user-facing summary.")
  parser.add_argument("--details", default=None, help="Structured technical details/logs.")
  parser.add_argument("--support-url", default=None, help="Support/recovery documentation URL for QR code.")
  args = parser.parse_args(argv)

  if args.json:
    stream = stdin if stdin is not None else sys.stdin
    raw = stream.read()
    try:
      data = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
      return {"text": raw, "title": None, "summary": None, "details": None, "support_url": None}
    if not isinstance(data, dict):
      return {"text": str(data), "title": None, "summary": None, "details": None, "support_url": None}
    return {
      "text": str(data["text"]) if data.get("text") is not None else "",
      "title": str(data["title"]) if data.get("title") is not None else None,
      "summary": str(data["summary"]) if data.get("summary") is not None else None,
      "details": str(data["details"]) if data.get("details") is not None else None,
      "support_url": str(data["support_url"]) if data.get("support_url") is not None else None,
    }

  has_structured = any(v is not None for v in (args.title, args.summary, args.details, args.support_url))
  if has_structured:
    return {
      "text": args.text or "",
      "title": args.title,
      "summary": args.summary,
      "details": args.details,
      "support_url": args.support_url,
    }

  return {
    "text": args.text if args.text is not None else DEMO_TEXT,
    "title": None,
    "summary": None,
    "details": None,
    "support_url": None,
  }


if __name__ == "__main__":
  parsed = parse_args(sys.argv[1:])
  gui_app.init_window("Text Viewer")
  text_window = TextWindow(
    parsed["text"] or "",
    title=parsed["title"],
    summary=parsed["summary"],
    details=parsed["details"],
    support_url=parsed["support_url"],
  )
  for _ in gui_app.render():
    text_window.render(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
