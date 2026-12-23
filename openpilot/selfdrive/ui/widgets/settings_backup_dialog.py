from collections.abc import Callable
import raylib_nb as rl

from openpilot.common.settings_backup import (
  BackupMetadata,
  SettingsBackupError,
  create_settings_backup,
  format_backup_timestamp,
  is_backup_unreadable,
  read_backup_metadata,
  restore_settings_backup,
)
from openpilot.selfdrive.ui.ui_state import parse_display_brightness_mode, ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import multilang, tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.wrap_text import wrap_text
from openpilot.system.ui.widgets import DialogResult, Widget
from openpilot.system.ui.widgets.button import Button, ButtonStyle
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog, alert_dialog

BACKDROP_COLOR = rl.Color(12, 12, 16, 185)
MODAL_BG_COLOR = rl.Color(31, 31, 34, 255)
MODAL_BORDER_COLOR = rl.Color(60, 73, 71, 200)
SUMMARY_BG_COLOR = rl.Color(42, 42, 45, 255)
DIVIDER_COLOR = rl.Color(60, 73, 71, 140)
TEXT_PRIMARY = rl.Color(228, 225, 230, 255)
TEXT_SECONDARY = rl.Color(187, 202, 198, 255)
ACCENT_INFO = rl.Color(79, 219, 204, 255)
STATUS_SUCCESS = rl.Color(78, 222, 163, 255)
STATUS_ERROR = rl.Color(255, 180, 171, 255)


