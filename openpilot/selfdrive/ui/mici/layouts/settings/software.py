import raylib_nb as rl
from enum import IntEnum
from collections.abc import Callable

from openpilot.common.settings_backup import SettingsBackupError, create_settings_backup
from openpilot.common.time_helpers import system_time_valid
from openpilot.selfdrive.ui.layouts.settings.common import (
  SoftwareParamsRefreshGuard,
  UPDATER_CHECK_SIGNAL,
  UPDATER_DOWNLOAD_SIGNAL,
  classify_update_exception,
  format_updater_state,
  get_sorted_branches,
  signal_updater,
  time_ago,
)
from openpilot.selfdrive.ui.mici.widgets.info import InfoLayoutMici
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, GreyBigButton
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog, BigDialog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app, MousePos
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets.html_render import ElementType, HtmlRenderer
from openpilot.system.ui.widgets.scroller import NavRawScrollPanel, NavScroller

UPDATER_TIMEOUT = 10.0  # seconds to wait for updater to respond


def _split_description(desc: str) -> tuple[str, str, str, str] | None:
  # UpdaterCurrentDescription/UpdaterNewDescription format: "version / branch / commit / date"
  parts = [p.strip() for p in desc.split(" / ")]
  if len(parts) != 4:
    return None
  version, branch, commit, date = parts
  return version, branch, commit, date


class UpdaterState(IntEnum):
  IDLE = 0
  WAITING_FOR_UPDATER = 1
  UPDATER_RESPONDING = 2


class MiciReleaseNotesModal(NavRawScrollPanel):
  def __init__(self, text: str):
    super().__init__()
    self._content = HtmlRenderer(text=text, text_size={ElementType.P: 28})

  def _render(self, rect: rl.Rectangle):
    content_height = self._content.get_total_height(int(rect.width)) + 20
    scroll_content_rect = rl.Rectangle(rect.x, rect.y, rect.width, content_height)
    scroll_offset = round(self._scroll_panel.update(rect, scroll_content_rect.height))
    scroll_content_rect.y += scroll_offset + 10
    self._content.render(scroll_content_rect)


class ReleaseNotesButton(BigButton):
  def __init__(self, title: str, notes_getter: Callable[[], str], desc_getter: Callable[[], str]):
    super().__init__(title, "", gui_app.texture("icons_mici/settings/device/info.png", 64, 64))
    self._notes_getter = notes_getter
    self._desc_getter = desc_getter
    self.set_visible(lambda: bool(self._notes_getter()))
    self.set_click_callback(self._on_click)

  def _update_state(self):
    super()._update_state()
    desc = _split_description(self._desc_getter())
    value = desc[0] if desc is not None else ""
    if self.get_value() != value:
      self.set_value(value)

  def _on_click(self):
    notes = self._notes_getter()
    if notes:
      gui_app.push_widget(MiciReleaseNotesModal(notes))


class SoftwareInfoLayoutMici(InfoLayoutMici):
  def __init__(self):
    super().__init__(tr("version"), "", tr("branch"), "")

  def _update_state(self):
    super()._update_state()

    snapshot = ui_state.software_params
    desc = _split_description(snapshot.updater_current_description)
    if desc is not None:
      version, branch, commit, date = desc
      self.subtext1.set_text(f"{version} ({date})")
      self.subtext2.set_text(f"{branch} ({commit})")
    else:
      self.subtext1.set_text(snapshot.version or tr("N/A"))
      self.subtext2.set_text(snapshot.git_branch or tr("N/A"))


