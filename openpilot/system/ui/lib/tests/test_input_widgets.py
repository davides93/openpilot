"""Unit tests for BigInputDialog, Keyboard, and InputBox input handling."""
import unittest
from unittest.mock import MagicMock, PropertyMock, patch

import raylib_nb as rl

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.selfdrive.ui.mici.layouts.settings.network.wifi_ui import WifiUIMici
from openpilot.selfdrive.ui.mici.widgets.dialog import BigInputDialog, PADDING
from openpilot.system.ui.lib.application import MouseEvent, MousePos
from openpilot.system.ui.widgets.inputbox import (
  CURSOR_BLINK_INTERVAL,
  InputBox,
  KEY_REPEAT_DELAY,
  KEY_REPEAT_INTERVAL,
  PASSWORD_MASK_CHAR,
  PASSWORD_MASK_DELAY,
)
from openpilot.system.ui.widgets.keyboard import (
  BACKSPACE_KEY,
  CONTENT_MARGIN,
  DELETE_REPEAT_DELAY,
  DELETE_REPEAT_INTERVAL,
  Keyboard,
)
from openpilot.system.ui.widgets.mici_keyboard import MiciKeyboard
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

  def get_candidate_character(self) -> str:
    return ""

  def get_keyboard_height(self) -> int:
    return 170

  def render(self, _rect=None) -> None:
    pass


