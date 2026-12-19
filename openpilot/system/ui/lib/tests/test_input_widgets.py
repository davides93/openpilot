"""Unit tests for BigInputDialog, Keyboard, and InputBox input handling."""
import unittest
from unittest.mock import MagicMock, PropertyMock, patch

import raylib_nb as rl

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.selfdrive.ui.mici.widgets.dialog import BigInputDialog
from openpilot.system.ui.lib.application import MouseEvent, MousePos
from openpilot.system.ui.widgets.inputbox import CURSOR_BLINK_INTERVAL, InputBox, KEY_REPEAT_DELAY, KEY_REPEAT_INTERVAL
from openpilot.system.ui.widgets.keyboard import (
  BACKSPACE_KEY,
  CONTENT_MARGIN,
  DELETE_REPEAT_DELAY,
  DELETE_REPEAT_INTERVAL,
  Keyboard,
)
from openpilot.system.ui.widgets.nav_widget import START_DISMISSING_THRESHOLD, SWIPE_AWAY_THRESHOLD


class _FakeKeyboardModel:
  def __init__(self, text: str = ""):
    self._text = text

  def text(self) -> str:
    return self._text

  def set_text(self, text: str) -> None:
    self._text = text

  def backspace(self) -> None:
    self._text = self._text[:-1]

  def set_enabled(self, _enabled) -> None:
    pass


def _make_big_input_dialog(default_text: str = "abc", minimum_length: int = 1,
                           confirm_callback=None, text_validator=None) -> tuple[BigInputDialog, _FakeKeyboardModel]:
  fake_kb = _FakeKeyboardModel(default_text)
  with (
    patch("openpilot.selfdrive.ui.mici.widgets.dialog.gui_app") as mock_gui,
    patch("openpilot.selfdrive.ui.mici.widgets.dialog.MiciKeyboard", return_value=fake_kb),
    patch("openpilot.selfdrive.ui.mici.widgets.dialog.UnifiedLabel"),
    patch("openpilot.system.ui.widgets.nav_widget.gui_app") as mock_nav_gui,
  ):
    mock_gui.width = 536
    mock_gui.height = 240
    mock_gui.target_fps = 60
    mock_gui.texture.return_value = MagicMock(width=42, height=36)
    mock_nav_gui.width = 536
    mock_nav_gui.height = 240
    mock_nav_gui.target_fps = 60

    dialog = BigInputDialog(
      hint="password",
      default_text=default_text,
      minimum_length=minimum_length,
      confirm_callback=confirm_callback,
      text_validator=text_validator,
    )

  dialog.set_rect(rl.Rectangle(0, 0, 536, 240))
  dialog._top_left_button_rect = rl.Rectangle(0, 0, 106, 65)
  dialog._top_right_button_rect = rl.Rectangle(430, 0, 106, 65)
  dialog._enter_img_alpha = FirstOrderFilter(0, 0.05, 1 / 60)
  dialog._backspace_img_alpha = FirstOrderFilter(0, 0.05, 1 / 60)
  return dialog, fake_kb


def _mouse_event(x: float, y: float, *, pressed: bool = False, released: bool = False,
                 down: bool = False, t: float = 0.0) -> MouseEvent:
  return MouseEvent(pos=MousePos(x, y), slot=0, left_pressed=pressed, left_released=released, left_down=down, t=t)


