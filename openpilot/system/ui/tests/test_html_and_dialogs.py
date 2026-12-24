import json
import os
import re
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, patch

import raylib_nb as rl

from openpilot.common.basedir import BASEDIR
from openpilot.common.markdown import parse_markdown
from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import MiciFccModal
from openpilot.system.ui.lib.application import FontWeight, TextAlignmentVertical, gui_app
from openpilot.system.ui.widgets import DialogResult
from openpilot.system.ui.widgets.confirm_dialog import (
  BUTTON_HEIGHT as CONFIRM_BUTTON_HEIGHT,
  MARGIN as CONFIRM_MARGIN,
  OUTER_MARGIN as CONFIRM_OUTER_MARGIN,
  TEXT_PADDING as CONFIRM_TEXT_PADDING,
  ConfirmDialog,
)
from openpilot.system.ui.widgets.html_render import ElementType, HtmlRenderer, is_tag
from openpilot.system.ui.widgets.option_dialog import (
  BUTTON_HEIGHT as OPTION_BUTTON_HEIGHT,
  ITEM_HEIGHT as OPTION_ITEM_HEIGHT,
  ITEM_SPACING as OPTION_ITEM_SPACING,
  LIST_ITEM_SPACING as OPTION_LIST_ITEM_SPACING,
  MARGIN as OPTION_MARGIN,
  TITLE_FONT_SIZE as OPTION_TITLE_FONT_SIZE,
  MultiOptionDialog,
)


def _fake_measure_text(_font, text: str, font_size: float, spacing: float = 0.0) -> rl.Vector2:
  return rl.Vector2(len(text) * font_size * 0.5, float(font_size))


class _HeadlessDialogTestCase(unittest.TestCase):
  def setUp(self):
    self._font = rl.Font()
    self._patches = [
      patch.object(gui_app, "font", return_value=self._font),
      patch.object(gui_app, "texture", side_effect=lambda _path, w, h: SimpleNamespace(width=w, height=h)),
      patch.object(type(gui_app), "mouse_events", new_callable=PropertyMock, return_value=[]),
      patch("openpilot.system.ui.widgets.html_render.measure_text_cached", side_effect=_fake_measure_text),
      patch("openpilot.system.ui.lib.wrap_text.measure_text_cached", side_effect=_fake_measure_text),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", side_effect=_fake_measure_text),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, _chars: (text, {})),
      patch("openpilot.system.ui.widgets.html_render.rl.draw_text_ex"),
      patch("openpilot.system.ui.widgets.label.rl.draw_text_ex"),
      patch("openpilot.system.ui.widgets.button.rl.draw_rectangle_rounded"),
      patch("openpilot.system.ui.widgets.button.rl.draw_rectangle_rounded_lines_ex"),
      patch("openpilot.system.ui.widgets.button.rl.draw_texture_ex"),
      patch("openpilot.system.ui.widgets.button.rl.draw_texture_v"),
      patch("openpilot.system.ui.widgets.confirm_dialog.rl.draw_rectangle_rec"),
      patch("openpilot.system.ui.widgets.confirm_dialog.rl.is_key_pressed", return_value=False),
      patch("openpilot.system.ui.widgets.option_dialog.rl.draw_rectangle_rounded"),
      patch("openpilot.system.ui.widgets.scroller_tici.rl.begin_scissor_mode"),
      patch("openpilot.system.ui.widgets.scroller_tici.rl.end_scissor_mode"),
      patch("openpilot.system.ui.lib.scroll_panel.rl.get_mouse_wheel_move", return_value=0.0),
    ]
    for p in self._patches:
      p.start()
      self.addCleanup(p.stop)