def _make_big_input_dialog(default_text: str = "abc", minimum_length: int = 1,
                           confirm_callback=None, text_validator=None,
                           max_length: int | None = None) -> tuple[BigInputDialog, _FakeKeyboardModel]:
  fake_kb = _FakeKeyboardModel(default_text)
  with (
    patch("openpilot.selfdrive.ui.mici.widgets.dialog.gui_app") as mock_gui,
    patch("openpilot.selfdrive.ui.mici.widgets.dialog.MiciKeyboard", return_value=fake_kb),
    patch("openpilot.selfdrive.ui.mici.widgets.dialog.UnifiedLabel") as mock_label_cls,
    patch("openpilot.system.ui.widgets.nav_widget.gui_app") as mock_nav_gui,
  ):
    mock_gui.width = 536
    mock_gui.height = 240
    mock_gui.target_fps = 60
    mock_gui.texture.side_effect = lambda path, w, h: MagicMock(width=w, height=h, path=path)
    mock_nav_gui.width = 536
    mock_nav_gui.height = 240
    mock_nav_gui.target_fps = 60
    mock_label_cls.return_value.text = "password"

    dialog = BigInputDialog(
      hint="password",
      default_text=default_text,
      minimum_length=minimum_length,
      confirm_callback=confirm_callback,
      text_validator=text_validator,
      max_length=max_length,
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

  def test_render_shifts_elements_cleanly_at_nonzero_rect_x(self):
    def render_at(x_offset: float, text: str):
      dialog, _ = _make_big_input_dialog(default_text=text, minimum_length=8, max_length=63)
      dialog.set_rect(rl.Rectangle(x_offset, 0, 536, 240))
      dialog._backspace_img_alpha.x = 255
      dialog._enter_img_alpha.x = 255

      scissor_calls: list[tuple[int, int, int, int]] = []
      texture_calls: list[tuple[object, float, float]] = []
      hint_rects: list[rl.Rectangle] = []

      with (
        patch.object(dialog._hint_label, "render", side_effect=hint_rects.append),
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.gui_app") as mock_gui,
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.measure_text_cached",
              side_effect=lambda _font, s, _size: rl.Vector2(len(s) * 15, 32)),
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.rl.begin_scissor_mode",
              side_effect=lambda x, y, w, h: scissor_calls.append((x, y, w, h))),
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.rl.end_scissor_mode"),
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.rl.draw_text_ex"),
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.rl.draw_rectangle_rounded"),
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.rl.draw_rectangle_gradient_ex"),
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.rl.draw_texture_ex",
              side_effect=lambda tex, pos, *_args: texture_calls.append((tex, pos.x, pos.y))),
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.rl.get_time", return_value=0.0),
      ):
        mock_gui.font.return_value = MagicMock()
        dialog._render(dialog._rect)

      return dialog, scissor_calls, texture_calls, hint_rects

    # Compare non-empty text (for backspace, enter, text_field_rect, top hit rects)
    d0, sc0, tex0, _ = render_at(0.0, "secret12")
    d120, sc120, tex120, _ = render_at(120.0, "secret12")

    self.assertEqual(sc120[0][0], sc0[0][0] + 120)
    self.assertEqual(sc120[0][2], sc0[0][2])

    self.assertEqual(d120._top_left_button_rect.x, d0._top_left_button_rect.x + 120)
    self.assertEqual(d120._top_left_button_rect.width, d0._top_left_button_rect.width)
    self.assertEqual(d120._top_right_button_rect.x, d0._top_right_button_rect.x + 120)
    self.assertEqual(d120._top_right_button_rect.width, d0._top_right_button_rect.width)

    # Backspace + enter + enter_disabled textures all shift by +120
    self.assertEqual(len(tex0), len(tex120))
    for (_, x0, _), (_, x120, _) in zip(tex0, tex120, strict=True):
      self.assertAlmostEqual(x120, x0 + 120)

    # Compare empty text (for hint_rect)
    _, _, _, hints0 = render_at(0.0, "")
    _, _, _, hints120 = render_at(120.0, "")
    self.assertEqual(len(hints0), 1)
    self.assertEqual(len(hints120), 1)
    self.assertAlmostEqual(hints120[0].x, hints0[0].x + 120)
    self.assertAlmostEqual(hints120[0].width, hints0[0].width)

  def test_validation_hint_shown_when_invalid_and_hidden_when_valid(self):
    dialog, fake_kb = _make_big_input_dialog(default_text="short", minimum_length=8, max_length=63)
    drawn_texts: list[tuple[str, float]] = []

    def render_once():
      drawn_texts.clear()
      with (
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.gui_app") as mock_gui,
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.measure_text_cached",
              side_effect=lambda _font, s, _size: rl.Vector2(len(s) * 15, 32)),
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.rl.begin_scissor_mode"),
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.rl.end_scissor_mode"),
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.rl.draw_text_ex",
              side_effect=lambda _font, text, pos, *_args: drawn_texts.append((text, pos.x))),
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.rl.draw_rectangle_rounded"),
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.rl.draw_rectangle_gradient_ex"),
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.rl.draw_texture_ex"),
        patch("openpilot.selfdrive.ui.mici.widgets.dialog.rl.get_time", return_value=0.0),
      ):
        mock_gui.font.return_value = MagicMock()
        dialog._render(dialog._rect)

    # Fewer than 8 characters -> validation hint rendered aligned with text field
    render_once()
    hint_texts = [t for t, _ in drawn_texts if "8" in t]
    self.assertEqual(len(hint_texts), 1)
    left_inset = PADDING / 2 + dialog._enter_img.width + PADDING
    hint_x = [x for t, x in drawn_texts if "8" in t][0]
    self.assertAlmostEqual(hint_x, left_inset)

    # 8 characters -> valid, no validation hint rendered
    fake_kb.set_text("12345678")
    render_once()
    self.assertEqual([t for t, _ in drawn_texts if t != "12345678"], [])

    # Over 63 characters -> invalid, max length hint rendered
    fake_kb.set_text("a" * 64)
    render_once()
    self.assertTrue(any("63" in t for t, _ in drawn_texts))


