from __future__ import annotations

from collections.abc import Callable
from openpilot.selfdrive.ui.lib.driver_profiles import (
  DriverProfileManager,
  MAX_PROFILES,
  MAX_PROFILE_NAME_LENGTH,
  format_profile_summary,
)
from openpilot.selfdrive.ui.mici.widgets.button import BigButton
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog, BigDialog, BigInputDialog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets.scroller import NavScroller


def _is_valid_profile_name(manager: DriverProfileManager, text: str, *, exclude_name: str | None = None) -> bool:
  cleaned = text.strip()
  if not cleaned or len(cleaned) > MAX_PROFILE_NAME_LENGTH:
    return False
  try:
    manager.validate_profile_name(cleaned, exclude_name=exclude_name)
    return True
  except ValueError:
    return False


class ActiveProfileActionsMici(NavScroller):
  def __init__(
    self,
    manager: DriverProfileManager,
    profile_name: str,
    *,
    can_delete: bool,
    on_changed: Callable[[], None],
  ):
    super().__init__()
    self._manager = manager
    self._profile_name = profile_name
    self._on_changed = on_changed

    rename_btn = BigButton(
      tr("rename\nprofile"),
      profile_name,
      gui_app.texture("icons_mici/settings/device/info.png", 64, 64),
    )
    rename_btn.set_enabled(ui_state.is_offroad)
    rename_btn.set_click_callback(self._on_rename)

    reset_icon = gui_app.texture("icons_mici/settings/device/reboot.png", 64, 70)
    reset_btn = BigButton(
      tr("reset\nprofile"),
      tr("restore defaults"),
      reset_icon,
    )
    reset_btn.set_enabled(ui_state.is_offroad)
    reset_btn.set_click_callback(lambda: self._on_reset(reset_icon))

    widgets = [rename_btn, reset_btn]

    if can_delete:
      delete_icon = gui_app.texture("icons_mici/settings/device/power.png", 64, 66)
      delete_btn = BigButton(
        tr("delete\nprofile"),
        profile_name,
        delete_icon,
      )
      delete_btn.set_enabled(ui_state.is_offroad)
      delete_btn.set_click_callback(lambda: self._on_delete(delete_icon))
      widgets.append(delete_btn)

    self._scroller.add_widgets(widgets)

  def _on_rename(self) -> None:
    if not ui_state.is_offroad():
      gui_app.push_widget(BigDialog("", tr("Profile changes are unavailable while driving.")))
      return

    def handle_confirm(new_name: str) -> None:
      if not ui_state.is_offroad():
        gui_app.push_widget(BigDialog("", tr("Profile changes are unavailable while driving.")))
        return
      try:
        self._manager.rename_profile(self._profile_name, new_name)
        self._on_changed()
        self.dismiss()
      except (ValueError, RuntimeError) as err:
        gui_app.push_widget(BigDialog("", str(err)))

    dlg = BigInputDialog(
      tr("enter profile name"),
      default_text=self._profile_name,
      minimum_length=1,
      confirm_callback=handle_confirm,
      text_validator=lambda text: _is_valid_profile_name(self._manager, text, exclude_name=self._profile_name),
    )
    gui_app.push_widget(dlg)

  def _on_reset(self, icon) -> None:
    if not ui_state.is_offroad():
      gui_app.push_widget(BigDialog("", tr("Profile changes are unavailable while driving.")))
      return

    def confirm_reset() -> None:
      if not ui_state.is_offroad():
        return
      try:
        self._manager.reset_profile(self._profile_name)
        self._on_changed()
        self.dismiss()
      except (ValueError, RuntimeError) as err:
        gui_app.push_widget(BigDialog("", str(err)))

    gui_app.push_widget(BigConfirmationDialog(tr("slide to\nreset"), icon, confirm_reset))

  def _on_delete(self, icon) -> None:
    if not ui_state.is_offroad():
      gui_app.push_widget(BigDialog("", tr("Profile changes are unavailable while driving.")))
      return

    def confirm_delete() -> None:
      if not ui_state.is_offroad():
        return
      try:
        self._manager.delete_profile(self._profile_name)
        self._on_changed()
        self.dismiss()
      except (ValueError, RuntimeError) as err:
        gui_app.push_widget(BigDialog("", str(err)))

    gui_app.push_widget(BigConfirmationDialog(tr("slide to\ndelete"), icon, confirm_delete, red=True))


