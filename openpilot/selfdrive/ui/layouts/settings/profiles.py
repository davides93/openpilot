from __future__ import annotations

from collections.abc import Callable
import raylib_nb as rl

from openpilot.selfdrive.ui.lib.driver_profiles import (
  DriverProfile,
  DriverProfileManager,
  MAX_PROFILES,
  MAX_PROFILE_NAME_LENGTH,
  format_profile_summary,
)
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, TextAlignmentVertical, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import DialogResult, Widget
from openpilot.system.ui.widgets.button import Button, ButtonStyle
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog, alert_dialog
from openpilot.system.ui.widgets.keyboard import Keyboard
from openpilot.system.ui.widgets.label import gui_label
from openpilot.system.ui.widgets.scroller_tici import Scroller

HEADER_HEIGHT = 96
SUBTITLE_HEIGHT = 64
DIVIDER_GAP = 16
ROW_HEIGHT = 175
ACTION_BTN_HEIGHT = 86
ACTION_GAP = 16
ACTIVE_BADGE_WIDTH = 155
ACTIVE_BADGE_HEIGHT = 76
ACTIVE_BADGE_COLOR = rl.Color(70, 91, 234, 255)
DIVIDER_COLOR = rl.Color(72, 72, 72, 255)
SUBTITLE_COLOR = rl.Color(170, 170, 170, 255)


class ProfileRowItem(Widget):
  def __init__(
    self,
    profile: DriverProfile,
    *,
    is_active: bool,
    can_delete: bool,
    on_switch: Callable[[str], None],
    on_rename: Callable[[str], None],
    on_reset: Callable[[str], None],
    on_delete: Callable[[str], None],
  ):
    super().__init__()
    self.profile = profile
    self.is_active = is_active
    self.can_delete = can_delete
    self.set_rect(rl.Rectangle(0, 0, 0, ROW_HEIGHT))

    self._rename_btn = Button(
      lambda: tr("Rename"),
      click_callback=lambda: on_rename(self.profile.name),
      font_size=36,
      button_style=ButtonStyle.LIST_ACTION,
      border_radius=18,
      text_padding=10,
    )
    self._reset_btn = Button(
      lambda: tr("Reset"),
      click_callback=lambda: on_reset(self.profile.name),
      font_size=36,
      button_style=ButtonStyle.LIST_ACTION,
      border_radius=18,
      text_padding=10,
    )
    self._switch_btn = Button(
      lambda: tr("Switch"),
      click_callback=lambda: on_switch(self.profile.name),
      font_size=38,
      button_style=ButtonStyle.LIST_ACTION,
      border_radius=18,
      text_padding=10,
    )
    self._delete_btn = Button(
      lambda: tr("Delete"),
      click_callback=lambda: on_delete(self.profile.name),
      font_size=36,
      button_style=ButtonStyle.DANGER,
      border_radius=18,
      text_padding=10,
    )

  def set_parent_rect(self, parent_rect: rl.Rectangle) -> None:
    super().set_parent_rect(parent_rect)
    self._rect.width = parent_rect.width

  def set_touch_valid_callback(self, touch_callback: Callable[[], bool]) -> None:
    super().set_touch_valid_callback(touch_callback)
    for btn in (self._rename_btn, self._reset_btn, self._switch_btn, self._delete_btn):
      btn.set_touch_valid_callback(touch_callback)

  def _render(self, rect: rl.Rectangle) -> None:
    offroad = ui_state.is_offroad()
    btn_y = rect.y + (rect.height - ACTION_BTN_HEIGHT) / 2

    if self.is_active:
      rename_w = 170
      reset_w = 145
      right_total_w = rename_w + reset_w + ACTIVE_BADGE_WIDTH + ACTION_GAP * 2
      x = rect.x + rect.width - right_total_w

      self._rename_btn.set_enabled(offroad)
      self._rename_btn.render(rl.Rectangle(x, btn_y, rename_w, ACTION_BTN_HEIGHT))
      x += rename_w + ACTION_GAP

      self._reset_btn.set_enabled(offroad)
      self._reset_btn.render(rl.Rectangle(x, btn_y, reset_w, ACTION_BTN_HEIGHT))
      x += reset_w + ACTION_GAP

      badge_rect = rl.Rectangle(x, rect.y + (rect.height - ACTIVE_BADGE_HEIGHT) / 2, ACTIVE_BADGE_WIDTH, ACTIVE_BADGE_HEIGHT)
      rl.draw_rectangle_rounded(badge_rect, 1.0, 20, ACTIVE_BADGE_COLOR)
      gui_label(
        badge_rect,
        tr("Active"),
        font_size=36,
        color=rl.WHITE,
        font_weight=FontWeight.MEDIUM,
        alignment=TextAlignment.CENTER,
        alignment_vertical=TextAlignmentVertical.MIDDLE,
      )
    else:
      switch_w = 200
      delete_w = 175
      right_total_w = switch_w + delete_w + ACTION_GAP
      x = rect.x + rect.width - right_total_w

      self._switch_btn.set_enabled(offroad)
      self._switch_btn.render(rl.Rectangle(x, btn_y, switch_w, ACTION_BTN_HEIGHT))
      x += switch_w + ACTION_GAP

      self._delete_btn.set_enabled(offroad and self.can_delete)
      self._delete_btn.render(rl.Rectangle(x, btn_y, delete_w, ACTION_BTN_HEIGHT))

    text_w = max(0.0, rect.width - right_total_w - 30)
    name_rect = rl.Rectangle(rect.x, rect.y + 32, text_w, 56)
    summary_rect = rl.Rectangle(rect.x, rect.y + 96, text_w, 46)

    gui_label(
      name_rect,
      self.profile.name,
      font_size=48,
      color=rl.WHITE,
      font_weight=FontWeight.MEDIUM,
      alignment=TextAlignment.LEFT,
      alignment_vertical=TextAlignmentVertical.MIDDLE,
      elide_right=True,
    )
    gui_label(
      summary_rect,
      format_profile_summary(self.profile.settings),
      font_size=33,
      color=SUBTITLE_COLOR,
      font_weight=FontWeight.NORMAL,
      alignment=TextAlignment.LEFT,
      alignment_vertical=TextAlignmentVertical.MIDDLE,
      elide_right=True,
    )


