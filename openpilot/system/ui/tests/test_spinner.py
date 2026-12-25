import json
import math
import os
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.system.ui import spinner as spinner_mod
from openpilot.system.ui import text as text_mod
from openpilot.system.ui.spinner import Spinner, compute_spinner_layout


SERIAL_IMEI_TEXT = "registering device - serial: 1234567890abcdef, IMEI: 123456789012345"


def _load_spinner_config(big_ui: bool) -> dict[str, float | int]:
  env = os.environ.copy()
  env["BIG"] = "1" if big_ui else "0"
  env["RAYLIB_BACKEND"] = "headless"
  code = "\n".join([
    "import json",
    "from unittest.mock import patch",
    "from openpilot.system.ui.lib import application as app_mod",
    "with patch.object(app_mod.HARDWARE, 'get_device_type', return_value='tici' if app_mod.BIG_UI else 'mici'):",
    "  from openpilot.system.ui import spinner as sp",
    "  print('SPINNER_CONFIG:' + json.dumps({",
    "    'big_ui': app_mod.gui_app.big_ui(),",
    "    'width': app_mod.gui_app._default_width(),",
    "    'height': app_mod.gui_app._default_height(),",
    "    'font_scale': app_mod.FONT_SCALE,",
    "    'progress_bar_width': sp.PROGRESS_BAR_WIDTH,",
    "    'progress_bar_height': sp.PROGRESS_BAR_HEIGHT,",
    "    'texture_size': sp.TEXTURE_SIZE,",
    "    'min_texture_size': sp.MIN_TEXTURE_SIZE,",
    "    'wrapped_spacing': sp.WRAPPED_SPACING,",
    "    'centered_spacing': sp.CENTERED_SPACING,",
    "    'margin_h': sp.MARGIN_H,",
    "    'margin_v': sp.MARGIN_V,",
    "    'font_size': sp.FONT_SIZE,",
    "    'line_height': sp.LINE_HEIGHT,",
    "  }))",
  ])
  result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
  for line in result.stdout.splitlines():
    if line.startswith("SPINNER_CONFIG:"):
      return json.loads(line.removeprefix("SPINNER_CONFIG:"))
  raise AssertionError(f"Missing SPINNER_CONFIG in output: {result.stdout!r}")


def _wrap_with_scaled_measure(text: str, font_size: int, max_width: float, font_scale: float) -> list[str]:
  # Approximate Inter glyph advance width at font_size * font_scale (~0.55 em)
  # so wrapping tests stay deterministic even when LFS font binaries are absent.
  def fake_measure(_font, s: str, size: int, spacing: float = 0) -> rl.Vector2:
    scaled = size * font_scale
    return rl.Vector2(len(s) * scaled * 0.55, scaled)

  with patch.object(text_mod, "measure_text_cached", side_effect=fake_measure):
    return text_mod.wrap_text(text, font_size, max_width, font=MagicMock())


