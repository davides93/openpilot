import subprocess
import time
import datetime
from openpilot.common.time_helpers import system_time_valid
from openpilot.selfdrive.ui.layouts.settings.common import classify_update_exception
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop, trn
from openpilot.system.ui.widgets import Widget, DialogResult
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog, alert_dialog
from openpilot.system.ui.widgets.list_view import button_item, text_item, ListItem
from openpilot.system.ui.widgets.option_dialog import MultiOptionDialog
from openpilot.system.ui.widgets.scroller_tici import Scroller

# TODO: remove this. updater fails to respond on startup if time is not correct
UPDATED_TIMEOUT = 10  # seconds to wait for updated to respond

# Mapping updater internal states to translatable display strings
STATE_TO_DISPLAY_TEXT = {
  "checking...": tr_noop("checking..."),
  "downloading...": tr_noop("downloading..."),
  "finalizing update...": tr_noop("finalizing update..."),
}


def time_ago(date: datetime.datetime | None) -> str:
  if not date:
    return tr("never")

  if not system_time_valid():
    return date.strftime("%a %b %d %Y")

  now = datetime.datetime.now(datetime.UTC)
  if date.tzinfo is None:
    date = date.replace(tzinfo=datetime.UTC)

  diff_seconds = int((now - date).total_seconds())
  if diff_seconds < 60:
    return tr("now")
  if diff_seconds < 3600:
    m = diff_seconds // 60
    return trn("{} minute ago", "{} minutes ago", m).format(m)
  if diff_seconds < 86400:
    h = diff_seconds // 3600
    return trn("{} hour ago", "{} hours ago", h).format(h)
  if diff_seconds < 604800:
    d = diff_seconds // 86400
    return trn("{} day ago", "{} days ago", d).format(d)
  return date.strftime("%a %b %d %Y")