class TestHtmlRendererTagParsing(_HeadlessDialogTestCase):
  def test_is_tag_handles_case_attributes_self_closing_and_aliases(self):
    self.assertEqual(is_tag('<p class="note">'), (True, False, ElementType.P))
    self.assertEqual(is_tag('</P>'), (False, True, ElementType.P))
    self.assertEqual(is_tag('<br/>'), (True, False, ElementType.BR))
    self.assertEqual(is_tag('<BR />'), (True, False, ElementType.BR))
    self.assertEqual(is_tag('<strong>'), (True, False, ElementType.B))
    self.assertEqual(is_tag('</STRONG>'), (False, True, ElementType.B))
    self.assertEqual(is_tag('<a href="https://comma.ai">'), (False, False, None))
    self.assertEqual(is_tag('<pre>'), (False, False, None))
    self.assertEqual(is_tag('<big>'), (False, False, None))

  def test_strips_unrecognized_and_attributed_tags(self):
    samples = [
      '<p class="note">See <a href="https://comma.ai">comma.ai</a></p>',
      '<strong>Warning:</strong><br/>Restart',
      '<BR><em>text</em>',
      '<!doctype html><HTML><BODY class="x"><div id="a"><span style="color:red">Hello</span> <img src="x.png"/>world</div></BODY></HTML>',
    ]
    tag_re = re.compile(r'<[^>]+>')

    for sample in samples:
      renderer = HtmlRenderer(text=sample)
      combined = " ".join(el.content for el in renderer.elements if el.content)
      self.assertIsNone(tag_re.search(combined), f"Raw HTML tag leaked in {combined!r} from {sample!r}")

    r1 = HtmlRenderer(text='<p class="note">See <a href="https://comma.ai">comma.ai</a></p>')
    self.assertEqual([(e.type, e.content) for e in r1.elements], [(ElementType.P, "See comma.ai")])

    r2 = HtmlRenderer(text='<strong>Warning:</strong><br/>Restart')
    self.assertEqual(
      [(e.type, e.font_weight, e.content) for e in r2.elements],
      [
        (ElementType.B, FontWeight.BOLD, "Warning:"),
        (ElementType.BR, FontWeight.NORMAL, ""),
        (ElementType.P, FontWeight.NORMAL, "Restart"),
      ],
    )

    r3 = HtmlRenderer(text='<BR><em>text</em>')
    self.assertEqual(
      [(e.type, e.content) for e in r3.elements],
      [
        (ElementType.BR, ""),
        (ElementType.P, "text"),
      ],
    )

  def test_reparse_resets_indent_level(self):
    renderer = HtmlRenderer(text="<ul><ul><li>Unclosed")
    self.assertEqual(renderer.elements[0].indent_level, 2)
    renderer.parse_html_content("<p>Fresh</p>")
    self.assertEqual(renderer.elements[0].indent_level, 0)


class TestHtmlRendererNestedListWrapping(_HeadlessDialogTestCase):
  def _load_v1_release_notes_html(self) -> str:
    releases_path = os.path.join(BASEDIR, "RELEASES.md")
    with open(releases_path, encoding="utf-8") as f:
      content = f.read()
    v1_section = content.split("\n\nVersion 0.11.2")[0]
    return parse_markdown(v1_section)

  def test_releases_v1_nested_bullets_stay_within_rect_and_match_height(self):
    html_text = self._load_v1_release_notes_html()
    renderer = HtmlRenderer(text=html_text)

    indent_levels = {el.indent_level for el in renderer.elements if el.type == ElementType.LI}
    assert 2 in indent_levels and 3 in indent_levels, f"Expected nested list levels 2 and 3, got {indent_levels}"

    for width in (1000, 600, 400):
      drawn: list[tuple[str, rl.Vector2, float]] = []
      rect = rl.Rectangle(50, 40, width, 10000)
      expected_height = renderer.get_total_height(width)

      with patch(
        "openpilot.system.ui.widgets.html_render.rl.draw_text_ex",
        side_effect=lambda _f, text, pos, size, *_a, out=drawn: out.append((text, pos, size)),
      ):
        rendered_height = renderer._render(rect)

      self.assertGreater(len(drawn), 0)
      self.assertAlmostEqual(rendered_height, expected_height, places=3)

      for line, pos, size in drawn:
        line_width = _fake_measure_text(self._font, line, size).x
        self.assertLessEqual(
          pos.x + line_width,
          rect.x + rect.width,
          f"Line {line!r} overflowed rect.right at width={width}: {pos.x + line_width} > {rect.x + rect.width}",
        )

  def test_very_narrow_width_clamps_wrap_width_safely(self):
    renderer = HtmlRenderer(text="<ul><ul><ul><li>Deeply nested bullet item</li></ul></ul></ul>")
    height = renderer.get_total_height(80)
    self.assertGreater(height, 0)
    rendered = renderer._render(rl.Rectangle(0, 0, 80, height + 100))
    self.assertAlmostEqual(rendered, height, places=3)


