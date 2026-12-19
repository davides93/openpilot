import unittest
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

import raylib_nb as rl

from openpilot.system.ui.widgets import label as label_mod
from openpilot.system.ui.widgets.label import Label


def _make_font(texture_id: int) -> SimpleNamespace:
  return SimpleNamespace(texture=SimpleNamespace(id=texture_id))


def _make_icon(width: int, height: int = 40) -> rl.Texture:
  return cast(rl.Texture, SimpleNamespace(width=width, height=height))


class TestLabelLayoutCache(unittest.TestCase):
  def setUp(self):
    self.primary_font = _make_font(1)
    self.fallback_font = _make_font(2)
    self.use_fallback = False

    self.char_width_scale = {1: 10.0, 2: 20.0}

    def fake_font_fallback(font):
      return self.fallback_font if self.use_fallback else font

    def fake_measure(font, text, font_size, spacing=0):
      active = fake_font_fallback(font)
      scale = self.char_width_scale[active.texture.id] * (font_size / 50.0)
      return rl.Vector2(len(text) * scale, float(font_size))

    def fake_wrap(font, text, font_size, max_width, spacing=0):
      if not text or max_width <= 0:
        return []
      words = text.split()
      lines: list[str] = []
      current: list[str] = []
      for word in words:
        candidate = " ".join(current + [word])
        if fake_measure(font, candidate, font_size, spacing).x <= max_width or not current:
          current.append(word)
        else:
          lines.append(" ".join(current))
          current = [word]
      if current:
        lines.append(" ".join(current))
      return lines

    patchers = [
      patch.object(label_mod.gui_app, "font", return_value=self.primary_font),
      patch.object(label_mod, "font_fallback", side_effect=fake_font_fallback),
      patch.object(label_mod, "measure_text_cached", side_effect=fake_measure),
      patch.object(label_mod, "wrap_text", side_effect=fake_wrap),
      patch.object(label_mod.rl, "draw_text_ex"),
      patch.object(label_mod.rl, "draw_texture_v"),
    ]
    self.mocks = [p.start() for p in patchers]
    for p in patchers:
      self.addCleanup(p.stop)

    self.mock_font_fallback = self.mocks[1]
    self.mock_measure = self.mocks[2]
    self.mock_wrap = self.mocks[3]
    self.mock_draw_text = self.mocks[4]
    self.mock_draw_texture = self.mocks[5]

  def test_lazy_init_and_setters_skip_eager_relayout(self):
    lbl = Label("Hello World", font_size=50)
    lbl.set_text("Updated Text")
    lbl.set_font_size(60)

    self.mock_wrap.assert_not_called()
    self.mock_measure.assert_not_called()

    lbl.render(rl.Rectangle(0, 0, 400, 100))
    self.assertEqual(self.mock_wrap.call_count, 1)
    self.assertGreater(self.mock_measure.call_count, 0)
    self.assertEqual(lbl._text_wrapped, ["Updated Text"])

  def test_repeated_render_with_unchanged_static_text_hits_cache(self):
    lbl = Label("Static Label", font_size=50)
    rect = rl.Rectangle(10, 20, 300, 100)

    lbl.render(rect)
    self.assertEqual(self.mock_wrap.call_count, 1)
    self.assertEqual(self.mock_measure.call_count, 1)

    self.mock_wrap.reset_mock()
    self.mock_measure.reset_mock()
    self.mock_draw_text.reset_mock()

    for _ in range(5):
      lbl.render(rect)

    self.mock_wrap.assert_not_called()
    self.mock_measure.assert_not_called()
    self.assertEqual(self.mock_draw_text.call_count, 5)

  def test_callable_text_caches_unchanged_output_and_invalidates_on_change(self):
    value = "Initial"
    call_count = 0

    def get_text():
      nonlocal call_count
      call_count += 1
      return value

    lbl = Label(get_text, font_size=50)
    rect = rl.Rectangle(0, 0, 400, 100)

    lbl.render(rect)
    self.assertEqual(call_count, 1)
    self.assertEqual(self.mock_wrap.call_count, 1)
    self.assertEqual(lbl._text_wrapped, ["Initial"])

    self.mock_wrap.reset_mock()
    self.mock_measure.reset_mock()

    lbl.render(rect)
    lbl.render(rect)
    self.assertEqual(call_count, 3)
    self.mock_wrap.assert_not_called()
    self.mock_measure.assert_not_called()

    value = "Changed Text"
    lbl.render(rect)
    self.assertEqual(call_count, 4)
    self.assertEqual(self.mock_wrap.call_count, 1)
    self.assertEqual(self.mock_measure.call_count, 1)
    self.assertEqual(lbl._text_wrapped, ["Changed Text"])

  def test_set_text_and_set_font_size_invalidate_cache_on_next_render(self):
    lbl = Label("First", font_size=50)
    rect = rl.Rectangle(0, 0, 400, 100)

    lbl.render(rect)
    self.mock_wrap.reset_mock()
    self.mock_measure.reset_mock()

    lbl.set_text("Second")
    self.mock_wrap.assert_not_called()
    lbl.render(rect)
    self.assertEqual(self.mock_wrap.call_count, 1)
    self.assertEqual(lbl._text_wrapped, ["Second"])

    self.mock_wrap.reset_mock()
    self.mock_measure.reset_mock()

    lbl.set_font_size(80)
    self.mock_wrap.assert_not_called()
    lbl.render(rect)
    self.assertEqual(self.mock_wrap.call_count, 1)
    self.assertEqual(self.mock_measure.call_count, 1)

  def test_rect_width_change_invalidates_cache_but_position_change_does_not(self):
    lbl = Label("Hello World Again", font_size=50)
    lbl.render(rl.Rectangle(0, 0, 500, 100))
    self.assertEqual(lbl._text_wrapped, ["Hello World Again"])

    self.mock_wrap.reset_mock()
    self.mock_measure.reset_mock()

    # Position and height change with same width should hit cache
    lbl.render(rl.Rectangle(50, 80, 500, 200))
    self.mock_wrap.assert_not_called()
    self.mock_measure.assert_not_called()

    # Width change should invalidate cache and rewrap
    lbl.set_rect(rl.Rectangle(50, 80, 100, 200))
    lbl.render()
    self.assertEqual(self.mock_wrap.call_count, 1)
    self.assertEqual(lbl._text_wrapped, ["Hello", "World", "Again"])

  def test_cached_render_preserves_alignment_and_line_scale_positions(self):
    lbl = Label("Hello World", font_size=50, line_scale=1.2)
    rect = rl.Rectangle(10, 20, 100, 200)

    lbl.render(rect)
    first_frame_calls = list(self.mock_draw_text.call_args_list)
    self.assertEqual(len(first_frame_calls), 2)

    self.mock_draw_text.reset_mock()
    self.mock_wrap.reset_mock()
    self.mock_measure.reset_mock()

    lbl.render(rect)
    self.mock_wrap.assert_not_called()
    self.mock_measure.assert_not_called()
    second_frame_calls = list(self.mock_draw_text.call_args_list)
    self.assertEqual(len(second_frame_calls), 2)

    for (args1, _), (args2, _) in zip(first_frame_calls, second_frame_calls, strict=True):
      self.assertEqual(args1[1], args2[1])
      self.assertEqual((args1[2].x, args1[2].y), (args2[2].x, args2[2].y))
      self.assertEqual(args1[3], args2[3])

  def test_elide_right_caches_binary_search_and_accounts_for_icon_width(self):
    icon = _make_icon(width=50)
    lbl = Label("VeryLongConfigurationOptionName", font_size=50, text_padding=10, icon=icon, elide_right=True)
    rect = rl.Rectangle(0, 0, 200, 100)

    lbl.render(rect)
    self.mock_wrap.assert_not_called()
    self.assertGreater(self.mock_measure.call_count, 1)
    elided_with_icon = lbl._text_wrapped[0]
    self.assertTrue(elided_with_icon.endswith("..."))
    # content_width = 200 - 20 - (50 + 15) = 115 -> 11 chars * 10 = 110 <= 115
    self.assertEqual(len(elided_with_icon), 11)

    self.mock_measure.reset_mock()
    for _ in range(5):
      lbl.render(rect)
    self.mock_measure.assert_not_called()

    # Changing icon width invalidates cache
    lbl._icon = _make_icon(width=90)
    lbl.render(rect)
    self.assertGreater(self.mock_measure.call_count, 1)
    elided_wider_icon = lbl._text_wrapped[0]
    self.assertLess(len(elided_wider_icon), len(elided_with_icon))

    # Removing icon invalidates cache
    self.mock_measure.reset_mock()
    lbl._icon = None
    lbl.render(rect)
    self.assertGreater(self.mock_measure.call_count, 1)
    self.assertGreater(len(lbl._text_wrapped[0]), len(elided_with_icon))

  def test_font_fallback_switch_invalidates_cache(self):
    lbl = Label("Hello World", font_size=50)
    rect = rl.Rectangle(0, 0, 150, 100)

    lbl.render(rect)
    self.assertEqual(lbl._text_wrapped, ["Hello World"])

    self.mock_wrap.reset_mock()
    self.mock_measure.reset_mock()

    # Switch to wider fallback font (texture.id=2, 2x char width)
    self.use_fallback = True
    lbl.render(rect)
    self.assertEqual(self.mock_wrap.call_count, 1)
    self.assertEqual(lbl._text_wrapped, ["Hello", "World"])

    # Subsequent frame with same fallback font hits cache
    self.mock_wrap.reset_mock()
    self.mock_measure.reset_mock()
    lbl.render(rect)
    self.mock_wrap.assert_not_called()
    self.mock_measure.assert_not_called()

    # Switching back to primary font invalidates cache again
    self.use_fallback = False
    lbl.render(rect)
    self.assertEqual(self.mock_wrap.call_count, 1)
    self.assertEqual(lbl._text_wrapped, ["Hello World"])

  def test_alert_renderer_pattern_skips_redundant_relayout(self):
    lbl = Label("", font_size=177)
    rect = rl.Rectangle(0, 200, 1800, 600)

    lbl.set_font_size(132)
    lbl.set_text("TAKE CONTROL IMMEDIATELY")
    lbl.render(rect)
    self.assertEqual(self.mock_wrap.call_count, 1)

    self.mock_wrap.reset_mock()
    self.mock_measure.reset_mock()

    for _ in range(10):
      lbl.set_font_size(132)
      lbl.set_text("TAKE CONTROL IMMEDIATELY")
      lbl.render(rect)

    self.mock_wrap.assert_not_called()
    self.mock_measure.assert_not_called()


if __name__ == "__main__":
  unittest.main()
