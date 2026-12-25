import signal
import unittest
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, PropertyMock, patch

import raylib_nb as rl

from openpilot.system.ui.lib.application import GuiApplication, MouseEvent, MousePos, gui_app
from openpilot.system.ui.widgets.button import (
  BUTTON_BACKGROUND_COLORS,
  BUTTON_PRESSED_BACKGROUND_COLORS,
  Button,
  ButtonRadio,
  ButtonStyle,
  IconButton,
)
from openpilot.system.ui.widgets.list_view import (
  BUTTON_HEIGHT,
  BUTTON_WIDTH,
  ICON_SIZE,
  ITEM_BASE_HEIGHT,
  ITEM_PADDING,
  ButtonAction,
  ListItem,
  MultipleButtonAction,
)
from openpilot.system.ui.widgets.toggle import Toggle


def _fake_measure_text(_font, text: str, font_size: float, spacing: float = 0.0) -> rl.Vector2:
  return rl.Vector2(len(text) * font_size * 0.5, float(font_size))


def _color_tuple(color: rl.Color) -> tuple[int, int, int, int]:
  return (color.r, color.g, color.b, color.a)


class _HeadlessWidgetTestCase(unittest.TestCase):
  def setUp(self):
    self._font = rl.Font()
    self._patches = [
      patch.object(gui_app, "font", return_value=self._font),
      patch.object(gui_app, "texture", side_effect=lambda _path, w, h: SimpleNamespace(width=w, height=h)),
      patch("openpilot.system.ui.widgets.list_view.measure_text_cached", side_effect=_fake_measure_text),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", side_effect=_fake_measure_text),
      patch("openpilot.system.ui.lib.wrap_text.measure_text_cached", side_effect=_fake_measure_text),
      patch("openpilot.system.ui.widgets.html_render.measure_text_cached", side_effect=_fake_measure_text),
      patch("openpilot.system.ui.widgets.list_view.rl.draw_text_ex"),
      patch("openpilot.system.ui.widgets.label.rl.draw_text_ex"),
      patch("openpilot.system.ui.widgets.list_view.rl.draw_texture_ex"),
      patch("openpilot.system.ui.widgets.list_view.rl.draw_rectangle_rounded"),
      patch("openpilot.system.ui.widgets.button.rl.draw_rectangle_rounded"),
      patch("openpilot.system.ui.widgets.button.rl.draw_rectangle_rounded_lines_ex"),
      patch("openpilot.system.ui.widgets.button.rl.draw_texture_ex"),
      patch("openpilot.system.ui.widgets.button.rl.draw_texture_v"),
    ]
    for p in self._patches:
      p.start()
      self.addCleanup(p.stop)


