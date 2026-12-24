import raylib_nb as rl

from openpilot.selfdrive.ui.lib.usb_export import UsbExportBlockReason, UsbExportSession
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.wrap_text import wrap_text
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.button import Button, ButtonStyle

OUTER_MARGIN = 120
INNER_MARGIN = 60
BUTTON_HEIGHT = 140
BACKGROUND_COLOR = rl.Color(27, 27, 27, 255)
STATUS_CONNECTED_COLOR = rl.Color(48, 209, 88, 255)
STATUS_WAITING_COLOR = rl.Color(255, 195, 0, 255)
STATUS_BLOCKED_COLOR = rl.Color(226, 44, 44, 255)
TEXT_PRIMARY = rl.Color(240, 240, 240, 255)
TEXT_SECONDARY = rl.Color(190, 190, 190, 255)


class UsbExportDialog(Widget):
  """Offroad modal dialog for read-only USB dashcam export on comma 3X."""

  def __init__(self, session: UsbExportSession | None = None):
    super().__init__()
    self._session = session if session is not None else UsbExportSession()
    self._exit_btn = Button(tr("Exit USB Export Mode"), self._on_exit, button_style=ButtonStyle.PRIMARY)

  @property
  def active(self) -> bool:
    return self._session.active

  @property
  def host_connected(self) -> bool:
    return self._session.host_connected

  @property
  def blocked_reason(self) -> str | None:
    if self._session.blocked_reason == UsbExportBlockReason.NOT_OFFROAD:
      return tr("USB Export Mode is only available while the vehicle is off.")
    if self._session.blocked_reason == UsbExportBlockReason.CHESTNUT_PRESENT:
      return tr("Disconnect Chestnut from the primary USB-C port before using USB Export Mode.")
    return None

  def _on_exit(self) -> None:
    self._session.stop()
    gui_app.pop_widget()

  def show_event(self) -> None:
    super().show_event()
    self._session.start()

  def hide_event(self) -> None:
    super().hide_event()
    self._session.stop()

  def _update_state(self) -> None:
    super()._update_state()
    if self._session.update().should_dismiss:
      self._on_exit()

  def _status_text_and_color(self) -> tuple[str, rl.Color]:
    if self.blocked_reason:
      return tr("Unavailable"), STATUS_BLOCKED_COLOR
    if self.host_connected:
      return tr("Connected to computer (Read-Only)"), STATUS_CONNECTED_COLOR
    return tr("Waiting for USB-C computer connection..."), STATUS_WAITING_COLOR

  def _render(self, rect: rl.Rectangle) -> int:
    dialog_rect = rl.Rectangle(
      OUTER_MARGIN,
      OUTER_MARGIN,
      gui_app.width - 2 * OUTER_MARGIN,
      gui_app.height - 2 * OUTER_MARGIN,
    )
    rl.draw_rectangle_rounded(dialog_rect, 0.04, 10, BACKGROUND_COLOR)

    x = dialog_rect.x + INNER_MARGIN
    y = dialog_rect.y + INNER_MARGIN
    max_width = int(dialog_rect.width - 2 * INNER_MARGIN)

    title_font = gui_app.font(FontWeight.BOLD)
    body_font = gui_app.font(FontWeight.NORMAL)

    # Title
    rl.draw_text_ex(title_font, tr("USB Export Mode"), rl.Vector2(x, y), 68, 0.0, TEXT_PRIMARY)
    y += 90

    # Connection status indicator
    status_text, status_color = self._status_text_and_color()
    rl.draw_circle(int(x + 14), int(y + 24), 14, status_color)
    rl.draw_text_ex(title_font, status_text, rl.Vector2(x + 44, y), 46, 0.0, status_color)
    y += 74

    blocked_reason = self.blocked_reason
    if blocked_reason:
      for line in wrap_text(body_font, blocked_reason, 42, max_width):
        rl.draw_text_ex(body_font, line, rl.Vector2(x, y), 42, 0.0, TEXT_SECONDARY)
        y += 54
    else:
      summary = self._session.summary
      summary_line = tr("{} segments ({} bookmarked) • {} video files • Read-Only").format(
        summary.segment_count,
        summary.bookmarked_count,
        summary.file_count,
      )
      rl.draw_text_ex(body_font, summary_line, rl.Vector2(x, y), 38, 0.0, TEXT_PRIMARY)
      y += 66

      instructions = [
        tr("1. Connect a USB-C cable between this device and your Windows, macOS, or Linux computer."),
        tr("2. Open the OPENPILOT drive to copy clips from Bookmarked/ or Routes/."),
        tr("3. Safely eject the drive on your computer before exiting USB Export Mode."),
      ]
      if self._session.adb_was_enabled:
        instructions.append(tr("ADB over USB is temporarily paused and will be restored when you exit."))

      for item in instructions:
        for line in wrap_text(body_font, item, 36, max_width):
          rl.draw_text_ex(body_font, line, rl.Vector2(x, y), 36, 0.0, TEXT_SECONDARY)
          y += 46
        y += 14

    if rl.is_key_pressed(rl.KeyboardKey.KEY_ESCAPE):
      self._on_exit()

    button_rect = rl.Rectangle(
      dialog_rect.x + INNER_MARGIN,
      dialog_rect.y + dialog_rect.height - BUTTON_HEIGHT - INNER_MARGIN,
      dialog_rect.width - 2 * INNER_MARGIN,
      BUTTON_HEIGHT,
    )
    self._exit_btn.render(button_rect)
    return -1