class TestBigInputDialog(unittest.TestCase):
  def test_immediate_enter_and_backspace_during_fade_in(self):
    confirmed: list[str] = []
    dialog, fake_kb = _make_big_input_dialog(default_text="abc", confirm_callback=confirmed.append)
    # Alpha starts at 0 (well below 254 during fade-in)
    self.assertEqual(dialog._enter_img_alpha.x, 0)
    self.assertEqual(dialog._backspace_img_alpha.x, 0)

    # Press on backspace does not delete until release
    dialog._handle_mouse_press(MousePos(460, 20))
    self.assertEqual(fake_kb.text(), "abc")
    dialog._handle_mouse_release(MousePos(460, 20))
    self.assertEqual(fake_kb.text(), "ab")

    # Press on enter does not confirm until release
    with patch.object(dialog, "dismiss") as mock_dismiss:
      dialog._handle_mouse_press(MousePos(30, 20))
      mock_dismiss.assert_not_called()
      dialog._handle_mouse_release(MousePos(30, 20))
      mock_dismiss.assert_called_once()
      dismiss_cb = mock_dismiss.call_args.args[0]
      dismiss_cb()
    self.assertEqual(confirmed, ["ab"])

  def test_invalid_text_blocks_enter_and_empty_text_blocks_backspace(self):
    confirmed: list[str] = []
    dialog, fake_kb = _make_big_input_dialog(default_text="", minimum_length=3, confirm_callback=confirmed.append)

    # Empty text: backspace is a no-op
    dialog._handle_mouse_press(MousePos(460, 20))
    dialog._handle_mouse_release(MousePos(460, 20))
    self.assertEqual(fake_kb.text(), "")

    # Too short: enter is blocked even with full alpha
    fake_kb.set_text("ab")
    dialog._enter_img_alpha.x = 255
    with patch.object(dialog, "dismiss") as mock_dismiss:
      dialog._handle_mouse_press(MousePos(30, 20))
      dialog._handle_mouse_release(MousePos(30, 20))
      mock_dismiss.assert_not_called()
    self.assertEqual(confirmed, [])

  def test_release_outside_button_cancels_activation(self):
    confirmed: list[str] = []
    dialog, fake_kb = _make_big_input_dialog(default_text="abc", confirm_callback=confirmed.append)

    with patch.object(dialog, "dismiss") as mock_dismiss:
      dialog._handle_mouse_press(MousePos(30, 20))
      dialog._handle_mouse_release(MousePos(250, 20))
      mock_dismiss.assert_not_called()

    dialog._handle_mouse_press(MousePos(460, 20))
    dialog._handle_mouse_release(MousePos(250, 20))
    self.assertEqual(fake_kb.text(), "abc")

  def test_swipe_down_cancellation_does_not_activate_enter_or_backspace(self):
    confirmed: list[str] = []
    dialog, fake_kb = _make_big_input_dialog(default_text="abc", confirm_callback=confirmed.append)

    with (
      patch("openpilot.selfdrive.ui.mici.widgets.dialog.gui_app") as mock_dialog_gui,
      patch("openpilot.system.ui.widgets.nav_widget.gui_app") as mock_nav_gui,
      patch.object(dialog, "dismiss") as mock_dismiss,
    ):
      start_pos = MousePos(30, 10)
      drag_pos = MousePos(30, 10 + START_DISMISSING_THRESHOLD + 10)
      release_pos = MousePos(30, 15)  # dragged back up into Enter rect, < SWIPE_AWAY_THRESHOLD

      mock_dialog_gui.last_mouse_event = _mouse_event(drag_pos.x, drag_pos.y, down=True)
      mock_nav_gui.last_mouse_event = mock_dialog_gui.last_mouse_event

      dialog._handle_mouse_press(start_pos)
      dialog._handle_mouse_event(_mouse_event(start_pos.x, start_pos.y, pressed=True))
      dialog._handle_mouse_event(_mouse_event(drag_pos.x, drag_pos.y, down=True))
      self.assertTrue(dialog.is_dismissing)

      dialog._update_state()

      # User cancels swipe by dragging back into Enter rect and releasing
      dialog._handle_mouse_event(_mouse_event(release_pos.x, release_pos.y, released=True))
      self.assertFalse(dialog.is_dismissing)
      dialog._handle_mouse_release(release_pos)
      mock_dismiss.assert_not_called()

      # Same test for Backspace in top-right dismiss zone
      bs_start = MousePos(460, 10)
      bs_drag = MousePos(460, 10 + SWIPE_AWAY_THRESHOLD - 10)
      bs_release = MousePos(460, 15)
      mock_dialog_gui.last_mouse_event = _mouse_event(bs_drag.x, bs_drag.y, down=True)
      mock_nav_gui.last_mouse_event = mock_dialog_gui.last_mouse_event

      dialog._handle_mouse_press(bs_start)
      dialog._handle_mouse_event(_mouse_event(bs_start.x, bs_start.y, pressed=True))
      dialog._handle_mouse_event(_mouse_event(bs_drag.x, bs_drag.y, down=True))
      self.assertTrue(dialog.is_dismissing)
      dialog._update_state()
      dialog._handle_mouse_event(_mouse_event(bs_release.x, bs_release.y, released=True))
      dialog._handle_mouse_release(bs_release)
      self.assertEqual(fake_kb.text(), "abc")

  def test_backspace_hold_repeat_does_not_delete_extra_on_release(self):
    dialog, fake_kb = _make_big_input_dialog(default_text="abcd")
    bs_pos = MousePos(460, 20)

    with (
      patch("openpilot.selfdrive.ui.mici.widgets.dialog.gui_app") as mock_dialog_gui,
      patch("openpilot.system.ui.widgets.nav_widget.gui_app") as mock_nav_gui,
      patch("openpilot.selfdrive.ui.mici.widgets.dialog.rl.get_time") as mock_get_time,
    ):
      held_event = _mouse_event(bs_pos.x, bs_pos.y, down=True)
      mock_dialog_gui.last_mouse_event = held_event
      mock_dialog_gui.target_fps = 60
      mock_dialog_gui.frame = 0
      mock_nav_gui.last_mouse_event = held_event

      dialog._handle_mouse_press(bs_pos)

      # Start holding at t=1.0
      mock_get_time.return_value = 1.0
      dialog._update_state()
      self.assertEqual(fake_kb.text(), "abcd")

      # Past 0.5s delay: repeat deletes 1 char
      mock_get_time.return_value = 1.6
      mock_dialog_gui.frame = 2  # divisible by round(60 / 25) == 2
      dialog._update_state()
      self.assertEqual(fake_kb.text(), "abc")

      # Release on backspace must not delete an extra char
      dialog._handle_mouse_release(bs_pos)
      self.assertEqual(fake_kb.text(), "abc")

      # Next single tap still deletes 1 char
      dialog._handle_mouse_press(bs_pos)
      dialog._handle_mouse_release(bs_pos)
      self.assertEqual(fake_kb.text(), "ab")