class TestListItemHeightAndGeometry(_HeadlessWidgetTestCase):
  def test_dynamic_description_updates_height_via_update_state(self):
    desc = ["Short note."]
    item = ListItem(title="Calibration", description=lambda: desc[0], action_item=None)
    item.set_parent_rect(rl.Rectangle(0, 0, 800, 1000))
    item._set_description_visible(True)
    initial_height = item.rect.height
    self.assertGreater(initial_height, ITEM_BASE_HEIGHT)

    desc[0] = " ".join(["Longer calibration status line."] * 12)
    item._update_state()
    expanded_height = item.rect.height
    self.assertGreater(expanded_height, initial_height)

    desc[0] = "Short."
    item._update_state()
    self.assertLess(item.rect.height, expanded_height)

  def test_set_description_and_width_change_update_height_when_visible(self):
    item = ListItem(title="Version", description="Initial", action_item=None)
    item.set_parent_rect(rl.Rectangle(0, 0, 1000, 1000))
    item._set_description_visible(True)
    short_height = item.rect.height

    item.set_description(" ".join(["Release notes entry with details."] * 15))
    long_height = item.rect.height
    self.assertGreater(long_height, short_height)

    # Narrowing parent width wraps more lines and increases height
    item.set_parent_rect(rl.Rectangle(0, 0, 500, 1000))
    self.assertGreater(item.rect.height, long_height)

  def test_set_description_does_not_expand_when_collapsed(self):
    item = ListItem(title="Version", description="Initial", action_item=None)
    item.set_parent_rect(rl.Rectangle(0, 0, 800, 1000))
    item.set_description(" ".join(["Long hidden description."] * 20))
    self.assertEqual(item.rect.height, ITEM_BASE_HEIGHT)

  def test_icon_and_long_title_with_button_action_no_overlap_and_elides(self):
    action = ButtonAction("EDIT")
    action.set_value("Very long current value text")
    item = ListItem(
      title="A very long localized settings title that would otherwise overlap the button",
      icon="speed_limit.png",
      action_item=action,
    )
    item.set_rect(rl.Rectangle(0, 0, 900, ITEM_BASE_HEIGHT))

    right_rect = item.get_right_item_rect(item.rect)
    self.assertGreaterEqual(right_rect.width, BUTTON_WIDTH)
    self.assertLessEqual(right_rect.x + right_rect.width, item.rect.x + item.rect.width)

    icon_right = item.rect.x + ITEM_PADDING + ICON_SIZE + ITEM_PADDING
    self.assertGreaterEqual(right_rect.x, icon_right)

    drawn_texts: list[tuple[str, rl.Vector2]] = []
    with patch("openpilot.system.ui.widgets.label.rl.draw_text_ex", side_effect=lambda _f, text, pos, *_a: drawn_texts.append((text, pos))):
      item._render(item.rect)

    # Title must be drawn after icon and elided to fit before right_rect
    title_calls = [(t, p) for t, p in drawn_texts if p.x == icon_right]
    self.assertEqual(len(title_calls), 1)
    title_text, title_pos = title_calls[0]
    self.assertTrue(title_text.endswith("..."))
    title_drawn_width = _fake_measure_text(self._font, title_text, 50).x
    self.assertLessEqual(title_pos.x + title_drawn_width, right_rect.x - ITEM_PADDING)

  def test_icon_and_long_title_with_multiple_button_action_not_clipped(self):
    action = MultipleButtonAction(["Aggressive", "Standard", "Relaxed"], button_width=255, selected_index=1)
    item = ListItem(
      title="A very long translated Driving Personality title that exceeds remaining space",
      icon="speed_limit.png",
      action_item=action,
    )
    item.set_rect(rl.Rectangle(0, 0, 1400, ITEM_BASE_HEIGHT))

    right_rect = item.get_right_item_rect(item.rect)
    expected_pills_width = action.get_width_hint()
    self.assertEqual(right_rect.width, expected_pills_width)
    self.assertEqual(right_rect.x + right_rect.width, item.rect.x + item.rect.width)

    icon_right = item.rect.x + ITEM_PADDING + ICON_SIZE + ITEM_PADDING
    self.assertGreater(right_rect.x, icon_right + ITEM_PADDING)

    drawn_texts: list[tuple[str, rl.Vector2]] = []
    with patch("openpilot.system.ui.widgets.label.rl.draw_text_ex", side_effect=lambda _f, text, pos, *_a: drawn_texts.append((text, pos))):
      item._render(item.rect)

    title_calls = [(t, p) for t, p in drawn_texts if p.x == icon_right]
    self.assertEqual(len(title_calls), 1)
    self.assertTrue(title_calls[0][0].endswith("..."))