class SettingsBackupDialog(Widget):
  """Centered dark modal for local JSON settings backup and restore on comma 3X."""

  def __init__(self, on_change: Callable[[], None] | None = None):
    super().__init__()
    self._on_change = on_change
    self._metadata: BackupMetadata | None = None
    self._unreadable = False
    self._status_message: str | None = None
    self._status_is_error = False

    self._close_btn = Button(lambda: tr("Close"), self._on_close, font_size=42, button_style=ButtonStyle.NORMAL)
    self._restore_btn = Button(lambda: tr("Restore Backup"), self._on_restore_click, font_size=42, button_style=ButtonStyle.NORMAL)
    self._backup_btn = Button(lambda: tr("Back Up Now"), self._on_backup_click, font_size=42, button_style=ButtonStyle.PRIMARY)

    self.refresh_metadata()

  @property
  def metadata(self) -> BackupMetadata | None:
    return self._metadata

  @property
  def status_message(self) -> str | None:
    return self._status_message

  def refresh_metadata(self) -> None:
    self._metadata = read_backup_metadata()
    self._unreadable = self._metadata is None and is_backup_unreadable()
    self._update_button_states()

  def _update_button_states(self) -> None:
    offroad = ui_state.is_offroad()
    self._backup_btn.set_enabled(offroad)
    self._restore_btn.set_enabled(offroad and self._metadata is not None)

  def show_event(self) -> None:
    super().show_event()
    self.refresh_metadata()

  def _update_state(self) -> None:
    super()._update_state()
    self._update_button_states()

  def _on_close(self) -> None:
    gui_app.pop_widget()

  def _on_backup_click(self) -> None:
    if not ui_state.is_offroad():
      self._status_message = tr("Vehicle must be off.")
      self._status_is_error = True
      return

    try:
      doc = create_settings_backup(ui_state.params)
      self._metadata = doc.metadata
      self._status_message = tr("Backup saved ({} settings).").format(doc.metadata.param_count)
      self._status_is_error = False
      self._update_button_states()
      if self._on_change:
        self._on_change()
    except SettingsBackupError as e:
      self._status_message = str(e)
      self._status_is_error = True

  def _on_restore_click(self) -> None:
    if not ui_state.is_offroad():
      self._status_message = tr("Vehicle must be off.")
      self._status_is_error = True
      return
    if self._metadata is None:
      return

    def handle_confirm(result: DialogResult) -> None:
      if result != DialogResult.CONFIRM:
        return
      if not ui_state.is_offroad():
        self._status_message = tr("Vehicle must be off.")
        self._status_is_error = True
        return
      try:
        res = restore_settings_backup(ui_state.params)
        ui_state.update_params()
        if "DisplayBrightnessMode" in res.applied_keys:
          mode = parse_display_brightness_mode(ui_state.params.get("DisplayBrightnessMode", return_default=True))
          ui_state.set_display_brightness_mode(mode)
        if "LanguageSetting" in res.applied_keys:
          lang = ui_state.params.get("LanguageSetting")
          if isinstance(lang, str) and lang in multilang.codes:
            multilang.change_language(lang)
        self._metadata = res.metadata
        if res.skipped_keys:
          self._status_message = tr("Restored {} settings ({} skipped).").format(len(res.applied_keys), len(res.skipped_keys))
        else:
          self._status_message = tr("Restored {} settings.").format(len(res.applied_keys))
        self._status_is_error = False
        if self._on_change:
          self._on_change()
      except SettingsBackupError as e:
        self._status_message = str(e)
        self._status_is_error = True

    dialog = ConfirmDialog(
      tr("Are you sure you want to restore saved settings? Current preferences will be overwritten."),
      tr("Restore"),
      callback=handle_confirm,
    )
    gui_app.push_widget(dialog)

  def _missing_backup_text(self) -> str:
    return tr("Backup unreadable") if self._unreadable else tr("No backup")

  def _backup_summary_text(self) -> str:
    if self._metadata is None:
      return self._missing_backup_text()
    ts = format_backup_timestamp(self._metadata.created_at)
    return tr("{} ({} settings)").format(ts, self._metadata.param_count)

  def _render(self, rect: rl.Rectangle) -> int:
    # Dimmed backdrop
    rl.draw_rectangle(0, 0, gui_app.width, gui_app.height, BACKDROP_COLOR)

    modal_w = min(1520, gui_app.width - 200)
    modal_h = min(840, gui_app.height - 140)
    modal_x = (gui_app.width - modal_w) / 2
    modal_y = (gui_app.height - modal_h) / 2
    modal_rect = rl.Rectangle(modal_x, modal_y, modal_w, modal_h)

    rl.draw_rectangle_rounded(modal_rect, 0.04, 12, MODAL_BG_COLOR)
    rl.draw_rectangle_rounded_lines_ex(modal_rect, 0.04, 12, 2, MODAL_BORDER_COLOR)

    pad = 64
    x = modal_rect.x + pad
    y = modal_rect.y + pad
    content_w = int(modal_rect.width - 2 * pad)

    bold_font = gui_app.font(FontWeight.BOLD)
    medium_font = gui_app.font(FontWeight.MEDIUM)
    normal_font = gui_app.font(FontWeight.NORMAL)

    # Header
    rl.draw_text_ex(bold_font, tr("Settings Backup"), rl.Vector2(x, y), 60, 0.0, TEXT_PRIMARY)
    y += 78

    subtitle = tr(
      "Back up your driving preferences, units, language, and cellular APN to persistent storage. " +
      "Device IDs, calibration, security keys, SSH and ADB access, and alpha longitudinal control are never saved."
    )
    for line in wrap_text(normal_font, subtitle, 34, content_w):
      rl.draw_text_ex(normal_font, line, rl.Vector2(x, y), 34, 0.0, TEXT_SECONDARY)
      y += 46
    y += 28

    # Compact dark summary card
    row_h = 88
    card_rect = rl.Rectangle(x, y, content_w, row_h * 2)
    rl.draw_rectangle_rounded(card_rect, 0.14, 10, SUMMARY_BG_COLOR)
    rl.draw_rectangle_rounded_lines_ex(card_rect, 0.14, 10, 1.5, DIVIDER_COLOR)

    # Row 1: Last local backup
    row_pad = 36
    row1_label = tr("Last local backup")
    row1_value = self._backup_summary_text()
    rl.draw_text_ex(medium_font, row1_label, rl.Vector2(card_rect.x + row_pad, card_rect.y + 26), 36, 0.0, TEXT_PRIMARY)
    val1_w = measure_text_cached(normal_font, row1_value, 34).x
    rl.draw_text_ex(normal_font, row1_value, rl.Vector2(card_rect.x + card_rect.width - row_pad - val1_w, card_rect.y + 27), 34, 0.0, TEXT_SECONDARY)

    # Divider
    div_y = int(card_rect.y + row_h)
    rl.draw_line(int(card_rect.x + 1), div_y, int(card_rect.x + card_rect.width - 1), div_y, DIVIDER_COLOR)

    # Row 2: USB Export Mode
    row2_label = tr("USB Export Mode")
    row2_value = tr("Included as Settings/settings_backup.json") if self._metadata is not None else self._missing_backup_text()
    rl.draw_text_ex(medium_font, row2_label, rl.Vector2(card_rect.x + row_pad, card_rect.y + row_h + 26), 36, 0.0, TEXT_PRIMARY)
    val2_w = measure_text_cached(normal_font, row2_value, 34).x
    rl.draw_text_ex(
      normal_font, row2_value, rl.Vector2(card_rect.x + card_rect.width - row_pad - val2_w, card_rect.y + row_h + 27), 34, 0.0, TEXT_SECONDARY
    )

    y = card_rect.y + card_rect.height + 32

    # Info note
    rl.draw_ring(rl.Vector2(x + 18, y + 18), 14, 16, 0, 360, 24, ACCENT_INFO)
    rl.draw_text_ex(bold_font, "i", rl.Vector2(x + 14, y + 4), 28, 0.0, ACCENT_INFO)
    note_text = tr("Backups survive uninstall and factory reset. Vehicle must be off to restore.")
    rl.draw_text_ex(normal_font, note_text, rl.Vector2(x + 52, y + 2), 32, 0.0, TEXT_SECONDARY)
    y += 52

    # Transient feedback banner
    if self._status_message:
      status_color = STATUS_ERROR if self._status_is_error else STATUS_SUCCESS
      for line in wrap_text(medium_font, self._status_message, 32, content_w):
        rl.draw_text_ex(medium_font, line, rl.Vector2(x, y), 32, 0.0, status_color)
        y += 40

    if rl.is_key_pressed(rl.KeyboardKey.KEY_ESCAPE):
      self._on_close()

    # Bottom 3-button bar
    btn_h = 118
    btn_gap = 28
    btn_w = (content_w - 2 * btn_gap) / 3
    btn_y = modal_rect.y + modal_rect.height - pad - btn_h

    self._close_btn.render(rl.Rectangle(x, btn_y, btn_w, btn_h))
    self._restore_btn.render(rl.Rectangle(x + btn_w + btn_gap, btn_y, btn_w, btn_h))
    self._backup_btn.render(rl.Rectangle(x + 2 * (btn_w + btn_gap), btn_y, btn_w, btn_h))
    return -1