class TestKeyboard(unittest.TestCase):
  def _make_keyboard(self) -> Keyboard:
    with (
      patch("openpilot.system.ui.widgets.keyboard.gui_app") as mock_gui,
      patch("openpilot.system.ui.widgets.label.gui_app") as mock_label_gui,
      patch("openpilot.system.ui.widgets.label.measure_text_cached",
            side_effect=lambda _font, text, _size: rl.Vector2(len(text) * 20, 50)),
    ):
      mock_gui.texture.return_value = MagicMock(width=80, height=80)
      mock_label_gui.font.return_value = MagicMock()
      return Keyboard()

  def test_header_reserves_cancel_button_width_and_elides(self):
    kb = self._make_keyboard()
    self.assertTrue(kb._title._elide_right)
    self.assertTrue(kb._sub_title._elide_right)

    rendered_rects: dict[str, rl.Rectangle] = {}
    orig_title_render = kb._title.render
    orig_sub_render = kb._sub_title.render

    def record_title(r):
      rendered_rects["title"] = r
      return orig_title_render(r)

    def record_sub(r):
      rendered_rects["sub_title"] = r
      return orig_sub_render(r)

    with (
      patch.object(kb._title, "render", side_effect=record_title),
      patch.object(kb._sub_title, "render", side_effect=record_sub),
      patch.object(kb._cancel_button, "render", side_effect=lambda r: rendered_rects.__setitem__("cancel", r)),
      patch.object(kb, "_render_input_area"),
      patch("openpilot.system.ui.widgets.label.measure_text_cached",
            side_effect=lambda _font, text, _size: rl.Vector2(len(text) * 20, 50)),
      patch("openpilot.system.ui.widgets.label.rl.draw_text_ex"),
      patch("openpilot.system.ui.widgets.button.Button.render"),
    ):
      kb.set_title("A" * 100, "B" * 100)
      full_rect = rl.Rectangle(0, 0, 2160, 1080)
      kb._render(full_rect)

    inner_width = full_rect.width - 2 * CONTENT_MARGIN
    expected_title_width = inner_width - 386 - 20
    self.assertEqual(rendered_rects["title"].width, expected_title_width)
    self.assertEqual(rendered_rects["sub_title"].width, expected_title_width)
    self.assertEqual(rendered_rects["cancel"].width, 386)
    self.assertLessEqual(
      rendered_rects["title"].x + rendered_rects["title"].width + 20,
      rendered_rects["cancel"].x,
    )
    self.assertTrue(kb._title._text_wrapped[0].endswith("..."))
    self.assertTrue(kb._sub_title._text_wrapped[0].endswith("..."))

  def test_backspace_hold_repeat_and_release_no_extra_delete(self):
    kb = self._make_keyboard()
    kb.set_text("abcde")
    bs_btn = kb._all_keys[BACKSPACE_KEY]

    now = [10.0]
    with (
      patch("openpilot.system.ui.widgets.keyboard.time.monotonic", side_effect=lambda: now[0]),
      patch.object(kb._title, "render"),
      patch.object(kb._sub_title, "render"),
      patch.object(kb._cancel_button, "render"),
      patch.object(kb, "_render_input_area"),
      patch("openpilot.system.ui.widgets.button.Button.render"),
      patch.object(type(bs_btn), "is_pressed", new_callable=PropertyMock) as mock_pressed,
    ):
      rect = rl.Rectangle(0, 0, 2160, 1080)

      # Single tap without repeat
      mock_pressed.return_value = False
      kb.handle_key_press(BACKSPACE_KEY)
      self.assertEqual(kb.text, "abcd")

      # Press and hold backspace
      mock_pressed.return_value = True
      kb._render(rect)
      self.assertTrue(kb._backspace_pressed)
      self.assertFalse(kb._backspace_repeated)

      # Advance past initial delay + repeat interval -> deletes 1 char via repeat
      now[0] += DELETE_REPEAT_DELAY + DELETE_REPEAT_INTERVAL + 0.01
      kb._render(rect)
      self.assertEqual(kb.text, "abc")
      self.assertTrue(kb._backspace_repeated)

      # Release fires handle_key_press(BACKSPACE_KEY) -> must NOT delete an extra char
      kb.handle_key_press(BACKSPACE_KEY)
      self.assertEqual(kb.text, "abc")
      self.assertFalse(kb._backspace_repeated)

      # Hold, repeat, then drag off without firing handle_key_press
      now[0] += DELETE_REPEAT_INTERVAL + 0.01
      kb._render(rect)
      self.assertEqual(kb.text, "ab")
      self.assertTrue(kb._backspace_repeated)

      mock_pressed.return_value = False
      kb._render(rect)
      self.assertFalse(kb._backspace_pressed)
      self.assertFalse(kb._backspace_repeated)

      # Next single tap works normally
      kb.handle_key_press(BACKSPACE_KEY)
      self.assertEqual(kb.text, "a")

      # clear() and reset() clear _backspace_repeated
      kb._backspace_repeated = True
      kb.clear()
      self.assertFalse(kb._backspace_repeated)

      kb._backspace_repeated = True
      kb.reset()
      self.assertFalse(kb._backspace_repeated)