class CheckUpdateButton(BigButton):
  def __init__(self):
    self._txt_update_icon = gui_app.texture("icons_mici/settings/device/update.png", 64, 75)
    self._txt_up_to_date_icon = gui_app.texture("icons_mici/settings/device/up_to_date.png", 64, 64)
    super().__init__(tr("check for update"), "", self._txt_update_icon)

    self._waiting_for_updater_t: float | None = None
    self._hide_value_t: float | None = None
    self._last_raw_state: str = ""
    self._state: UpdaterState = UpdaterState.IDLE

    ui_state.add_offroad_transition_callback(self.offroad_transition)

  def offroad_transition(self):
    if ui_state.is_offroad():
      self.set_enabled(True)

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)

    if not system_time_valid() or ui_state.sm["deviceState"].networkType == 0:
      dlg = BigDialog("", tr("Please connect to Wi-Fi to update."))
      gui_app.push_widget(dlg)
      return

    self._signal_updater(UPDATER_DOWNLOAD_SIGNAL if self.get_value() == tr("download update") else UPDATER_CHECK_SIGNAL)

  def check_for_update(self):
    self._signal_updater(UPDATER_CHECK_SIGNAL)

  def _signal_updater(self, sig: str):
    self.set_enabled(False)
    self._state = UpdaterState.WAITING_FOR_UPDATER
    self._hide_value_t = None
    self._last_raw_state = ""
    self.set_value("")
    self.set_icon(self._txt_update_icon)
    signal_updater(sig)

  def set_value(self, value: str, *, show_title: bool = False):
    super().set_value(value)
    self._sub_label.set_font_size(24 if show_title else 36)
    if value and not show_title:
      self.set_text("")
    else:
      self.set_text(tr("check for update"))

  def _update_state(self):
    super()._update_state()

    if ui_state.started:
      self.set_enabled(False)
      return

    snapshot = ui_state.software_params
    updater_state = snapshot.updater_state or "idle"
    failed = snapshot.update_failed_count > 0

    if self._state == UpdaterState.WAITING_FOR_UPDATER:
      self.set_rotate_icon(True)
      if updater_state != "idle":
        self._state = UpdaterState.UPDATER_RESPONDING
        self._last_raw_state = updater_state
        self.set_value(format_updater_state(updater_state))

      # Recover from updater not responding (time invalid shortly after boot)
      if self._waiting_for_updater_t is None:
        self._waiting_for_updater_t = rl.get_time()

      if self._waiting_for_updater_t is not None and rl.get_time() - self._waiting_for_updater_t > UPDATER_TIMEOUT:
        self.set_rotate_icon(False)
        self.set_value(tr("updater failed\nto respond"))
        self._state = UpdaterState.IDLE
        self._hide_value_t = rl.get_time()

    elif self._state == UpdaterState.UPDATER_RESPONDING:
      if updater_state == "idle":
        self.set_rotate_icon(False)
        self._state = UpdaterState.IDLE
        self._hide_value_t = rl.get_time() if self._last_raw_state == "checking..." else None
        self.set_enabled(True)
      else:
        self.set_enabled(False)
        self.set_rotate_icon(True)
        self._last_raw_state = updater_state
        display_text = format_updater_state(updater_state)
        if self.get_value() != display_text:
          self.set_value(display_text)

    elif self._state == UpdaterState.IDLE:
      if updater_state != "idle":
        self._state = UpdaterState.UPDATER_RESPONDING
        self._hide_value_t = None
        self.set_enabled(False)
        self.set_icon(self._txt_update_icon)
        self.set_rotate_icon(True)
        self._last_raw_state = updater_state
        self.set_value(format_updater_state(updater_state))
      else:
        self.set_rotate_icon(False)
        if failed:
          self.set_enabled(True)  # allow retry when failure came from updater param
          error_text = classify_update_exception(snapshot.last_update_exception) or tr("failed to update")
          if self.get_value() != error_text:
            self.set_value(error_text)

        elif snapshot.updater_fetch_available:
          self.set_enabled(True)
          if self.get_value() != tr("download update"):
            self.set_value(tr("download update"))

        elif self._hide_value_t is not None:
          self.set_enabled(True)
          if self._last_raw_state == "checking..." and self.get_value() != tr("up to date"):
            self.set_value(tr("up to date"))
            self.set_icon(self._txt_up_to_date_icon)

          # Transition back to relative last-checked timestamp after 3s
          if rl.get_time() - self._hide_value_t > 3.0:
            self._hide_value_t = None
            self._last_raw_state = ""
            self.set_icon(self._txt_update_icon)
            last_checked = tr("last checked {}").format(time_ago(snapshot.last_update_time))
            self.set_value(last_checked, show_title=True)
        else:
          self.set_enabled(True)
          self.set_icon(self._txt_update_icon)
          last_checked = tr("last checked {}").format(time_ago(snapshot.last_update_time))
          if self.get_value() != last_checked or self.text != tr("check for update"):
            self.set_value(last_checked, show_title=True)

    if self._state != UpdaterState.WAITING_FOR_UPDATER:
      self._waiting_for_updater_t = None