class TestMiciFccModal(_HeadlessDialogTestCase):
  def test_scaled_font_reduces_height_and_clips_with_scissor_mode(self):
    fcc_path = os.path.join(BASEDIR, "openpilot/selfdrive/assets/offroad/mici_fcc.html")
    modal = MiciFccModal(file_path=fcc_path)
    default_renderer = HtmlRenderer(file_path=fcc_path)

    self.assertEqual(modal._content.styles[ElementType.P]["size"], 24)
    scaled_height = modal._content.get_total_height(536)
    default_height = default_renderer.get_total_height(536)
    self.assertLess(scaled_height, default_height * 0.5)

    events: list[tuple] = []
    rect = rl.Rectangle(12, 8, 536, 240)
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.rl.begin_scissor_mode",
            side_effect=lambda *args: events.append(("begin_scissor", args))),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.rl.end_scissor_mode",
            side_effect=lambda: events.append(("end_scissor",))),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.rl.draw_texture_ex",
            side_effect=lambda *_a: events.append(("draw_logo",))),
      patch("openpilot.system.ui.widgets.html_render.rl.draw_text_ex",
            side_effect=lambda *_a: events.append(("draw_text",))),
    ):
      modal._render(rect)

    self.assertEqual(events[0], ("begin_scissor", (12, 8, 536, 240)))
    self.assertEqual(events[-1], ("end_scissor",))
    assert ("draw_logo",) in events
    assert ("draw_text",) in events

  def test_end_scissor_always_runs_on_render_error(self):
    modal = MiciFccModal(text="<p>FCC notice</p>")
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.rl.begin_scissor_mode") as begin_scissor,
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.rl.end_scissor_mode") as end_scissor,
      patch.object(modal._content, "render", side_effect=RuntimeError("boom")),
    ):
      with self.assertRaises(RuntimeError):
        modal._render(rl.Rectangle(0, 0, 536, 240))

    begin_scissor.assert_called_once_with(0, 0, 536, 240)
    end_scissor.assert_called_once()

  def test_swipe_to_dismiss_enabled_at_top_and_disabled_when_scrolled(self):
    modal = MiciFccModal(text="<p>FCC notice</p>")
    modal.show_event()
    self.assertTrue(modal._back_enabled())

    modal._scroll_panel.set_offset(-100)
    self.assertFalse(modal._back_enabled())

    modal._scroll_panel.set_offset(0)
    self.assertTrue(modal._back_enabled())