class TestMiciKeyboardAndWifiUI(unittest.TestCase):
  def _make_mici_keyboard(self, max_length: int | None = None) -> MiciKeyboard:
    with (
      patch("openpilot.system.ui.widgets.mici_keyboard.gui_app") as mock_gui,
    ):
      mock_gui.target_fps = 60
      mock_gui.font.return_value = MagicMock()
      mock_gui.texture.return_value = MagicMock(width=38, height=38)
      return MiciKeyboard(max_length=max_length)

  def test_mici_keyboard_enforces_max_length(self):
    kb = self._make_mici_keyboard(max_length=4)

    # set_text truncates to max_length
    kb.set_text("abcdef")
    self.assertEqual(kb.text(), "abcd")

    # space() and _commit_key() do not exceed max_length
    kb.space()
    self.assertEqual(kb.text(), "abcd")

    key_a = kb._lower_keys[1][0]  # 'a'
    kb._closest_key = (key_a, 0.0)
    kb._active_slot = 0
    # At max length, candidate char is empty and commit does not append
    self.assertEqual(kb.get_candidate_character(), "")
    with patch("openpilot.system.ui.widgets.mici_keyboard.rl.get_time", return_value=1.0):
      kb._commit_key()
    self.assertEqual(kb.text(), "abcd")

    # After backspace, typing works up to max_length again
    kb.backspace()
    self.assertEqual(kb.text(), "abc")
    kb._closest_key = (key_a, 0.0)
    kb._active_slot = 0
    self.assertEqual(kb.get_candidate_character(), key_a.char)
    with patch("openpilot.system.ui.widgets.mici_keyboard.rl.get_time", return_value=1.0):
      kb._commit_key()
    self.assertEqual(kb.text(), "abc" + key_a.char)

  def test_wifi_ui_mici_need_auth_enforces_wpa2_max_length(self):
    mock_wm = MagicMock()
    pushed: list[BigInputDialog] = []
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.network.wifi_ui.gui_app") as mock_wifi_gui,
      patch("openpilot.selfdrive.ui.mici.layouts.settings.network.wifi_ui.ScanningButton"),
      patch("openpilot.selfdrive.ui.mici.widgets.dialog.gui_app") as mock_dlg_gui,
      patch("openpilot.selfdrive.ui.mici.widgets.dialog.UnifiedLabel"),
      patch("openpilot.system.ui.widgets.mici_keyboard.gui_app") as mock_kb_gui,
      patch("openpilot.system.ui.widgets.nav_widget.gui_app") as mock_nav_gui,
      patch("openpilot.system.ui.widgets.scroller.gui_app") as mock_scroller_gui,
    ):
      for g in (mock_wifi_gui, mock_dlg_gui, mock_kb_gui, mock_nav_gui, mock_scroller_gui):
        g.width = 536
        g.height = 240
        g.target_fps = 60
        g.font.return_value = MagicMock()
        g.texture.return_value = MagicMock(width=42, height=36)
      mock_wifi_gui.push_widget.side_effect = pushed.append

      wifi_ui = WifiUIMici(mock_wm)
      wifi_ui._on_need_auth("MyNetwork", incorrect_password=False)

    self.assertEqual(len(pushed), 1)
    dlg = pushed[0]
    self.assertEqual(dlg._minimum_length, 8)
    self.assertEqual(dlg._max_length, 63)
    dlg._keyboard.set_text("x" * 70)
    self.assertEqual(len(dlg._keyboard.text()), 63)
    self.assertFalse(dlg._text_valid("1234567"))
    self.assertTrue(dlg._text_valid("12345678"))
    self.assertTrue(dlg._text_valid("x" * 63))
    self.assertFalse(dlg._text_valid("x" * 64))


