import raylib_nb as rl
import time
from openpilot.system.ui.lib.application import gui_app, MousePos, FONT_SCALE
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

PASSWORD_MASK_CHAR = "•"
PASSWORD_MASK_DELAY = 1.5  # Seconds to show character before masking
CURSOR_BLINK_INTERVAL = 0.5  # Seconds per cursor blink toggle
KEY_REPEAT_DELAY = 0.5  # Seconds before held key starts repeating
KEY_REPEAT_INTERVAL = 0.067  # Seconds between held key repeats


class InputBox(Widget):
  def __init__(self, max_text_size=255, password_mode=False):
    super().__init__()
    self._max_text_size = max_text_size
    self._input_text = ""
    self._cursor_position = 0
    self._password_mode = password_mode
    self._last_blink_time = time.monotonic()
    self._show_cursor = False
    self._last_key_pressed = 0
    self._key_press_time = 0.0
    self._last_repeat_time = 0.0
    self._repeat_delay = KEY_REPEAT_DELAY
    self._repeat_rate = KEY_REPEAT_INTERVAL
    self._text_offset = 0
    self._visible_width = 0
    self._font_size = 80
    self._text_offset_dirty = False
    self._last_char_time = 0  # Track when last character was added
    self._revealed_char_index: int | None = None
    self._masked_length = 0  # How many characters are currently masked

  @property
  def text(self):
    return self._input_text

  @text.setter
  def text(self, value):
    self._input_text = value[: self._max_text_size]
    self._cursor_position = len(self._input_text)
    self._clear_revealed_char()
    if self._visible_width == 0:
      self._text_offset_dirty = True
    else:
      self._update_text_offset()

  def set_max_text_size(self, max_text_size: int):
    self._max_text_size = max_text_size
    if len(self._input_text) > max_text_size:
      self._input_text = self._input_text[:max_text_size]
      self._cursor_position = min(self._cursor_position, len(self._input_text))
      self._clear_revealed_char()
      self._update_text_offset()

  def set_password_mode(self, password_mode):
    if self._password_mode == password_mode:
      return
    self._password_mode = password_mode
    self._clear_revealed_char()
    self._update_text_offset()

  def _clear_revealed_char(self):
    self._last_char_time = 0
    self._revealed_char_index = None

  def clear(self):
    self._input_text = ''
    self._cursor_position = 0
    self._text_offset = 0
    self._text_offset_dirty = False
    self._clear_revealed_char()

  def set_cursor_position(self, position):
    """Set the cursor position and reset the blink timer."""
    if 0 <= position <= len(self._input_text):
      self._cursor_position = position
      self._clear_revealed_char()
      self._last_blink_time = time.monotonic()
      self._show_cursor = True
      self._update_text_offset()

  def _update_text_offset(self):
    """Ensure the cursor is visible by adjusting text offset."""
    if self._visible_width == 0:
      self._text_offset_dirty = True
      return

    font = gui_app.font()
    display_text = self._get_display_text()
    padding = 10

    if self._cursor_position > 0:
      cursor_x = measure_text_cached(font, display_text[: self._cursor_position], self._font_size).x
    else:
      cursor_x = 0

    visible_width = max(0, self._visible_width - (padding * 2))
    total_width = measure_text_cached(font, display_text, self._font_size).x if display_text else 0
    max_offset = max(0, total_width - visible_width + padding) if total_width > visible_width else 0
    if self._text_offset > max_offset:
      self._text_offset = max_offset

    # Adjust offset if cursor would be outside visible area
    if cursor_x < self._text_offset:
      self._text_offset = max(0, cursor_x - padding)
    elif cursor_x > self._text_offset + visible_width:
      self._text_offset = cursor_x - visible_width + padding

  def add_char_at_cursor(self, char):
    """Add a character at the current cursor position."""
    if len(self._input_text) < self._max_text_size:
      inserted_index = self._cursor_position
      self._input_text = self._input_text[: self._cursor_position] + char + self._input_text[self._cursor_position:]
      self.set_cursor_position(self._cursor_position + 1)

      if self._password_mode:
        self._last_char_time = time.monotonic()
        self._revealed_char_index = inserted_index
        self._update_text_offset()

      return True
    return False

  def delete_char_before_cursor(self):
    """Delete the character before the cursor position (backspace)."""
    self._clear_revealed_char()
    if self._cursor_position > 0:
      self._input_text = self._input_text[: self._cursor_position - 1] + self._input_text[self._cursor_position:]
      self.set_cursor_position(self._cursor_position - 1)
      return True
    return False

  def delete_char_at_cursor(self):
    """Delete the character at the cursor position (delete)."""
    self._clear_revealed_char()
    if self._cursor_position < len(self._input_text):
      self._input_text = self._input_text[: self._cursor_position] + self._input_text[self._cursor_position + 1:]
      self.set_cursor_position(self._cursor_position)
      return True
    return False

  def _render(self, rect, color=rl.BLACK, border_color=rl.DARKGRAY, text_color=rl.WHITE, font_size=80):
    # Store dimensions for text offset calculations
    needs_offset_update = (
      self._text_offset_dirty
      or self._visible_width != rect.width
      or self._font_size != font_size
    )
    self._visible_width = rect.width
    self._font_size = font_size
    if needs_offset_update:
      self._text_offset_dirty = False
      self._update_text_offset()

    # Draw input box
    rl.draw_rectangle_rec(rect, color)

    # Process keyboard input
    self._handle_keyboard_input()

    # Update cursor blink
    now = time.monotonic()
    if now - self._last_blink_time >= CURSOR_BLINK_INTERVAL:
      self._show_cursor = not self._show_cursor
      self._last_blink_time = now

    # Display text
    font = gui_app.font()
    display_text = self._get_display_text()
    padding = 10

    # Clip text within input box bounds
    buffer = 2
    rl.begin_scissor_mode(int(rect.x + padding - buffer), int(rect.y), int(rect.width - padding * 2 + buffer * 2), int(rect.height))
    rl.draw_text_ex(
      font,
      display_text,
      rl.Vector2(int(rect.x + padding - self._text_offset), int(rect.y + rect.height / 2 - font_size * FONT_SCALE / 2)),
      font_size,
      0,
      text_color,
    )

    # Draw cursor
    if self._show_cursor:
      cursor_x = rect.x + padding
      if len(display_text) > 0 and self._cursor_position > 0:
        cursor_x += measure_text_cached(font, display_text[: self._cursor_position], font_size).x

      # Apply text offset to cursor position
      cursor_x -= self._text_offset

      cursor_height = font_size * FONT_SCALE + 4
      cursor_y = rect.y + rect.height / 2 - cursor_height / 2
      rl.draw_line(int(cursor_x), int(cursor_y), int(cursor_x), int(cursor_y + cursor_height), rl.WHITE)

    rl.end_scissor_mode()

  def _get_display_text(self):
    """Get text to display, applying password masking with delay if needed."""
    if not self._password_mode:
      return self._input_text

    # Show character at exact inserted position if within delay window
    masked_text = PASSWORD_MASK_CHAR * len(self._input_text)
    if self._revealed_char_index is not None:
      if time.monotonic() - self._last_char_time < PASSWORD_MASK_DELAY and 0 <= self._revealed_char_index < len(self._input_text):
        idx = self._revealed_char_index
        return masked_text[:idx] + self._input_text[idx] + masked_text[idx + 1:]
      self._clear_revealed_char()

    return masked_text

  def _handle_mouse_release(self, mouse_pos: MousePos):
    # Calculate cursor position from click
    if len(self._input_text) > 0:
      font = gui_app.font()
      display_text = self._get_display_text()

      # Find the closest character position to the click
      relative_x = mouse_pos.x - (self._rect.x + 10) + self._text_offset
      best_pos = 0
      min_distance = float('inf')

      for i in range(len(self._input_text) + 1):
        char_width = measure_text_cached(font, display_text[:i], self._font_size).x
        distance = abs(relative_x - char_width)
        if distance < min_distance:
          min_distance = distance
          best_pos = i

      self.set_cursor_position(best_pos)
    else:
      self.set_cursor_position(0)

  def _handle_keyboard_input(self):
    now = time.monotonic()

    # Handle navigation keys
    handled_key = False
    while (key := rl.get_key_pressed()) != 0:
      handled_key = True
      self._process_key(key)
      if key in (rl.KEY_LEFT, rl.KEY_RIGHT, rl.KEY_BACKSPACE, rl.KEY_DELETE):
        self._last_key_pressed = key
        self._key_press_time = now
        self._last_repeat_time = now

    # Handle repeats for held keys
    if not handled_key and self._last_key_pressed != 0:
      if rl.is_key_down(self._last_key_pressed):
        if now - self._key_press_time >= self._repeat_delay and now - self._last_repeat_time >= self._repeat_rate:
          self._process_key(self._last_key_pressed)
          self._last_repeat_time = now
      else:
        self._last_key_pressed = 0

    # Handle text input
    while (char := rl.get_char_pressed()) != 0:
      if char >= 32:  # Filter out control characters
        self.add_char_at_cursor(chr(char))

  def _process_key(self, key):
    if key == rl.KEY_LEFT:
      if self._cursor_position > 0:
        self.set_cursor_position(self._cursor_position - 1)
    elif key == rl.KEY_RIGHT:
      if self._cursor_position < len(self._input_text):
        self.set_cursor_position(self._cursor_position + 1)
    elif key == rl.KEY_BACKSPACE:
      self.delete_char_before_cursor()
    elif key == rl.KEY_DELETE:
      self.delete_char_at_cursor()
    elif key == rl.KEY_HOME:
      self.set_cursor_position(0)
    elif key == rl.KEY_END:
      self.set_cursor_position(len(self._input_text))
