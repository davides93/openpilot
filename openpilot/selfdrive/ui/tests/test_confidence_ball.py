import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import raylib_nb as rl

from openpilot.selfdrive.ui.mici.onroad import confidence_ball
from openpilot.selfdrive.ui.mici.onroad.confidence_ball import (
  ConfidenceBall,
  SHADOW_OFFSET,
  _disc_cache,
  _shadow_texture,
  draw_circle_gradient,
)
from openpilot.selfdrive.ui.ui_state import UIStatus


def _make_fake_texture(image: rl.Image) -> MagicMock:
  tex = MagicMock(spec=rl.Texture)
  tex.id = 1
  tex.width = image.width
  tex.height = image.height
  return tex


class TestConfidenceBall(unittest.TestCase):
  def setUp(self):
    _shadow_texture.cache_clear()
    _disc_cache.cache_clear()

  def tearDown(self):
    _shadow_texture.cache_clear()
    _disc_cache.cache_clear()

  def test_steady_state_blits_two_cached_textures_without_reupload(self):
    top = rl.Color(0, 255, 204, 255)
    bottom = rl.Color(0, 255, 38, 255)

    with (
      patch.object(confidence_ball.gui_app, "_scale", 1.0),
      patch("openpilot.system.ui.lib.polygon.draw_polygon") as mock_draw_polygon,
      patch.object(confidence_ball.rl, "load_texture_from_image", side_effect=_make_fake_texture) as mock_load,
      patch.object(confidence_ball.rl, "update_texture") as mock_update,
      patch.object(confidence_ball.rl, "set_texture_filter"),
      patch.object(confidence_ball.rl, "set_texture_wrap"),
      patch.object(confidence_ball.rl, "draw_texture_ex") as mock_draw,
    ):
      # First frame allocates shadow + disc textures and uploads both once
      draw_circle_gradient(100.0, 80.0, 16, top, bottom, 1.0)
      self.assertEqual(mock_load.call_count, 2)
      self.assertEqual(mock_update.call_count, 2)
      self.assertEqual(mock_draw.call_count, 2)
      mock_draw_polygon.assert_not_called()

      # Subsequent steady-state frames with changing position and alpha reuse cached textures with zero uploads
      mock_draw.reset_mock()
      for i in range(5):
        draw_circle_gradient(100.0 + i * 3.5, 80.0 + i * 2.25, 16, top, bottom, 1.0 - i * 0.1)

      self.assertEqual(mock_load.call_count, 2)
      self.assertEqual(mock_update.call_count, 2)
      self.assertEqual(mock_draw.call_count, 10)
      mock_draw_polygon.assert_not_called()

      # Verify shadow offset and tint alpha on last frame (i = 4, alpha = 0.6)
      shadow_call, disc_call = mock_draw.call_args_list[-2], mock_draw.call_args_list[-1]
      shadow_tex, shadow_pos, _, _, shadow_tint = shadow_call.args
      disc_tex, disc_pos, _, _, disc_tint = disc_call.args
      expected_x = 100.0 + 4 * 3.5
      expected_y = 80.0 + 4 * 2.25
      self.assertAlmostEqual(shadow_pos.x, expected_x - shadow_tex.width / 2)
      self.assertAlmostEqual(shadow_pos.y, expected_y + SHADOW_OFFSET - shadow_tex.height / 2)
      self.assertAlmostEqual(disc_pos.x, expected_x - disc_tex.width / 2)
      self.assertAlmostEqual(disc_pos.y, expected_y - disc_tex.height / 2)
      self.assertEqual(shadow_tint.a, round(255 * 0.6))
      self.assertEqual(disc_tint.a, round(255 * 0.6))

  def test_color_transitions_update_disc_texture_in_place(self):
    c1 = (rl.Color(0, 255, 204, 255), rl.Color(0, 255, 38, 255))
    c2 = (rl.Color(255, 200, 0, 255), rl.Color(255, 115, 0, 255))
    c3 = (rl.Color(255, 0, 21, 255), rl.Color(255, 0, 89, 255))

    with (
      patch.object(confidence_ball.gui_app, "_scale", 1.0),
      patch.object(confidence_ball.rl, "load_texture_from_image", side_effect=_make_fake_texture) as mock_load,
      patch.object(confidence_ball.rl, "update_texture") as mock_update,
      patch.object(confidence_ball.rl, "set_texture_filter"),
      patch.object(confidence_ball.rl, "set_texture_wrap"),
      patch.object(confidence_ball.rl, "draw_texture_ex"),
    ):
      draw_circle_gradient(100.0, 80.0, 16, *c1, 1.0)
      disc_cache = _disc_cache(16, 1.0)
      disc_tex = disc_cache.texture
      buf_id = id(disc_cache.rgba)
      self.assertEqual(mock_load.call_count, 2)
      self.assertEqual(mock_update.call_count, 2)

      # Distinct color transitions update the same texture and RGBA buffer in place
      draw_circle_gradient(100.0, 80.0, 16, *c2, 1.0)
      self.assertEqual(mock_load.call_count, 2)
      self.assertEqual(mock_update.call_count, 3)
      self.assertIs(mock_update.call_args.args[0], disc_tex)
      self.assertEqual(id(disc_cache.rgba), buf_id)

      # Repeating same color does not upload
      draw_circle_gradient(105.0, 82.0, 16, *c2, 0.75)
      self.assertEqual(mock_update.call_count, 3)

      # Next color transition updates in place again
      draw_circle_gradient(105.0, 82.0, 16, *c3, 1.0)
      self.assertEqual(mock_load.call_count, 2)
      self.assertEqual(mock_update.call_count, 4)
      self.assertIs(mock_update.call_args.args[0], disc_tex)

  def test_edge_cases_non_positive_radius_or_alpha_return_early(self):
    top = rl.Color(0, 255, 204, 255)
    bottom = rl.Color(0, 255, 38, 255)

    with (
      patch.object(confidence_ball.rl, "load_texture_from_image", side_effect=_make_fake_texture) as mock_load,
      patch.object(confidence_ball.rl, "update_texture") as mock_update,
      patch.object(confidence_ball.rl, "draw_texture_ex") as mock_draw,
    ):
      draw_circle_gradient(100.0, 80.0, 0, top, bottom, 1.0)
      draw_circle_gradient(100.0, 80.0, -5, top, bottom, 1.0)
      draw_circle_gradient(100.0, 80.0, 16, top, bottom, 0.0)
      draw_circle_gradient(100.0, 80.0, 16, top, bottom, -0.5)
      draw_circle_gradient(100.0, 80.0, 16, top, bottom, 1e-4)

      mock_load.assert_not_called()
      mock_update.assert_not_called()
      mock_draw.assert_not_called()

  def test_scale_keyed_cache_preserves_logical_size_and_full_physical_upload(self):
    top = rl.Color(0, 255, 204, 255)
    bottom = rl.Color(0, 255, 38, 255)
    upload_dims: list[tuple[int, int, tuple[int, ...]]] = []

    def _record_update(tex: rl.Texture, data: np.ndarray) -> None:
      upload_dims.append((tex.width, tex.height, data.shape))

    with (
      patch.object(confidence_ball.gui_app, "_scale", 2.0),
      patch.object(confidence_ball.rl, "load_texture_from_image", side_effect=_make_fake_texture) as mock_load,
      patch.object(confidence_ball.rl, "update_texture", side_effect=_record_update),
      patch.object(confidence_ball.rl, "set_texture_filter"),
      patch.object(confidence_ball.rl, "set_texture_wrap"),
      patch.object(confidence_ball.rl, "draw_texture_ex"),
    ):
      draw_circle_gradient(100.0, 80.0, 16, top, bottom, 1.0)
      shadow = _shadow_texture(16, 2.0)
      disc = _disc_cache(16, 2.0)

      # Logical dimensions match unscaled size while physical uploads use scaled pixel dimensions
      self.assertEqual(shadow.width, 48)
      self.assertEqual(shadow.height, 48)
      self.assertEqual(disc.texture.width, 34)
      self.assertEqual(disc.texture.height, 34)
      self.assertEqual(upload_dims[0], (96, 96, (96, 96, 4)))
      self.assertEqual(upload_dims[1], (68, 68, (68, 68, 4)))

      # Updating disc color restores physical dimensions during upload and logical dimensions after
      draw_circle_gradient(100.0, 80.0, 16, rl.Color(255, 200, 0, 255), rl.Color(255, 115, 0, 255), 1.0)
      self.assertEqual(upload_dims[2], (68, 68, (68, 68, 4)))
      self.assertEqual(disc.texture.width, 34)
      self.assertEqual(disc.texture.height, 34)
      self.assertEqual(mock_load.call_count, 2)

  def test_confidence_ball_render_integration(self):
    model_v2 = SimpleNamespace(meta=SimpleNamespace(disengagePredictions=SimpleNamespace(brakeDisengageProbs=[0.0], steerOverrideProbs=[0.0])))
    fake_sm = MagicMock()
    fake_sm.frame = 0
    fake_sm.__getitem__.return_value = model_v2
    with (
      patch.object(confidence_ball.gui_app, "_scale", 1.0),
      patch.object(confidence_ball.ui_state, "sm", fake_sm),
      patch.object(confidence_ball.ui_state, "status", UIStatus.ENGAGED),
      patch.object(confidence_ball.rl, "load_texture_from_image", side_effect=_make_fake_texture) as mock_load,
      patch.object(confidence_ball.rl, "update_texture") as mock_update,
      patch.object(confidence_ball.rl, "set_texture_filter"),
      patch.object(confidence_ball.rl, "set_texture_wrap"),
      patch.object(confidence_ball.rl, "draw_texture_ex") as mock_draw,
      patch.object(confidence_ball.rl, "get_time", return_value=10.0),
    ):
      ball = ConfidenceBall()
      ball._confidence_filter.x = 0.8
      rect = rl.Rectangle(0, 0, 464, 240)

      for frame in range(1, 5):
        fake_sm.frame = frame
        ball.render(rect)

      # Steady-state engaged renders 2 texture blits per frame with only initial uploads
      self.assertEqual(mock_load.call_count, 2)
      self.assertEqual(mock_update.call_count, 2)
      self.assertEqual(mock_draw.call_count, 8)

      # Hidden ball skips rendering once faded below threshold
      ball.set_hidden(True)
      ball._alpha_filter.x = 0.0
      mock_draw.reset_mock()
      fake_sm.frame = 5
      ball.render(rect)
      mock_draw.assert_not_called()

  def test_texture_pixel_contents_match_shadow_and_vertical_gradient(self):
    top = rl.Color(0, 255, 204, 255)
    bottom = rl.Color(0, 255, 38, 255)
    uploaded: list[np.ndarray] = []

    with (
      patch.object(confidence_ball.gui_app, "_scale", 1.0),
      patch.object(confidence_ball.rl, "load_texture_from_image", side_effect=_make_fake_texture),
      patch.object(confidence_ball.rl, "update_texture", side_effect=lambda _tex, data: uploaded.append(data.copy())),
      patch.object(confidence_ball.rl, "set_texture_filter"),
      patch.object(confidence_ball.rl, "set_texture_wrap"),
      patch.object(confidence_ball.rl, "draw_texture_ex"),
    ):
      draw_circle_gradient(100.0, 80.0, 16, top, bottom, 1.0)

    shadow_rgba, disc_rgba = uploaded
    # Shadow is black with ~75% opacity at center and 0 at corners
    self.assertTrue(np.all(shadow_rgba[..., :3] == 0))
    self.assertEqual(shadow_rgba[0, 0, 3], 0)
    center = shadow_rgba.shape[0] // 2
    self.assertAlmostEqual(shadow_rgba[center, center, 3] / 255.0, 0.75, delta=0.02)

    # Disc has top color near top edge, bottom color near bottom edge, and 0 alpha outside radius
    dc = disc_rgba.shape[0] // 2
    self.assertEqual(disc_rgba[0, 0, 3], 0)
    self.assertEqual(disc_rgba[dc, dc, 3], 255)
    self.assertGreater(int(disc_rgba[2, dc, 2]), int(disc_rgba[-3, dc, 2]))
    self.assertAlmostEqual(int(disc_rgba[2, dc, 2]), top.b, delta=8)
    self.assertAlmostEqual(int(disc_rgba[-3, dc, 2]), bottom.b, delta=8)


if __name__ == "__main__":
  unittest.main()