class TestMultipleButtonAction(_HeadlessWidgetTestCase):
  def _make_action(self, callback=None):
    action = MultipleButtonAction(["Aggressive", "Standard", "Relaxed"], button_width=200, selected_index=1, callback=callback)
    action.set_rect(rl.Rectangle(100, 0, action.get_width_hint(), ITEM_BASE_HEIGHT))
    return action

  def _pill_center(self, action: MultipleButtonAction, idx: int) -> MousePos:
    r = action._get_pill_rect(action.rect, idx)
    return MousePos(r.x + r.width / 2, r.y + r.height / 2)

  def test_press_and_release_same_pill_selects_and_invokes_callback(self):
    callback = MagicMock()
    action = self._make_action(callback=callback)
    p0 = self._pill_center(action, 0)

    with patch.object(type(gui_app), "mouse_events", new_callable=PropertyMock,
                      return_value=[MouseEvent(pos=p0, slot=0, left_pressed=True, left_released=False, left_down=True, t=1.0)]):
      action.render()
    self.assertEqual(action._pressed_button, 0)

    with patch.object(type(gui_app), "mouse_events", new_callable=PropertyMock,
                      return_value=[MouseEvent(pos=p0, slot=0, left_pressed=False, left_released=True, left_down=False, t=1.1)]):
      action.render()
    self.assertEqual(action.selected_button, 0)
    self.assertIsNone(action._pressed_button)
    callback.assert_called_once_with(0)

  def test_drag_from_pill_0_to_pill_1_cancels_selection(self):
    callback = MagicMock()
    action = self._make_action(callback=callback)
    p0 = self._pill_center(action, 0)
    p2 = self._pill_center(action, 2)

    with patch.object(type(gui_app), "mouse_events", new_callable=PropertyMock,
                      return_value=[MouseEvent(pos=p0, slot=0, left_pressed=True, left_released=False, left_down=True, t=1.0)]):
      action.render()
    self.assertEqual(action._pressed_button, 0)

    # Dragging onto pill 2 clears the pressed highlight
    with patch.object(type(gui_app), "mouse_events", new_callable=PropertyMock,
                      return_value=[MouseEvent(pos=p2, slot=0, left_pressed=False, left_released=False, left_down=True, t=1.05)]):
      action.render()
    self.assertIsNone(action._pressed_button)

    # Releasing on pill 2 does not select pill 2 or call callback
    with patch.object(type(gui_app), "mouse_events", new_callable=PropertyMock,
                      return_value=[MouseEvent(pos=p2, slot=0, left_pressed=False, left_released=True, left_down=False, t=1.1)]):
      action.render()
    self.assertEqual(action.selected_button, 1)
    callback.assert_not_called()

  def test_direct_press_pill_0_release_pill_2_does_not_select(self):
    callback = MagicMock()
    action = self._make_action(callback=callback)
    action._handle_mouse_press(self._pill_center(action, 0))
    action._handle_mouse_release(self._pill_center(action, 2))
    self.assertEqual(action.selected_button, 1)
    self.assertIsNone(action._pressed_button)
    callback.assert_not_called()

  def test_render_does_not_poll_mouse_position_and_elides_long_labels(self):
    action = MultipleButtonAction(["SuperLongLocalizedOptionName", "Standard"], button_width=255, selected_index=1)
    action.set_rect(rl.Rectangle(0, 0, action.get_width_hint(), ITEM_BASE_HEIGHT))
    p0 = self._pill_center(action, 0)

    with patch.object(type(gui_app), "mouse_events", new_callable=PropertyMock,
                      return_value=[MouseEvent(pos=p0, slot=0, left_pressed=True, left_released=False, left_down=True, t=1.0)]):
      action.render()

    drawn_colors: list[tuple[int, int, int, int]] = []
    drawn_texts: list[str] = []
    with (
      patch("openpilot.system.ui.widgets.list_view.rl.get_mouse_position", side_effect=AssertionError("must not poll mouse position")),
      patch("openpilot.system.ui.widgets.list_view.rl.draw_rectangle_rounded", side_effect=lambda _r, _rnd, _seg, c: drawn_colors.append(_color_tuple(c))),
      patch("openpilot.system.ui.widgets.label.rl.draw_text_ex", side_effect=lambda _f, text, *_a: drawn_texts.append(text)),
      patch.object(type(gui_app), "mouse_events", new_callable=PropertyMock, return_value=[]),
    ):
      action.render()

    self.assertEqual(drawn_colors[0], _color_tuple(BUTTON_PRESSED_BACKGROUND_COLORS[ButtonStyle.PILL]))
    self.assertEqual(drawn_colors[1], (51, 171, 76, 255))
    self.assertTrue(drawn_texts[0].endswith("..."))
    self.assertEqual(drawn_texts[1], "Standard")