class ProfilesLayout(Widget):
  def __init__(self, manager: DriverProfileManager | None = None):
    super().__init__()
    self._manager = manager or DriverProfileManager()
    self._profiles: list[DriverProfile] = []
    self._active_name: str = ""
    self._keyboard: Keyboard | None = None

    self._new_profile_btn = Button(
      lambda: f"+ {tr('New Profile')}",
      click_callback=self._on_new_profile_clicked,
      font_size=40,
      button_style=ButtonStyle.PRIMARY,
      border_radius=20,
    )
    self._scroller = Scroller([], line_separator=True, spacing=0)

    self._refresh()
    ui_state.add_offroad_transition_callback(self._refresh)

  def show_event(self) -> None:
    super().show_event()
    self._manager.sync_active_profile()
    self._refresh()
    self._scroller.show_event()

  def _refresh(self) -> None:
    self._profiles, self._active_name = self._manager.ensure_initialized()
    can_delete = len(self._profiles) > 1
    rows: list[Widget] = [
      ProfileRowItem(
        profile,
        is_active=(profile.name == self._active_name),
        can_delete=can_delete,
        on_switch=self._on_switch_profile,
        on_rename=self._on_rename_profile,
        on_reset=self._on_reset_profile,
        on_delete=self._on_delete_profile,
      )
      for profile in self._profiles
    ]
    self._scroller = Scroller(rows, line_separator=True, spacing=0)

  def _ensure_keyboard(self) -> Keyboard:
    if self._keyboard is None:
      self._keyboard = Keyboard(max_text_size=MAX_PROFILE_NAME_LENGTH, min_text_size=1)
    return self._keyboard

  def _on_new_profile_clicked(self) -> None:
    if not ui_state.is_offroad() or len(self._profiles) >= MAX_PROFILES:
      return

    keyboard = self._ensure_keyboard()
    keyboard.reset(min_text_size=1)
    keyboard.set_title(tr("New Profile"), tr("Enter a driver profile name"))

    def handle_result(result: DialogResult) -> None:
      if result != DialogResult.CONFIRM:
        return
      if not ui_state.is_offroad():
        gui_app.push_widget(alert_dialog(tr("Profile changes are unavailable while driving.")))
        return
      try:
        self._manager.create_profile(keyboard.text, activate=True)
        self._refresh()
      except (ValueError, RuntimeError) as err:
        gui_app.push_widget(alert_dialog(str(err)))

    keyboard.set_callback(handle_result)
    gui_app.push_widget(keyboard)

  def _on_switch_profile(self, name: str) -> None:
    if not ui_state.is_offroad():
      return
    try:
      self._manager.switch_profile(name)
      self._refresh()
    except (ValueError, RuntimeError) as err:
      gui_app.push_widget(alert_dialog(str(err)))

  def _on_rename_profile(self, old_name: str) -> None:
    if not ui_state.is_offroad():
      return

    keyboard = self._ensure_keyboard()
    keyboard.reset(min_text_size=1)
    keyboard.set_title(tr("Rename Profile"), tr("Enter a new name for '{}'").format(old_name))
    keyboard.set_text(old_name)

    def handle_result(result: DialogResult) -> None:
      if result != DialogResult.CONFIRM:
        return
      if not ui_state.is_offroad():
        gui_app.push_widget(alert_dialog(tr("Profile changes are unavailable while driving.")))
        return
      try:
        self._manager.rename_profile(old_name, keyboard.text)
        self._refresh()
      except (ValueError, RuntimeError) as err:
        gui_app.push_widget(alert_dialog(str(err)))

    keyboard.set_callback(handle_result)
    gui_app.push_widget(keyboard)

  def _on_reset_profile(self, name: str) -> None:
    if not ui_state.is_offroad():
      return

    def handle_confirm(result: DialogResult) -> None:
      if result != DialogResult.CONFIRM or not ui_state.is_offroad():
        return
      try:
        self._manager.reset_profile(name)
        self._refresh()
      except (ValueError, RuntimeError) as err:
        gui_app.push_widget(alert_dialog(str(err)))

    dialog = ConfirmDialog(
      tr("Reset profile '{}' to default settings?").format(name),
      tr("Reset"),
      callback=handle_confirm,
    )
    gui_app.push_widget(dialog)

  def _on_delete_profile(self, name: str) -> None:
    if not ui_state.is_offroad() or len(self._profiles) <= 1:
      return

    def handle_confirm(result: DialogResult) -> None:
      if result != DialogResult.CONFIRM or not ui_state.is_offroad():
        return
      try:
        self._manager.delete_profile(name)
        self._refresh()
      except (ValueError, RuntimeError) as err:
        gui_app.push_widget(alert_dialog(str(err)))

    dialog = ConfirmDialog(
      tr("Delete profile '{}'?").format(name),
      tr("Delete"),
      callback=handle_confirm,
    )
    gui_app.push_widget(dialog)

  def _render(self, rect: rl.Rectangle) -> None:
    offroad = ui_state.is_offroad()
    new_btn_w = 340
    header_rect = rl.Rectangle(rect.x, rect.y + 10, rect.width - new_btn_w - 24, HEADER_HEIGHT)
    gui_label(
      header_rect,
      tr("Driver Profiles"),
      font_size=64,
      color=rl.WHITE,
      font_weight=FontWeight.BOLD,
      alignment=TextAlignment.LEFT,
      alignment_vertical=TextAlignmentVertical.MIDDLE,
      elide_right=True,
    )

    new_btn_rect = rl.Rectangle(rect.x + rect.width - new_btn_w, rect.y + 15, new_btn_w, ACTION_BTN_HEIGHT)
    self._new_profile_btn.set_enabled(offroad and len(self._profiles) < MAX_PROFILES)
    self._new_profile_btn.render(new_btn_rect)

    subtitle = (
      tr("Switch profiles while parked. Changes save automatically to the active profile.")
      if offroad
      else tr("Profile changes are unavailable while driving.")
    )
    subtitle_rect = rl.Rectangle(rect.x, rect.y + 10 + HEADER_HEIGHT, rect.width, SUBTITLE_HEIGHT)
    gui_label(
      subtitle_rect,
      subtitle,
      font_size=36,
      color=SUBTITLE_COLOR,
      font_weight=FontWeight.NORMAL,
      alignment=TextAlignment.LEFT,
      alignment_vertical=TextAlignmentVertical.MIDDLE,
      elide_right=True,
    )

    divider_y = subtitle_rect.y + subtitle_rect.height + DIVIDER_GAP / 2
    rl.draw_line_ex(
      rl.Vector2(rect.x, divider_y),
      rl.Vector2(rect.x + rect.width, divider_y),
      2.0,
      DIVIDER_COLOR,
    )

    list_y = divider_y + DIVIDER_GAP / 2
    list_rect = rl.Rectangle(rect.x, list_y, rect.width, max(0.0, rect.y + rect.height - list_y))
    self._scroller.render(list_rect)