class ProfilesLayoutMici(NavScroller):
  def __init__(self, manager: DriverProfileManager | None = None):
    super().__init__()
    self._manager = manager or DriverProfileManager()
    self._rebuild_cards()

  def show_event(self) -> None:
    super().show_event()
    self._manager.sync_active_profile()
    self._rebuild_cards()

  def _rebuild_cards(self) -> None:
    profiles, active_name = self._manager.ensure_initialized()
    can_delete = len(profiles) > 1
    self._scroller._items.clear()

    cards: list[BigButton] = []
    for profile in profiles:
      is_active = profile.name == active_name
      subtitle = tr("active") if is_active else tr("tap to switch")
      card = BigButton(
        profile.name,
        subtitle,
        description=format_profile_summary(profile.settings),
      )
      card.set_enabled(ui_state.is_offroad)
      if is_active:
        card.set_click_callback(
          lambda p=profile.name, cd=can_delete: self._open_active_actions(p, cd)
        )
      else:
        card.set_click_callback(lambda p=profile.name: self._switch_profile(p))
      cards.append(card)

    new_btn = BigButton(
      tr("new profile"),
      f"{len(profiles)}/{MAX_PROFILES}",
      gui_app.texture("icons_mici/body.png", 54, 37),
    )
    new_btn.set_enabled(lambda: ui_state.is_offroad() and len(self._manager.list_profiles()) < MAX_PROFILES)
    new_btn.set_click_callback(self._on_new_profile)
    cards.append(new_btn)

    self._scroller.add_widgets(cards)

  def _open_active_actions(self, profile_name: str, can_delete: bool) -> None:
    if not ui_state.is_offroad():
      gui_app.push_widget(BigDialog("", tr("Profile changes are unavailable while driving.")))
      return
    gui_app.push_widget(
      ActiveProfileActionsMici(
        self._manager,
        profile_name,
        can_delete=can_delete,
        on_changed=self._rebuild_cards,
      )
    )

  def _switch_profile(self, name: str) -> None:
    if not ui_state.is_offroad():
      gui_app.push_widget(BigDialog("", tr("Profile changes are unavailable while driving.")))
      return
    try:
      self._manager.switch_profile(name)
      self._rebuild_cards()
    except (ValueError, RuntimeError) as err:
      gui_app.push_widget(BigDialog("", str(err)))

  def _on_new_profile(self) -> None:
    if not ui_state.is_offroad():
      gui_app.push_widget(BigDialog("", tr("Profile changes are unavailable while driving.")))
      return

    def handle_confirm(name: str) -> None:
      if not ui_state.is_offroad():
        gui_app.push_widget(BigDialog("", tr("Profile changes are unavailable while driving.")))
        return
      try:
        self._manager.create_profile(name, activate=True)
        self._rebuild_cards()
      except (ValueError, RuntimeError) as err:
        gui_app.push_widget(BigDialog("", str(err)))

    dlg = BigInputDialog(
      tr("enter profile name"),
      minimum_length=1,
      confirm_callback=handle_confirm,
      text_validator=lambda text: _is_valid_profile_name(self._manager, text),
    )
    gui_app.push_widget(dlg)


class MiciProfileSwitcherDialog(NavScroller):
  def __init__(
    self,
    manager: DriverProfileManager | None = None,
    *,
    on_switched: Callable[[], None] | None = None,
  ):
    super().__init__()
    self._manager = manager or DriverProfileManager()
    self._on_switched = on_switched

    profiles, active_name = self._manager.ensure_initialized()
    cards: list[BigButton] = []
    for profile in profiles:
      is_active = profile.name == active_name
      card = BigButton(
        profile.name,
        tr("active") if is_active else tr("tap to switch"),
        description=format_profile_summary(profile.settings),
      )
      card.set_enabled(ui_state.is_offroad)
      card.set_click_callback(lambda p=profile.name: self._select_profile(p))
      cards.append(card)
    self._scroller.add_widgets(cards)

  def _select_profile(self, name: str) -> None:
    if not ui_state.is_offroad():
      self.dismiss()
      return
    try:
      self._manager.switch_profile(name)
      if self._on_switched is not None:
        self._on_switched()
    except (ValueError, RuntimeError) as err:
      gui_app.push_widget(BigDialog("", str(err)))
      return
    self.dismiss()
