from collections.abc import Callable

from openpilot.common.settings_backup import (
  BackupMetadata,
  SettingsBackupError,
  create_settings_backup,
  format_backup_timestamp,
  is_backup_unreadable,
  read_backup_metadata,
  restore_settings_backup,
)
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, GreyBigButton
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog, BigDialog
from openpilot.selfdrive.ui.ui_state import parse_display_brightness_mode, ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import multilang, tr
from openpilot.system.ui.widgets.scroller import NavScroller


class SettingsBackupScroller(NavScroller):
  """Offroad local JSON settings backup and restore flow for comma four (mici)."""

  def __init__(self, on_change: Callable[[], None] | None = None):
    super().__init__()
    self._on_change = on_change
    self._metadata: BackupMetadata | None = None

    backup_icon = gui_app.texture("icons_mici/settings/device/up_to_date.png", 64, 64)
    restore_icon = gui_app.texture("icons_mici/settings/device/reboot.png", 64, 70)

    self._status_card = GreyBigButton(tr("Last local backup"), "")

    self._backup_btn = BigButton(
      tr("back up\nnow"),
      "",
      backup_icon,
      description=tr("Back up or restore preferences to persistent storage. (vehicle must be off)"),
    )
    self._backup_btn.set_click_callback(self._on_backup_click)
    self._backup_btn.set_enabled(lambda: ui_state.is_offroad())

    self._restore_btn = BigButton(
      tr("restore\nbackup"),
      "",
      restore_icon,
      description=tr("Backups survive uninstall and factory reset. Vehicle must be off to restore."),
    )
    self._restore_btn.set_click_callback(self._on_restore_click)
    self._restore_btn.set_enabled(lambda: ui_state.is_offroad() and self._metadata is not None)

    self._usb_note_card = GreyBigButton(
      tr("USB Export Mode"),
      tr("Included as Settings/settings_backup.json"),
    )

    self._scroller.add_widgets([
      self._status_card,
      self._backup_btn,
      self._restore_btn,
      self._usb_note_card,
    ])
    self.refresh_metadata()

  @property
  def metadata(self) -> BackupMetadata | None:
    return self._metadata

  def refresh_metadata(self) -> None:
    self._metadata = read_backup_metadata()
    if self._metadata is None:
      missing = tr("Backup unreadable") if is_backup_unreadable() else tr("No backup")
      self._status_card.set_value(missing)
      self._restore_btn.set_value(missing)
    else:
      ts = format_backup_timestamp(self._metadata.created_at)
      self._status_card.set_value(tr("{} ({} settings)").format(ts, self._metadata.param_count))
      self._restore_btn.set_value(tr("{} settings").format(self._metadata.param_count))

  def show_event(self) -> None:
    super().show_event()
    self.refresh_metadata()

  def _on_backup_click(self) -> None:
    if not ui_state.is_offroad():
      gui_app.push_widget(BigDialog("", tr("Vehicle must be off.")))
      return

    try:
      doc = create_settings_backup(ui_state.params)
      self._metadata = doc.metadata
      self.refresh_metadata()
      if self._on_change:
        self._on_change()
      gui_app.push_widget(BigDialog(tr("Settings Backup"), tr("Backup saved ({} settings).").format(doc.metadata.param_count)))
    except SettingsBackupError as e:
      gui_app.push_widget(BigDialog(tr("Settings Backup"), tr("Settings backup failed: {}").format(str(e))))

  def _on_restore_click(self) -> None:
    if not ui_state.is_offroad():
      gui_app.push_widget(BigDialog("", tr("Vehicle must be off.")))
      return
    if self._metadata is None:
      return

    restore_icon = gui_app.texture("icons_mici/settings/device/reboot.png", 64, 70)

    def confirm_restore() -> None:
      if not ui_state.is_offroad():
        gui_app.push_widget(BigDialog("", tr("Vehicle must be off.")))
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
        self.refresh_metadata()
        if self._on_change:
          self._on_change()
        if res.skipped_keys:
          msg = tr("Restored {} settings ({} skipped).").format(len(res.applied_keys), len(res.skipped_keys))
        else:
          msg = tr("Restored {} settings.").format(len(res.applied_keys))
        gui_app.push_widget(BigDialog(tr("Settings Backup"), msg))
      except SettingsBackupError as e:
        gui_app.push_widget(BigDialog(tr("Settings Backup"), str(e)))

    gui_app.push_widget(BigConfirmationDialog(tr("slide to\nrestore"), restore_icon, confirm_restore))