class UninstallConfirmDialog(Widget):
  """Uninstall confirmation dialog warning about /data erasure with a backup option."""

  def __init__(self, on_uninstall: Callable[[bool], None] | None = None):
    super().__init__()
    self._on_uninstall = on_uninstall
    self._cancel_btn = Button(lambda: tr("Cancel"), self._on_cancel, font_size=40, button_style=ButtonStyle.NORMAL)
    self._uninstall_only_btn = Button(
      lambda: tr("Uninstall Without Backup"), self._on_uninstall_without_backup, font_size=34, button_style=ButtonStyle.DANGER
    )
    self._backup_uninstall_btn = Button(
      lambda: tr("Back Up and Uninstall"), self._on_backup_and_uninstall, font_size=36, button_style=ButtonStyle.PRIMARY
    )

  def _on_cancel(self) -> None:
    gui_app.pop_widget()

  def _perform_uninstall(self, create_backup: bool) -> None:
    if not ui_state.is_offroad():
      gui_app.pop_widget()
      gui_app.push_widget(alert_dialog(tr("Vehicle must be off.")))
      return

    if create_backup:
      try:
        create_settings_backup(ui_state.params)
      except SettingsBackupError as e:
        gui_app.pop_widget()
        gui_app.push_widget(alert_dialog(tr("Settings backup failed: {}").format(str(e))))
        return

    gui_app.pop_widget()
    if self._on_uninstall is not None:
      self._on_uninstall(create_backup)
    else:
      ui_state.params.put_bool("DoUninstall", True, block=True)

  def _on_uninstall_without_backup(self) -> None:
    self._perform_uninstall(create_backup=False)

  def _on_backup_and_uninstall(self) -> None:
    self._perform_uninstall(create_backup=True)

  def _render(self, rect: rl.Rectangle) -> int:
    rl.draw_rectangle(0, 0, gui_app.width, gui_app.height, BACKDROP_COLOR)

    modal_w = min(1640, gui_app.width - 160)
    modal_h = min(740, gui_app.height - 160)
    modal_x = (gui_app.width - modal_w) / 2
    modal_y = (gui_app.height - modal_h) / 2
    modal_rect = rl.Rectangle(modal_x, modal_y, modal_w, modal_h)

    rl.draw_rectangle_rounded(modal_rect, 0.04, 12, MODAL_BG_COLOR)
    rl.draw_rectangle_rounded_lines_ex(modal_rect, 0.04, 12, 2, MODAL_BORDER_COLOR)

    pad = 64
    x = modal_rect.x + pad
    y = modal_rect.y + pad
    content_w = int(modal_rect.width - 2 * pad)

    bold_font = gui_app.font(FontWeight.BOLD)
    normal_font = gui_app.font(FontWeight.NORMAL)

    rl.draw_text_ex(bold_font, tr("Uninstall openpilot"), rl.Vector2(x, y), 60, 0.0, TEXT_PRIMARY)
    y += 88

    warning = tr("Are you sure you want to uninstall? Uninstalling erases /data, including all saved settings, cellular APN, and SSH keys.")
    for line in wrap_text(normal_font, warning, 40, content_w):
      rl.draw_text_ex(normal_font, line, rl.Vector2(x, y), 40, 0.0, TEXT_PRIMARY)
      y += 54
    y += 24

    subtext = tr("Backups survive uninstall and factory reset. Vehicle must be off to restore.")
    for line in wrap_text(normal_font, subtext, 34, content_w):
      rl.draw_text_ex(normal_font, line, rl.Vector2(x, y), 34, 0.0, TEXT_SECONDARY)
      y += 46

    if rl.is_key_pressed(rl.KeyboardKey.KEY_ESCAPE):
      self._on_cancel()

    btn_h = 132
    btn_gap = 24
    btn_w = (content_w - 2 * btn_gap) / 3
    btn_y = modal_rect.y + modal_rect.height - pad - btn_h

    self._cancel_btn.render(rl.Rectangle(x, btn_y, btn_w, btn_h))
    self._uninstall_only_btn.render(rl.Rectangle(x + btn_w + btn_gap, btn_y, btn_w, btn_h))
    self._backup_uninstall_btn.render(rl.Rectangle(x + 2 * (btn_w + btn_gap), btn_y, btn_w, btn_h))
    return -1