class TestSpinnerGeometry(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.configs = {
      "mici": _load_spinner_config(big_ui=False),
      "tici": _load_spinner_config(big_ui=True),
    }

  def test_typography_scales_without_line_overlap(self):
    mici = self.configs["mici"]
    tici = self.configs["tici"]

    self.assertEqual((mici["width"], mici["height"]), (536, 240))
    self.assertEqual((tici["width"], tici["height"]), (2160, 1080))

    self.assertEqual(mici["margin_h"], 40)
    self.assertEqual(mici["font_size"], 28)
    self.assertEqual(mici["line_height"], 38)

    self.assertEqual(tici["margin_h"], 100)
    self.assertEqual(tici["font_size"], 96)
    self.assertEqual(tici["line_height"], 128)

    for name, cfg in self.configs.items():
      with self.subTest(device=name):
        rendered_glyph_height = cfg["font_size"] * cfg["font_scale"]
        self.assertGreaterEqual(cfg["line_height"], rendered_glyph_height)
        self.assertGreaterEqual(cfg["line_height"], math.ceil(rendered_glyph_height))

  def test_progress_bar_preserves_centered_geometry(self):
    for name, cfg in self.configs.items():
      with self.subTest(device=name):
        rect = rl.Rectangle(0, 0, cfg["width"], cfg["height"])
        layout = compute_spinner_layout(
          rect,
          num_lines=0,
          texture_size=cfg["texture_size"],
          min_texture_size=cfg["min_texture_size"],
          wrapped_spacing=cfg["wrapped_spacing"],
          centered_spacing=cfg["centered_spacing"],
          line_height=cfg["line_height"],
          margin_v=cfg["margin_v"],
        )
        self.assertEqual(layout.icon_size, cfg["texture_size"])
        self.assertEqual(layout.center_y, rect.height / 2.0)
        self.assertEqual(layout.content_y, rect.height / 2.0 + cfg["texture_size"] / 2.0 + cfg["centered_spacing"])
        spinner_top = layout.center_y - layout.icon_size / 2.0
        bar_bottom = layout.content_y + cfg["progress_bar_height"]
        self.assertGreaterEqual(spinner_top, 0.0)
        self.assertLessEqual(bar_bottom, rect.height)

  def test_wrapped_text_layouts_stay_in_bounds(self):
    samples = {
      "1_line": "registering device",
      "2_line": "registering device\nplease wait",
      "serial_imei": SERIAL_IMEI_TEXT,
    }
    for name, cfg in self.configs.items():
      rect = rl.Rectangle(0, 0, cfg["width"], cfg["height"])
      max_width = cfg["width"] - cfg["margin_h"]
      for label, sample_text in samples.items():
        with self.subTest(device=name, case=label):
          lines = _wrap_with_scaled_measure(sample_text, int(cfg["font_size"]), max_width, float(cfg["font_scale"]))
          self.assertGreaterEqual(len(lines), 1)
          if label == "1_line":
            self.assertEqual(len(lines), 1)
          elif label == "2_line":
            self.assertEqual(len(lines), 2)

          layout = compute_spinner_layout(
            rect,
            num_lines=len(lines),
            texture_size=cfg["texture_size"],
            min_texture_size=cfg["min_texture_size"],
            wrapped_spacing=cfg["wrapped_spacing"],
            centered_spacing=cfg["centered_spacing"],
            line_height=cfg["line_height"],
            margin_v=cfg["margin_v"],
          )
          spinner_top = layout.center_y - layout.icon_size / 2.0
          text_bottom = layout.content_y + len(lines) * cfg["line_height"]

          self.assertGreaterEqual(layout.icon_size, cfg["min_texture_size"])
          self.assertLessEqual(layout.icon_size, cfg["texture_size"])
          self.assertGreaterEqual(spinner_top, 0.0)
          self.assertLessEqual(text_bottom, rect.height)

  def test_long_unbroken_token_respects_min_icon_and_top_clamp(self):
    unbroken = "serial_" + "A" * 180
    for name, cfg in self.configs.items():
      with self.subTest(device=name):
        rect = rl.Rectangle(0, 0, cfg["width"], cfg["height"])
        max_width = cfg["width"] - cfg["margin_h"]
        lines = _wrap_with_scaled_measure(unbroken, int(cfg["font_size"]), max_width, float(cfg["font_scale"]))
        self.assertGreater(len(lines), 4)

        layout = compute_spinner_layout(
          rect,
          num_lines=len(lines),
          texture_size=cfg["texture_size"],
          min_texture_size=cfg["min_texture_size"],
          wrapped_spacing=cfg["wrapped_spacing"],
          centered_spacing=cfg["centered_spacing"],
          line_height=cfg["line_height"],
          margin_v=cfg["margin_v"],
        )
        spinner_top = layout.center_y - layout.icon_size / 2.0
        self.assertEqual(layout.icon_size, cfg["min_texture_size"])
        self.assertGreaterEqual(spinner_top, 0.0)


class TestSpinnerRender(unittest.TestCase):
  def _make_spinner(self) -> Spinner:
    with patch.object(spinner_mod.gui_app, "texture", side_effect=[MagicMock(name="comma"), MagicMock(name="spinner")]):
      return Spinner()

  def test_render_draws_both_textures_with_draw_texture_pro(self):
    sp = self._make_spinner()
    sp._wrapped_lines = ["line 1", "line 2", "line 3"]
    rect = rl.Rectangle(0, 0, 536, 240)
    expected = compute_spinner_layout(rect, len(sp._wrapped_lines))

    with (
      patch.object(spinner_mod.rl, "get_frame_time", return_value=0.016),
      patch.object(spinner_mod.rl, "draw_texture_pro") as mock_draw_pro,
      patch.object(spinner_mod.rl, "draw_texture_v") as mock_draw_v,
      patch.object(spinner_mod.rl, "draw_text_ex") as mock_draw_text,
      patch.object(spinner_mod.gui_app, "font", return_value=MagicMock()),
      patch.object(spinner_mod, "measure_text_cached", return_value=rl.Vector2(100.0, float(spinner_mod.FONT_SIZE))),
    ):
      sp._render(rect)

    mock_draw_v.assert_not_called()
    self.assertEqual(mock_draw_pro.call_count, 2)
    for call in mock_draw_pro.call_args_list:
      _, src_rect, dest_rect, origin, _, _ = call.args
      self.assertEqual((src_rect.width, src_rect.height), (spinner_mod.TEXTURE_SIZE, spinner_mod.TEXTURE_SIZE))
      self.assertEqual((dest_rect.width, dest_rect.height), (expected.icon_size, expected.icon_size))
      self.assertEqual((origin.x, origin.y), (expected.icon_size / 2.0, expected.icon_size / 2.0))
      self.assertEqual(dest_rect.y, expected.center_y)
    self.assertEqual(mock_draw_text.call_count, 3)

  def test_empty_string_centers_spinner_without_text_or_progress(self):
    sp = self._make_spinner()
    with patch.object(spinner_mod, "wrap_text", return_value=[]):
      sp.set_text("")

    self.assertIsNone(sp._progress)
    self.assertEqual(sp._wrapped_lines, [])

    rect = rl.Rectangle(0, 0, 536, 240)
    with (
      patch.object(spinner_mod.rl, "get_frame_time", return_value=0.016),
      patch.object(spinner_mod.rl, "draw_texture_pro") as mock_draw_pro,
      patch.object(spinner_mod.rl, "draw_rectangle_rounded") as mock_draw_rect,
      patch.object(spinner_mod.rl, "draw_text_ex") as mock_draw_text,
    ):
      sp._render(rect)

    self.assertEqual(mock_draw_pro.call_count, 2)
    mock_draw_rect.assert_not_called()
    mock_draw_text.assert_not_called()

  def test_numeric_progress_mode_draws_progress_bar(self):
    sp = self._make_spinner()
    sp.set_text("42")
    self.assertEqual(sp._progress, 42)
    self.assertEqual(sp._wrapped_lines, [])

    rect = rl.Rectangle(0, 0, 536, 240)
    with (
      patch.object(spinner_mod.rl, "get_frame_time", return_value=0.016),
      patch.object(spinner_mod.rl, "draw_texture_pro") as mock_draw_pro,
      patch.object(spinner_mod.rl, "draw_rectangle_rounded") as mock_draw_rect,
      patch.object(spinner_mod.rl, "draw_text_ex") as mock_draw_text,
    ):
      sp._render(rect)

    self.assertEqual(mock_draw_pro.call_count, 2)
    self.assertEqual(mock_draw_rect.call_count, 2)
    mock_draw_text.assert_not_called()


if __name__ == "__main__":
  unittest.main()