class InstallUpdateButton(BigButton):
  def __init__(self):
    self._reboot_icon = gui_app.texture("icons_mici/settings/device/reboot.png", 64, 70)
    super().__init__(tr("install now"), "", self._reboot_icon)
    self.set_visible(lambda: ui_state.is_offroad() and ui_state.software_params.update_available)
    self.set_click_callback(self._on_click)

  def _update_state(self):
    super()._update_state()

    desc = _split_description(ui_state.software_params.updater_new_description)
    value = f"{desc[0]} ({desc[1]})" if desc is not None else ""
    if self.get_value() != value:
      self.set_value(value)

  def _on_click(self):
    if ui_state.engaged:
      gui_app.push_widget(BigDialog("", tr("Disengage to {}").format(tr("install"))))
      return
    if not ui_state.is_offroad():
      return

    desc = _split_description(ui_state.software_params.updater_new_description)
    title = tr("slide to\ninstall {}\n& reboot").format(desc[0]) if desc is not None else tr("slide to\ninstall & reboot")

    def confirm_callback():
      if not ui_state.engaged and ui_state.is_offroad():
        self.set_enabled(False)
        ui_state.params.put_bool("DoReboot", True, block=True)

    gui_app.push_widget(BigConfirmationDialog(title, self._reboot_icon, confirm_callback, exit_on_confirm=False))


class BranchSelectPage(NavScroller):
  def __init__(self, on_select: Callable[[str], None]):
    super().__init__()

    params = ui_state.params
    branches = get_sorted_branches(
      params.get("UpdaterAvailableBranches"),
      params.get("GitBranch"),
    )

    current_target = params.get("UpdaterTargetBranch") or ""
    check_icon = gui_app.texture("icons_mici/settings/device/up_to_date.png", 64, 64)

    buttons = []
    for branch in branches:
      btn = BigButton(branch, "", check_icon if branch == current_target else None, scroll=True)
      btn.set_click_callback(lambda b=branch: self.dismiss(lambda: on_select(b)))
      buttons.append(btn)
    self._scroller.add_widgets(buttons)


class TargetBranchButton(BigButton):
  def __init__(self, check_update_btn: CheckUpdateButton):
    super().__init__(tr("target branch"), ui_state.software_params.updater_target_branch,
                     description=tr("Select the software branch to download on the next update check."))
    self._check_update_btn = check_update_btn
    self.set_click_callback(self._on_click)
    self.set_visible(not ui_state.params.get_bool("IsTestedBranch"))
    self.set_enabled(lambda: ui_state.is_offroad())

  def _update_state(self):
    super()._update_state()

    target = ui_state.software_params.updater_target_branch
    if self.get_value() != target:
      self.set_value(target)

  def _on_click(self):
    if not ui_state.params.get("UpdaterAvailableBranches"):
      gui_app.push_widget(BigDialog("", tr("Failed to get available branches. Ensure you're connected to the internet and try again.")))
      return
    gui_app.push_widget(BranchSelectPage(self._on_select))

  def _on_select(self, branch: str):
    ui_state.params.put("UpdaterTargetBranch", branch, block=True)
    ui_state.request_software_params_refresh(updater_target_branch=branch)
    self.set_value(branch)
    self._check_update_btn.check_for_update()