class TestConfirmDialogOverflow(_HeadlessDialogTestCase):
  def _expected_geometry(self) -> tuple[rl.Rectangle, float]:
    dialog_x = CONFIRM_OUTER_MARGIN
    dialog_y = CONFIRM_OUTER_MARGIN
    dialog_w = 2160 - 2 * dialog_x
    dialog_h = 1080 - 2 * dialog_y
    text_rect = rl.Rectangle(
      dialog_x + CONFIRM_MARGIN,
      dialog_y + CONFIRM_TEXT_PADDING,
      dialog_w - 2 * CONFIRM_MARGIN,
      dialog_h - CONFIRM_BUTTON_HEIGHT - CONFIRM_MARGIN - CONFIRM_TEXT_PADDING * 2,
    )
    button_y = dialog_y + dialog_h - CONFIRM_BUTTON_HEIGHT - CONFIRM_MARGIN
    return text_rect, button_y

  def test_short_message_remains_centered_and_inside_text_rect(self):
    text_rect, button_y = self._expected_geometry()
    short_text = "\n".join(f"Line {i}" for i in range(1, 5))
    dialog = ConfirmDialog(short_text, "Confirm")

    drawn_lines: list[tuple[str, float]] = []
    with (
      patch.object(type(gui_app), "width", new_callable=PropertyMock, return_value=2160),
      patch.object(type(gui_app), "height", new_callable=PropertyMock, return_value=1080),
      patch("openpilot.system.ui.widgets.scroller_tici.rl.begin_scissor_mode") as begin_scissor,
      patch("openpilot.system.ui.widgets.label.rl.draw_text_ex", side_effect=lambda _f, text, pos, *_a: drawn_lines.append((text, pos.y))),
    ):
      dialog._render(rl.Rectangle(0, 0, 2160, 1080))

    msg_ys = [y for text, y in drawn_lines if text.startswith("Line ")]
    self.assertEqual(len(msg_ys), 4)
    begin_scissor.assert_not_called()
    self.assertEqual(dialog._label._alignment_vertical, TextAlignmentVertical.MIDDLE)
    self.assertGreaterEqual(min(msg_ys), text_rect.y)
    self.assertLessEqual(max(msg_ys) + 70, text_rect.y + text_rect.height)
    self.assertLess(max(msg_ys) + 70, button_y)

  def test_long_message_scrolls_and_clips_inside_text_rect_without_button_overlap(self):
    text_rect, button_y = self._expected_geometry()
    long_text = "\n".join(f"Overflowing plain text line {i} with enough words to fill" for i in range(1, 9))
    dialog = ConfirmDialog(long_text, "Confirm")

    with (
      patch.object(type(gui_app), "width", new_callable=PropertyMock, return_value=2160),
      patch.object(type(gui_app), "height", new_callable=PropertyMock, return_value=1080),
      patch("openpilot.system.ui.widgets.scroller_tici.rl.begin_scissor_mode") as begin_scissor,
      patch("openpilot.system.ui.widgets.scroller_tici.rl.end_scissor_mode") as end_scissor,
    ):
      dialog._render(rl.Rectangle(0, 0, 2160, 1080))

    self.assertEqual(dialog._label._alignment_vertical, TextAlignmentVertical.TOP)
    begin_scissor.assert_called_once_with(int(text_rect.x), int(text_rect.y), int(text_rect.width), int(text_rect.height))
    end_scissor.assert_called_once()
    self.assertLessEqual(text_rect.y + text_rect.height, button_y)
    self.assertGreater(dialog._label.rect.height, text_rect.height)

  def test_set_text_resets_scroll_offset(self):
    dialog = ConfirmDialog("Initial", "Confirm")
    dialog._scroller.scroll_panel.set_offset(-150.0)
    dialog.set_text("Updated message")
    self.assertEqual(dialog._scroller.scroll_panel.offset, 0.0)
    self.assertEqual(dialog._label.text, "Updated message")