class TestInputBox(unittest.TestCase):
  def test_monotonic_blink_at_20fps_and_cursor_reset(self):
    now = [100.0]
    with (
      patch("openpilot.system.ui.widgets.inputbox.time.monotonic", side_effect=lambda: now[0]),
      patch("openpilot.system.ui.widgets.inputbox.gui_app") as mock_gui,
      patch("openpilot.system.ui.widgets.inputbox.measure_text_cached",
            side_effect=lambda _font, text, _size: rl.Vector2(len(text) * 20, 50)),
      patch("openpilot.system.ui.widgets.inputbox.rl.draw_rectangle_rec"),
      patch("openpilot.system.ui.widgets.inputbox.rl.begin_scissor_mode"),
      patch("openpilot.system.ui.widgets.inputbox.rl.draw_text_ex"),
      patch("openpilot.system.ui.widgets.inputbox.rl.draw_line"),
      patch("openpilot.system.ui.widgets.inputbox.rl.end_scissor_mode"),
      patch("openpilot.system.ui.widgets.inputbox.rl.get_key_pressed", return_value=0),
      patch("openpilot.system.ui.widgets.inputbox.rl.get_char_pressed", return_value=0),
    ):
      mock_gui.font.return_value = MagicMock()
      box = InputBox()
      box.text = "abc"
      rect = rl.Rectangle(0, 0, 500, 100)

      self.assertFalse(box._show_cursor)
      # Simulate 20 FPS (0.05s per frame): 9 frames = 0.45s -> should not toggle yet
      for frame in range(1, 10):
        now[0] = 100.0 + frame * 0.05
        box._render(rect)
      self.assertFalse(box._show_cursor)

      # 10th frame = 0.50s -> toggles on (NOT waiting 30 frames / 1.5s)
      now[0] = 100.5
      box._render(rect)
      self.assertTrue(box._show_cursor)

      # Advance 0.40s, then move cursor -> resets blink timer and keeps cursor visible
      now[0] = 100.9
      box.set_cursor_position(1)
      self.assertTrue(box._show_cursor)
      self.assertEqual(box._last_blink_time, now[0])

      # Another 0.40s (< 0.5s since set_cursor_position) -> cursor stays visible
      now[0] = 101.3
      box._render(rect)
      self.assertTrue(box._show_cursor)

      # Reaching 0.5s after set_cursor_position -> toggles off
      now[0] = 100.9 + CURSOR_BLINK_INTERVAL + 0.01
      box._render(rect)
      self.assertFalse(box._show_cursor)

  def test_monotonic_key_repeat_at_20fps(self):
    now = [50.0]
    key_queue = [rl.KEY_BACKSPACE, 0]

    def fake_get_key():
      return key_queue.pop(0) if key_queue else 0

    with (
      patch("openpilot.system.ui.widgets.inputbox.time.monotonic", side_effect=lambda: now[0]),
      patch("openpilot.system.ui.widgets.inputbox.rl.get_key_pressed", side_effect=fake_get_key),
      patch("openpilot.system.ui.widgets.inputbox.rl.get_char_pressed", return_value=0),
      patch("openpilot.system.ui.widgets.inputbox.rl.is_key_down", return_value=True),
    ):
      box = InputBox()
      box.text = "abcdef"

      # Initial press deletes 1 char immediately
      box._handle_keyboard_input()
      self.assertEqual(box.text, "abcde")

      # Simulate 20 FPS frames up to 0.45s -> no repeat yet
      for frame in range(1, 10):
        now[0] = 50.0 + frame * 0.05
        box._handle_keyboard_input()
      self.assertEqual(box.text, "abcde")

      # At 0.50s (KEY_REPEAT_DELAY) -> repeats once
      now[0] = 50.0 + KEY_REPEAT_DELAY
      box._handle_keyboard_input()
      self.assertEqual(box.text, "abcd")

      # 0.05s later (< KEY_REPEAT_INTERVAL=0.067s) -> no repeat yet
      now[0] = 50.55
      box._handle_keyboard_input()
      self.assertEqual(box.text, "abcd")

      # Next 20 FPS frame (0.10s >= 0.067s) -> repeats again
      now[0] = 50.60
      box._handle_keyboard_input()
      self.assertEqual(box.text, "abc")
      self.assertGreaterEqual(0.10, KEY_REPEAT_INTERVAL)

  def test_drains_key_and_char_queues_in_single_frame(self):
    key_queue = [rl.KEY_LEFT, rl.KEY_LEFT, 0]
    char_queue = [ord("x"), 10, ord("y"), ord("z"), 0]

    def pop_from(q):
      return q.pop(0) if q else 0

    with (
      patch("openpilot.system.ui.widgets.inputbox.rl.get_key_pressed", side_effect=lambda: pop_from(key_queue)),
      patch("openpilot.system.ui.widgets.inputbox.rl.get_char_pressed", side_effect=lambda: pop_from(char_queue)),
      patch("openpilot.system.ui.widgets.inputbox.rl.is_key_down", return_value=False),
    ):
      box = InputBox()
      box.text = "ab"
      box._handle_keyboard_input()
      # Two KEY_LEFT moves cursor from 2 -> 0, then "xyz" (ignoring control char 10) inserts at 0
      self.assertEqual(box.text, "xyzab")
      self.assertEqual(box._cursor_position, 3)


if __name__ == "__main__":
  unittest.main()