class UninstallOptionsScroller(NavScroller):
  """Warns that uninstalling erases /data and offers Back Up and Uninstall alongside Uninstall Without Backup."""

  def __init__(self):
    super().__init__()
    uninstall_icon = gui_app.texture("icons_mici/settings/device/uninstall.png", 64, 64)
    backup_icon = gui_app.texture("icons_mici/settings/device/up_to_date.png", 64, 64)
    reset_icon = gui_app.texture("icons_mici/setup/factory_reset.png", 64, 64)

    warning_card = GreyBigButton(
      tr("erases /data"),
      tr("Are you sure you want to uninstall? Uninstalling erases /data, including all saved settings, cellular APN, and SSH keys."),
      reset_icon,
    )

    backup_and_uninstall_btn = BigButton(
      tr("back up &\nuninstall"),
      "",
      backup_icon,
    )
    backup_and_uninstall_btn.set_click_callback(self._on_backup_and_uninstall)
    backup_and_uninstall_btn.set_enabled(lambda: ui_state.is_offroad())

    uninstall_without_backup_btn = BigButton(
      tr("uninstall\nwithout backup"),
      "",
      uninstall_icon,
    )
    uninstall_without_backup_btn.set_click_callback(self._on_uninstall_without_backup)
    uninstall_without_backup_btn.set_enabled(lambda: ui_state.is_offroad())

    self._scroller.add_widgets([
      warning_card,
      backup_and_uninstall_btn,
      uninstall_without_backup_btn,
    ])

  def _on_backup_and_uninstall(self) -> None:
    if not ui_state.is_offroad():
      gui_app.push_widget(BigDialog("", tr("Vehicle must be off.")))
      return

    uninstall_icon = gui_app.texture("icons_mici/settings/device/uninstall.png", 64, 64)

    def confirm_callback() -> None:
      if not ui_state.is_offroad():
        gui_app.push_widget(BigDialog("", tr("Vehicle must be off.")))
        return
      try:
        create_settings_backup(ui_state.params)
      except SettingsBackupError as e:
        gui_app.push_widget(BigDialog(tr("Settings Backup"), tr("Settings backup failed: {}").format(str(e))))
        return
      ui_state.params.put_bool("DoUninstall", True, block=True)

    gui_app.push_widget(BigConfirmationDialog(tr("slide to\n{}").format(tr("back up &\nuninstall")), uninstall_icon, confirm_callback, exit_on_confirm=False))

  def _on_uninstall_without_backup(self) -> None:
    if not ui_state.is_offroad():
      gui_app.push_widget(BigDialog("", tr("Vehicle must be off.")))
      return

    uninstall_icon = gui_app.texture("icons_mici/settings/device/uninstall.png", 64, 64)

    def confirm_callback() -> None:
      if not ui_state.is_offroad():
        gui_app.push_widget(BigDialog("", tr("Vehicle must be off.")))
        return
      ui_state.params.put_bool("DoUninstall", True, block=True)

    gui_app.push_widget(BigConfirmationDialog(tr("slide to\n{}").format(tr("uninstall")), uninstall_icon, confirm_callback, exit_on_confirm=False, red=True))


class SoftwareLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()
    self._software_params_guard = SoftwareParamsRefreshGuard()

    uninstall_openpilot_btn = BigButton(
      tr("uninstall openpilot"),
      "",
      gui_app.texture("icons_mici/settings/device/uninstall.png", 64, 64),
      description=tr("Are you sure you want to uninstall? Uninstalling erases /data, including all saved settings, cellular APN, and SSH keys."),
      description_icon=gui_app.texture("icons_mici/setup/factory_reset.png", 64, 64),
    )
    uninstall_openpilot_btn.set_click_callback(self._on_uninstall_click)
    uninstall_openpilot_btn.set_enabled(lambda: ui_state.is_offroad())

    check_update_btn = CheckUpdateButton()
    new_release_notes_btn = ReleaseNotesButton(
      tr("update\nrelease notes"),
      lambda: ui_state.software_params.updater_new_release_notes,
      lambda: ui_state.software_params.updater_new_description,
    )
    current_release_notes_btn = ReleaseNotesButton(
      tr("release notes"),
      lambda: ui_state.software_params.updater_current_release_notes,
      lambda: ui_state.software_params.updater_current_description,
    )
    self._scroller.add_widgets([
      SoftwareInfoLayoutMici(),
      check_update_btn,
      InstallUpdateButton(),
      TargetBranchButton(check_update_btn),
      new_release_notes_btn,
      current_release_notes_btn,
      uninstall_openpilot_btn,
    ])

  def _on_uninstall_click(self) -> None:
    if not ui_state.is_offroad():
      gui_app.push_widget(BigDialog("", tr("Vehicle must be off.")))
      return
    gui_app.push_widget(UninstallOptionsScroller())

  def show_event(self):
    super().show_event()
    self._software_params_guard.on_show()

  def hide_event(self):
    super().hide_event()
    self._software_params_guard.on_hide()