class TestButtonStates(_HeadlessWidgetTestCase):
  def test_list_action_pressed_color_is_opaque(self):
    self.assertEqual(BUTTON_PRESSED_BACKGROUND_COLORS[ButtonStyle.LIST_ACTION].a, 255)

  def test_transparent_white_border_uses_background_color(self):
    btn = Button("Test", button_style=ButtonStyle.TRANSPARENT_WHITE_BORDER)
    btn.set_rect(rl.Rectangle(0, 0, 200, BUTTON_HEIGHT))
    custom_bg = rl.Color(12, 34, 56, 200)
    btn._background_color = custom_bg

    with (
      patch("openpilot.system.ui.widgets.button.rl.draw_rectangle_rounded") as draw_rect,
      patch("openpilot.system.ui.widgets.button.rl.draw_rectangle_rounded_lines_ex") as draw_border,
    ):
      btn._render(btn.rect)

    draw_rect.assert_called_once()
    self.assertEqual(_color_tuple(draw_rect.call_args.args[3]), _color_tuple(custom_bg))
    draw_border.assert_called_once()

  def test_button_radio_pressed_disabled_and_selected_states(self):
    icon = SimpleNamespace(width=50, height=50)
    radio = ButtonRadio("openpilot", icon)
    radio.set_rect(rl.Rectangle(0, 0, 400, 120))

    # Unselected resting
    radio._update_state()
    unselected_rest = _color_tuple(radio._background_color)
    self.assertEqual(unselected_rest, _color_tuple(BUTTON_BACKGROUND_COLORS[ButtonStyle.NORMAL]))

    # Unselected pressed
    with patch.object(ButtonRadio, "is_pressed", new=property(lambda _self: True)):
      radio._update_state()
    unselected_pressed = _color_tuple(radio._background_color)
    self.assertEqual(unselected_pressed, _color_tuple(BUTTON_PRESSED_BACKGROUND_COLORS[ButtonStyle.NORMAL]))
    self.assertNotEqual(unselected_pressed, unselected_rest)

    # Unselected disabled
    radio.set_enabled(False)
    radio._update_state()
    unselected_disabled = _color_tuple(radio._background_color)
    self.assertNotEqual(unselected_disabled, unselected_rest)
    self.assertEqual(radio._label._text_color.a, 51)

    # Selected disabled stays distinct from unselected disabled
    radio.selected = True
    radio._update_state()
    selected_disabled = _color_tuple(radio._background_color)
    self.assertNotEqual(selected_disabled, unselected_disabled)
    self.assertEqual(radio._label._text_color.a, 51)

    # Selected enabled resting vs pressed
    radio.set_enabled(True)
    radio._update_state()
    selected_rest = _color_tuple(radio._background_color)
    self.assertEqual(selected_rest, _color_tuple(BUTTON_BACKGROUND_COLORS[ButtonStyle.PRIMARY]))
    self.assertNotEqual(selected_rest, selected_disabled)

    with patch.object(ButtonRadio, "is_pressed", new=property(lambda _self: True)):
      radio._update_state()
    selected_pressed = _color_tuple(radio._background_color)
    self.assertEqual(selected_pressed, _color_tuple(BUTTON_PRESSED_BACKGROUND_COLORS[ButtonStyle.PRIMARY]))
    self.assertNotEqual(selected_pressed, selected_rest)

  def test_icon_button_applies_opacity_in_resting_pressed_and_disabled_states(self):
    texture = cast(Any, SimpleNamespace(width=40, height=40))
    btn = IconButton(texture)
    btn.set_opacity(0.5)

    # Resting enabled
    with patch("openpilot.system.ui.widgets.button.rl.draw_texture_ex") as draw_tex:
      btn._render(btn.rect)
    resting_color = draw_tex.call_args.args[4]
    self.assertEqual(_color_tuple(resting_color), (255, 255, 255, int(255 * 0.5)))

    # Pressed enabled
    with (
      patch.object(IconButton, "is_pressed", new=property(lambda _self: True)),
      patch("openpilot.system.ui.widgets.button.rl.draw_texture_ex") as draw_tex,
    ):
      btn._render(btn.rect)
    pressed_color = draw_tex.call_args.args[4]
    self.assertEqual(_color_tuple(pressed_color), (180, 180, 180, int(150 * 0.5)))

    # Disabled
    btn.set_enabled(False)
    with patch("openpilot.system.ui.widgets.button.rl.draw_texture_ex") as draw_tex:
      btn._render(btn.rect)
    disabled_color = draw_tex.call_args.args[4]
    self.assertEqual(_color_tuple(disabled_color), (255, 255, 255, int(255 * 0.9 * 0.35 * 0.5)))