class TestKeyboard(unittest.TestCase):
  def _make_keyboard(self, **kwargs) -> Keyboard:
    with (
      patch("openpilot.system.ui.widgets.keyboard.gui_app") as mock_gui,
      patch("openpilot.system.ui.widgets.label.gui_app") as mock_label_gui,
      patch("openpilot.system.ui.widgets.label.measure_text_cached",
            side_effect=lambda _font, text, _size: rl.Vector2(len(text) * 20, 50)),
    ):
      mock_gui.texture.return_value = MagicMock(width=80, height=80)
      mock_label_gui.font.return_value = MagicMock()
      return Keyboard(**kwargs)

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

  def test_password_mode_without_toggle_masks_immediately(self):
    kb = self._make_keyboard(password_mode=True, show_password_toggle=False)
    kb.set_text("secret12")
    self.assertTrue(kb._input_box._password_mode)
    self.assertEqual(kb._input_box._get_display_text(), PASSWORD_MASK_CHAR * 8)

    # Even if _password_mode is updated before render, _render_input_area syncs it without toggle
    kb._password_mode = False
    with (
      patch.object(kb._input_box, "render"),
      patch("openpilot.system.ui.widgets.keyboard.rl.draw_line_ex"),
    ):
      kb._render_input_area(rl.Rectangle(0, 0, 1000, 100))
    self.assertFalse(kb._input_box._password_mode)

  def test_reset_and_clear_restore_defaults_and_prevent_masking_leaks(self):
    kb = self._make_keyboard(max_text_size=64, min_text_size=8, password_mode=True, show_password_toggle=True)
    self.assertTrue(kb._password_mode)
    self.assertTrue(kb._input_box._password_mode)
    self.assertTrue(kb._show_password_toggle)

    # User toggles eye button to reveal password
    kb._eye_button_callback()
    self.assertFalse(kb._password_mode)
    self.assertFalse(kb._input_box._password_mode)

    # Resetting without overrides restores initial defaults (masked + toggle visible)
    kb.reset(min_text_size=8)
    self.assertTrue(kb._password_mode)
    self.assertTrue(kb._input_box._password_mode)
    self.assertTrue(kb._show_password_toggle)
    self.assertEqual(kb._max_text_size, 64)

    # Reusing keyboard for plaintext APN/SSID disables masking and hides eye toggle
    kb.reset(min_text_size=0, password_mode=False, show_password_toggle=False, max_text_size=32)
    self.assertFalse(kb._password_mode)
    self.assertFalse(kb._input_box._password_mode)
    self.assertFalse(kb._show_password_toggle)
    self.assertEqual(kb._max_text_size, 32)
    kb.set_text("a" * 40)
    self.assertEqual(len(kb.text), 32)

    # clear() without overrides restores defaults again
    kb.clear()
    self.assertTrue(kb._password_mode)
    self.assertTrue(kb._input_box._password_mode)
    self.assertTrue(kb._show_password_toggle)
    self.assertEqual(kb._max_text_size, 64)

  def test_inline_validation_hint_rendered_when_enter_disabled(self):
    kb = self._make_keyboard(min_text_size=8)
    kb.set_text("1234")

    with (
      patch.object(kb._input_box, "render"),
      patch("openpilot.system.ui.widgets.keyboard.rl.draw_line_ex"),
      patch("openpilot.system.ui.widgets.keyboard.gui_label") as mock_label,
    ):
      kb._render_input_area(rl.Rectangle(50, 200, 1800, 100))
      mock_label.assert_called_once()
      self.assertTrue("8" in mock_label.call_args.args[1])

      # Once text reaches min_text_size, hint is no longer rendered
      mock_label.reset_mock()
      kb.set_text("12345678")
      kb._render_input_area(rl.Rectangle(50, 200, 1800, 100))
      mock_label.assert_not_called()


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

  def test_prefilled_long_text_scrolls_on_first_render_and_clamps_on_mask_toggle(self):
    def fake_measure(_font, text, _size):
      # Plaintext chars are 40px wide; mask bullets are 15px wide
      width = sum(15 if c == PASSWORD_MASK_CHAR else 40 for c in text)
      return rl.Vector2(width, 50)

    with (
      patch("openpilot.system.ui.widgets.inputbox.gui_app") as mock_gui,
      patch("openpilot.system.ui.widgets.inputbox.measure_text_cached", side_effect=fake_measure),
      patch("openpilot.system.ui.widgets.inputbox.rl.draw_rectangle_rec"),
      patch("openpilot.system.ui.widgets.inputbox.rl.begin_scissor_mode"),
      patch("openpilot.system.ui.widgets.inputbox.rl.draw_text_ex"),
      patch("openpilot.system.ui.widgets.inputbox.rl.draw_line"),
      patch("openpilot.system.ui.widgets.inputbox.rl.end_scissor_mode"),
      patch("openpilot.system.ui.widgets.inputbox.rl.get_key_pressed", return_value=0),
      patch("openpilot.system.ui.widgets.inputbox.rl.get_char_pressed", return_value=0),
    ):
      mock_gui.font.return_value = MagicMock()
      box = InputBox(max_text_size=64, password_mode=False)
      box.text = "W" * 40  # 1600px wide before first render
      self.assertTrue(box._text_offset_dirty)
      self.assertEqual(box._text_offset, 0)

      rect = rl.Rectangle(0, 0, 500, 100)  # visible_width = 480
      box._render(rect)
      self.assertFalse(box._text_offset_dirty)
      # Cursor at 1600px must be within [offset, offset + 480]
      self.assertGreater(box._text_offset, 0)
      self.assertGreaterEqual(1600, box._text_offset)
      self.assertLessEqual(1600, box._text_offset + 480)

      # Switching to password mode shrinks text to 40 * 15 = 600px; offset must clamp cleanly
      box.set_password_mode(True)
      self.assertLessEqual(box._text_offset, 600 - 480 + 10)
      self.assertGreaterEqual(600, box._text_offset)
      self.assertLessEqual(600, box._text_offset + 480)

  def test_exact_character_reveal_cleared_on_cursor_move_and_deletes(self):
    now = [200.0]
    with (
      patch("openpilot.system.ui.widgets.inputbox.time.monotonic", side_effect=lambda: now[0]),
      patch("openpilot.system.ui.widgets.inputbox.gui_app") as mock_gui,
      patch("openpilot.system.ui.widgets.inputbox.measure_text_cached",
            side_effect=lambda _font, text, _size: rl.Vector2(len(text) * 20, 50)),
    ):
      mock_gui.font.return_value = MagicMock()
      box = InputBox(password_mode=True)
      box._visible_width = 500

      # Type 'a', 'b', 'c' -> only 'c' revealed
      box.add_char_at_cursor("a")
      self.assertEqual(box._get_display_text(), "a")
      box.add_char_at_cursor("b")
      self.assertEqual(box._get_display_text(), PASSWORD_MASK_CHAR + "b")
      box.add_char_at_cursor("c")
      self.assertEqual(box._get_display_text(), PASSWORD_MASK_CHAR * 2 + "c")

      # Moving cursor within 1.5s clears reveal (never reveals an unrelated character)
      now[0] += 0.2
      box.set_cursor_position(1)
      self.assertEqual(box._get_display_text(), PASSWORD_MASK_CHAR * 3)

      # Inserting in the middle reveals the exact inserted character at index 1
      box.add_char_at_cursor("X")
      self.assertEqual(box._get_display_text(), PASSWORD_MASK_CHAR + "X" + PASSWORD_MASK_CHAR * 2)

      # Backspace within 1.5s clears reveal
      now[0] += 0.2
      box.delete_char_before_cursor()
      self.assertEqual(box._get_display_text(), PASSWORD_MASK_CHAR * 3)

      # Insert again, then forward-delete within 1.5s clears reveal
      box.add_char_at_cursor("Y")
      self.assertEqual(box._get_display_text(), PASSWORD_MASK_CHAR + "Y" + PASSWORD_MASK_CHAR * 2)
      box.delete_char_at_cursor()
      self.assertEqual(box._get_display_text(), PASSWORD_MASK_CHAR * 3)

      # Insert again (cursor is now at index 2), then text.setter clears reveal
      box.add_char_at_cursor("Z")
      self.assertEqual(box._get_display_text(), PASSWORD_MASK_CHAR * 2 + "Z" + PASSWORD_MASK_CHAR)
      box.text = "abcd"
      self.assertEqual(box._get_display_text(), PASSWORD_MASK_CHAR * 4)

      # Insert again, then wait past PASSWORD_MASK_DELAY -> masks automatically
      box.add_char_at_cursor("!")
      self.assertEqual(box._get_display_text(), PASSWORD_MASK_CHAR * 4 + "!")
      now[0] += PASSWORD_MASK_DELAY + 0.1
      self.assertEqual(box._get_display_text(), PASSWORD_MASK_CHAR * 5)

      # Insert again, then set_password_mode(False) and back to True clears reveal timer
      box.add_char_at_cursor("?")
      self.assertEqual(box._get_display_text(), PASSWORD_MASK_CHAR * 5 + "?")
      box.set_password_mode(False)
      box.set_password_mode(True)
      self.assertEqual(box._get_display_text(), PASSWORD_MASK_CHAR * 6)

      # Insert again, then clear() resets reveal state
      box.add_char_at_cursor("1")
      box.clear()
      self.assertIsNone(box._revealed_char_index)
      self.assertEqual(box._last_char_time, 0)


if __name__ == "__main__":
  unittest.main()