class TestMultiOptionDialogInitialScroll(_HeadlessDialogTestCase):
  def _options_rect(self) -> rl.Rectangle:
    rect = rl.Rectangle(0, 0, 2160, 1080)
    dialog_rect = rl.Rectangle(rect.x + OPTION_MARGIN, rect.y + OPTION_MARGIN, rect.width - 2 * OPTION_MARGIN, rect.height - 2 * OPTION_MARGIN)
    content_rect = rl.Rectangle(
      dialog_rect.x + OPTION_MARGIN,
      dialog_rect.y + OPTION_MARGIN,
      dialog_rect.width - 2 * OPTION_MARGIN,
      dialog_rect.height - 2 * OPTION_MARGIN,
    )
    options_y = content_rect.y + OPTION_TITLE_FONT_SIZE + OPTION_ITEM_SPACING
    options_h = content_rect.height - OPTION_TITLE_FONT_SIZE - OPTION_BUTTON_HEIGHT - 2 * OPTION_ITEM_SPACING
    return rl.Rectangle(content_rect.x, options_y, content_rect.width, options_h)

  def test_all_languages_start_visible_within_valid_scroll_bounds(self):
    lang_path = os.path.join(BASEDIR, "openpilot/selfdrive/ui/translations/languages.json")
    with open(lang_path, encoding="utf-8") as f:
      languages: dict[str, str] = json.load(f)

    options_rect = self._options_rect()
    self.assertEqual(options_rect.height, 550)

    row_pitch = OPTION_ITEM_HEIGHT + OPTION_LIST_ITEM_SPACING
    max_scroll = max(0.0, len(languages) * row_pitch - options_rect.height)

    # Test both dict (as passed by DeviceLayout) and list inputs
    for options_container in (languages, list(languages.keys())):
      for idx, lang in enumerate(languages.keys()):
        dialog = MultiOptionDialog("Select a language", options_container, current=lang)
        dialog.show_event()
        dialog._render(rl.Rectangle(0, 0, 2160, 1080))

        offset = dialog.scroller.scroll_panel.offset
        self.assertLessEqual(offset, 0.0, f"Offset > 0 for {lang!r}: {offset}")
        self.assertGreaterEqual(offset, -max_scroll, f"Offset < -max_scroll for {lang!r}: {offset} < {-max_scroll}")

        btn_rect = dialog.option_buttons[idx].rect
        self.assertGreaterEqual(btn_rect.y, options_rect.y, f"{lang!r} clipped above viewport: {btn_rect.y} < {options_rect.y}")
        self.assertLessEqual(
          btn_rect.y + OPTION_ITEM_HEIGHT,
          options_rect.y + options_rect.height,
          f"{lang!r} clipped below viewport: {btn_rect.y + OPTION_ITEM_HEIGHT} > {options_rect.y + options_rect.height}",
        )

  def test_first_render_without_show_event_scrolls_and_allows_subsequent_user_scroll(self):
    options = [f"branch-{i}" for i in range(15)]
    dialog = MultiOptionDialog("Select a branch", options, current="branch-12")
    dialog._render(rl.Rectangle(0, 0, 2160, 1080))

    initial_offset = dialog.scroller.scroll_panel.offset
    self.assertLess(initial_offset, 0.0)

    # Subsequent renders must not overwrite user scrolling
    dialog.scroller.scroll_panel.set_offset(-100.0)
    dialog._render(rl.Rectangle(0, 0, 2160, 1080))
    self.assertEqual(dialog.scroller.scroll_panel.offset, -100.0)

  def test_short_list_and_unknown_current_stay_at_top(self):
    short_dialog = MultiOptionDialog("Pick", ["A", "B"], current="B")
    short_dialog.show_event()
    short_dialog._render(rl.Rectangle(0, 0, 2160, 1080))
    self.assertEqual(short_dialog.scroller.scroll_panel.offset, 0.0)

    missing_dialog = MultiOptionDialog("Pick", [f"opt-{i}" for i in range(10)], current="nonexistent")
    missing_dialog.show_event()
    missing_dialog._render(rl.Rectangle(0, 0, 2160, 1080))
    self.assertEqual(missing_dialog.scroller.scroll_panel.offset, 0.0)

  def test_callback_preserved(self):
    cb = MagicMock()
    dialog = MultiOptionDialog("Pick", ["A", "B"], current="A", callback=cb)
    with patch.object(gui_app, "pop_widget"):
      dialog._set_result(DialogResult.CONFIRM)
    cb.assert_called_once_with(DialogResult.CONFIRM)


if __name__ == "__main__":
  unittest.main()