class SoftwareLayout(Widget):
  def __init__(self):
    super().__init__()

    self._onroad_label = ListItem(lambda: tr("Updates are only downloaded while the car is off."), action_item=None)
    self._version_item = text_item(lambda: tr("Current Version"), ui_state.software_params.updater_current_description)
    self._download_btn = button_item(lambda: tr("Download"), lambda: tr("CHECK"), callback=self._on_download_update)

    # Install button is initially hidden
    self._install_btn = button_item(lambda: tr("Install Update"), lambda: tr("INSTALL"), callback=self._on_install_update)
    self._install_btn.set_visible(False)

    # Track waiting-for-updater transition to avoid brief re-enable while still idle
    self._waiting_for_updater = False
    self._waiting_start_ts: float = 0.0
    self._waiting_state: str = ""
    self._updater_timed_out = False
    self._software_params_active = False

    # Branch switcher
    self._branch_btn = button_item(lambda: tr("Target Branch"), lambda: tr("SELECT"), callback=self._on_select_branch)
    self._branch_btn.set_visible(not ui_state.params.get_bool("IsTestedBranch"))
    self._branch_btn.action_item.set_value(ui_state.software_params.updater_target_branch)
    self._branch_dialog: MultiOptionDialog | None = None

    self._uninstall_btn = button_item(lambda: tr("Uninstall"), lambda: tr("UNINSTALL"), callback=self._on_uninstall, enabled=ui_state.is_offroad)

    self._scroller = Scroller([
      self._onroad_label,
      self._version_item,
      self._download_btn,
      self._install_btn,
      self._branch_btn,
      self._uninstall_btn,
    ], line_separator=True, spacing=0)

  def show_event(self):
    super().show_event()
    self._updater_timed_out = False
    self._scroller.show_event()
    if not self._software_params_active:
      self._software_params_active = True
      ui_state.enable_software_params_refresh()
    else:
      ui_state.request_software_params_refresh()

  def hide_event(self):
    super().hide_event()
    self._scroller.hide_event()
    if self._software_params_active:
      self._software_params_active = False
      ui_state.disable_software_params_refresh()

  def _render(self, rect):
    self._scroller.render(rect)

  def _update_state(self):
    snapshot = ui_state.software_params

    # Show/hide onroad warning
    self._onroad_label.set_visible(ui_state.is_onroad())

    # Update current version and release notes
    self._version_item.action_item.set_text(snapshot.updater_current_description)
    self._version_item.set_description(snapshot.updater_current_release_notes)

    # Update download button visibility and state
    self._download_btn.set_visible(ui_state.is_offroad())

    updater_state = snapshot.updater_state or "idle"
    failed_count = snapshot.update_failed_count
    fetch_available = snapshot.updater_fetch_available
    update_available = snapshot.update_available

    if updater_state != "idle":
      # Updater responded
      self._waiting_for_updater = False
      self._updater_timed_out = False
      self._download_btn.action_item.set_enabled(False)
      # Use the mapping, with a fallback to the original state string
      display_text = tr(STATE_TO_DISPLAY_TEXT[updater_state]) if updater_state in STATE_TO_DISPLAY_TEXT else updater_state
      self._download_btn.action_item.set_value(display_text)
    else:
      # If we've been waiting too long without a state change, reset state and report timeout
      if self._waiting_for_updater and (time.monotonic() - self._waiting_start_ts > UPDATED_TIMEOUT):
        self._waiting_for_updater = False
        self._updater_timed_out = True

      if self._waiting_for_updater:
        display_text = tr(STATE_TO_DISPLAY_TEXT[self._waiting_state]) if self._waiting_state in STATE_TO_DISPLAY_TEXT else tr("checking...")
        self._download_btn.action_item.set_value(display_text)
      elif self._updater_timed_out:
        self._download_btn.action_item.set_value(tr("updater failed to respond"))
        self._download_btn.action_item.set_text(tr("DOWNLOAD") if fetch_available else tr("CHECK"))
      elif failed_count > 0:
        error_text = classify_update_exception(snapshot.last_update_exception) or tr("failed to check for update")
        self._download_btn.action_item.set_value(error_text)
        self._download_btn.action_item.set_text(tr("CHECK"))
      elif fetch_available:
        self._download_btn.action_item.set_value(tr("update available"))
        self._download_btn.action_item.set_text(tr("DOWNLOAD"))
      else:
        last_update = snapshot.last_update_time
        if last_update:
          formatted = time_ago(last_update)
          self._download_btn.action_item.set_value(tr("up to date, last checked {}").format(formatted))
        else:
          self._download_btn.action_item.set_value(tr("up to date, last checked never"))
        self._download_btn.action_item.set_text(tr("CHECK"))

      # Only enable if we're not waiting for updater to flip out of idle
      self._download_btn.action_item.set_enabled(not self._waiting_for_updater)

    # Update target branch button value
    self._branch_btn.action_item.set_value(snapshot.updater_target_branch)

    # Update install button
    self._install_btn.set_visible(ui_state.is_offroad() and update_available)
    if update_available:
      self._install_btn.action_item.set_text(tr("INSTALL"))
      self._install_btn.action_item.set_value(snapshot.updater_new_description)
      self._install_btn.set_description(snapshot.updater_new_release_notes)
      # Enable install button for testing (like Qt showEvent)
      self._install_btn.action_item.set_enabled(True)
    else:
      self._install_btn.set_visible(False)

  def _on_download_update(self):
    if not system_time_valid() or ui_state.sm["deviceState"].networkType == 0:
      gui_app.push_widget(alert_dialog(tr("Please connect to Wi-Fi to update.")))
      return

    # Check if we should start checking or start downloading
    self._download_btn.action_item.set_enabled(False)
    self._updater_timed_out = False
    self._waiting_for_updater = True
    self._waiting_start_ts = time.monotonic()
    if self._download_btn.action_item.text == tr("CHECK"):
      # Start checking for updates
      self._waiting_state = "checking..."
      self._download_btn.action_item.set_value(tr(STATE_TO_DISPLAY_TEXT["checking..."]))
      subprocess.run("pkill -SIGUSR1 -f openpilot.system.updated.updated", shell=True)
    else:
      # Start downloading
      self._waiting_state = "downloading..."
      self._download_btn.action_item.set_value(tr(STATE_TO_DISPLAY_TEXT["downloading..."]))
      subprocess.run("pkill -SIGHUP -f openpilot.system.updated.updated", shell=True)

  def _on_uninstall(self):
    if ui_state.engaged:
      gui_app.push_widget(alert_dialog(tr("Disengage to {}").format(tr("Uninstall"))))
      return

    def handle_uninstall_confirmation(result: DialogResult):
      if not ui_state.engaged and result == DialogResult.CONFIRM:
        ui_state.params.put_bool("DoUninstall", True, block=True)

    dialog = ConfirmDialog(tr("Are you sure you want to uninstall?"), tr("Uninstall"), callback=handle_uninstall_confirmation)
    gui_app.push_widget(dialog)

  def _on_install_update(self):
    # Trigger reboot to install update
    self._install_btn.action_item.set_enabled(False)
    ui_state.params.put_bool("DoReboot", True, block=True)

  def _on_select_branch(self):
    # Get available branches and order
    current_git_branch = ui_state.params.get("GitBranch") or ""
    branches_str = ui_state.params.get("UpdaterAvailableBranches") or ""
    branches = [b for b in branches_str.split(",") if b]
    if not branches:
      gui_app.push_widget(alert_dialog(tr("Failed to get available branches. Ensure you're connected to the internet and try again.")))
      return

    for b in [current_git_branch, "devel-staging", "devel", "nightly", "nightly-dev", "master"]:
      if b in branches:
        branches.remove(b)
        branches.insert(0, b)

    current_target = ui_state.params.get("UpdaterTargetBranch") or ""

    def handle_selection(result: DialogResult):
      # Confirmed selection
      if result == DialogResult.CONFIRM and self._branch_dialog is not None and self._branch_dialog.selection:
        selection = self._branch_dialog.selection
        ui_state.params.put("UpdaterTargetBranch", selection, block=True)
        ui_state.request_software_params_refresh(updater_target_branch=selection)
        self._branch_btn.action_item.set_value(selection)
        self._download_btn.action_item.set_enabled(False)
        self._updater_timed_out = False
        self._waiting_for_updater = True
        self._waiting_start_ts = time.monotonic()
        self._waiting_state = "checking..."
        self._download_btn.action_item.set_value(tr(STATE_TO_DISPLAY_TEXT["checking..."]))
        subprocess.run("pkill -SIGUSR1 -f openpilot.system.updated.updated", shell=True)
      self._branch_dialog = None

    self._branch_dialog = MultiOptionDialog(tr("Select a branch"), branches, current_target, callback=handle_selection)
    gui_app.push_widget(self._branch_dialog)