class TestToggleSnap(_HeadlessWidgetTestCase):
  def test_toggle_snaps_to_exact_endpoints(self):
    toggle = Toggle(initial_state=False)
    toggle.set_state(True)

    # Step with a frame time that lands within 0.01 of 1.0 (e.g. 0.992)
    with patch("openpilot.system.ui.widgets.toggle.rl.get_frame_time", return_value=0.124):
      toggle.update()
    self.assertEqual(toggle._progress, 1.0)

    # Also test snapping when starting within 0.01 of target
    toggle._progress = 0.005
    toggle.set_state(False)
    with patch("openpilot.system.ui.widgets.toggle.rl.get_frame_time", return_value=0.016):
      toggle.update()
    self.assertEqual(toggle._progress, 0.0)


class TestGuiApplicationSignalCleanup(unittest.TestCase):
  def test_close_restores_signal_handlers(self):
    prev_sigint = signal.getsignal(signal.SIGINT)
    prev_sigterm = signal.getsignal(signal.SIGTERM)
    try:
      with (
        patch.object(GuiApplication, "_set_log_callback"),
        patch.object(GuiApplication, "_load_fonts"),
        patch("openpilot.system.ui.lib.application.rl.init_window"),
        patch("openpilot.system.ui.lib.application.rl.set_trace_log_level"),
        patch("openpilot.system.ui.lib.application.rl.set_target_fps"),
        patch("openpilot.system.ui.lib.application.rl.is_window_ready", return_value=True),
        patch("openpilot.system.ui.lib.application.rl.close_window"),
      ):
        app = GuiApplication(width=536, height=240)
        with patch.object(app._mouse, "start"), patch.object(app._mouse, "stop"):
          app.init_window("test-signal-cleanup")
          self.assertIs(signal.getsignal(signal.SIGINT), app._close_signal_handler)
          self.assertIs(signal.getsignal(signal.SIGTERM), app._close_signal_handler)

          app.close()
          self.assertEqual(signal.getsignal(signal.SIGINT), prev_sigint)
          self.assertEqual(signal.getsignal(signal.SIGTERM), prev_sigterm)

          # Also restores handlers if window was never ready when close() is called
          app.init_window("test-signal-cleanup-not-ready")
          self.assertIs(signal.getsignal(signal.SIGTERM), app._close_signal_handler)
          with patch("openpilot.system.ui.lib.application.rl.is_window_ready", return_value=False):
            app.close()
          self.assertEqual(signal.getsignal(signal.SIGINT), prev_sigint)
          self.assertEqual(signal.getsignal(signal.SIGTERM), prev_sigterm)
    finally:
      signal.signal(signal.SIGINT, prev_sigint)
      signal.signal(signal.SIGTERM, prev_sigterm)
