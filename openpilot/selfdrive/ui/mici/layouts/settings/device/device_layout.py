import os
import raylib_nb as rl
from collections.abc import Callable

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.settings_backup import format_backup_timestamp, is_backup_unreadable, read_backup_metadata
from openpilot.selfdrive.ui.lib.pairing import check_pairing_readiness
from openpilot.selfdrive.ui.lib.vehicle_diagnostics import RecognitionStatus, get_vehicle_recognition_summary
from openpilot.selfdrive.ui.mici.layouts.settings.device.prime import PrimeScroller
from openpilot.selfdrive.ui.mici.layouts.settings.device.settings_backup import SettingsBackupScroller
from openpilot.selfdrive.ui.mici.layouts.settings.device.usb_export import UsbExportScroller
from openpilot.selfdrive.ui.mici.layouts.settings.device.vehicle_diagnostics import VehicleDiagnosticsMici
from openpilot.system.ui.widgets.scroller import NavRawScrollPanel, NavScroller
from openpilot.selfdrive.ui.mici.widgets.info import InfoLayoutMici
from openpilot.selfdrive.ui.mici.widgets.trip_summary import TripSummaryCardMici
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigCircleButton, BigMultiParamToggle, BigToggle, BigParamControl
from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialog, BigConfirmationDialog
from openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog import CabinCameraDialog
from openpilot.selfdrive.ui.mici.layouts.onboarding import TrainingGuide, TermsPage
from openpilot.selfdrive.ui.layouts.settings.common import restart_needed_callback
from openpilot.system.ui.lib.application import gui_app, MousePos
from openpilot.system.ui.lib.multilang import tr
from openpilot.selfdrive.ui.ui_state import DisplayBrightnessMode, device, ui_state
from openpilot.system.ui.widgets.html_render import ElementType, HtmlRenderer


class ReviewTermsPage(TermsPage, NavScroller):
  """TermsPage with NavWidget swipe-to-dismiss for reviewing in device settings."""
  def __init__(self):
    super().__init__(on_accept=self.dismiss, on_decline=self.dismiss)
    self._terms_header.set_visible(False)
    self._must_accept_card.set_visible(False)
    self._accept_button.set_visible(False)
    self._decline_button.set_visible(False)


class ReviewTrainingGuide(TrainingGuide):
  def show_event(self):
    super().show_event()
    device.set_override_interactive_timeout(300)

  def hide_event(self):
    super().hide_event()
    device.set_override_interactive_timeout(None)
    ui_state.params.put_bool("IsDriverViewEnabled", False)


class MiciFccModal(NavRawScrollPanel):
  def __init__(self, file_path: str | None = None, text: str | None = None):
    super().__init__()
    self._content = HtmlRenderer(file_path=file_path, text=text, text_size={ElementType.P: 24})
    self._fcc_logo = gui_app.texture("icons_mici/settings/device/fcc_logo.png", 76, 64)

  def _render(self, rect: rl.Rectangle):
    content_height = self._content.get_total_height(int(rect.width))
    content_height += self._fcc_logo.height + 20

    scroll_content_rect = rl.Rectangle(rect.x, rect.y, rect.width, content_height)
    scroll_offset = round(self._scroll_panel.update(rect, scroll_content_rect.height))

    fcc_pos = rl.Vector2(rect.x + 20, rect.y + 20 + scroll_offset)

    scroll_content_rect.y += scroll_offset + self._fcc_logo.height + 20
    rl.begin_scissor_mode(int(rect.x), int(rect.y), int(rect.width), int(rect.height))
    try:
      self._content.render(scroll_content_rect)
      rl.draw_texture_ex(self._fcc_logo, fcc_pos, 0.0, 1.0, rl.WHITE)
    finally:
      rl.end_scissor_mode()


class _EngagedConfirmationDialog(BigConfirmationDialog):
  def __init__(self, title: str, icon: rl.Texture, confirm_callback: Callable[[], None],
               disengage_text: str, exit_on_confirm: bool = True, red: bool = False):
    super().__init__(title, icon, confirm_callback, exit_on_confirm=exit_on_confirm, red=red)
    self._disengage_text = disengage_text
    self._engaged_dismissed = False

  def dismiss_with_disengage_alert(self):
    if self._engaged_dismissed:
      return
    self._engaged_dismissed = True
    if self.is_dismissing:
      gui_app.push_widget(BigDialog("", self._disengage_text))
    else:
      self.dismiss(lambda: gui_app.push_widget(BigDialog("", self._disengage_text)))

  def _update_state(self):
    super()._update_state()
    if ui_state.engaged and not self._engaged_dismissed and not self.is_dismissing:
      self.dismiss_with_disengage_alert()


def _engaged_confirmation_click(callback: Callable, action_text: str, icon: rl.Texture, exit_on_confirm: bool = True, red: bool = False):
  disengage_text = tr("Disengage to {}").format(action_text)
  if not ui_state.engaged:
    dlg: _EngagedConfirmationDialog

    def confirm_callback():
      # Check engaged again in case it changed while the dialog was open
      if not ui_state.engaged:
        callback()
      else:
        dlg.dismiss_with_disengage_alert()

    dlg = _EngagedConfirmationDialog(
      tr("slide to\n{}").format(action_text.lower()), icon, confirm_callback,
      disengage_text, exit_on_confirm=exit_on_confirm, red=red,
    )
    gui_app.push_widget(dlg)
  else:
    gui_app.push_widget(BigDialog("", disengage_text))


class EngagedConfirmationCircleButton(BigCircleButton):
  def __init__(self, title: str, icon: rl.Texture, callback: Callable[[], None], exit_on_confirm: bool = True,
               red: bool = False, icon_offset: tuple[int, int] = (0, 0), *, description: str = ""):
    super().__init__(icon, red, icon_offset, description=description, title=title)
    self.set_click_callback(lambda: _engaged_confirmation_click(callback, title, icon, exit_on_confirm=exit_on_confirm, red=red))


class EngagedConfirmationButton(BigButton):
  def __init__(self, text: str, action_text: str, icon: rl.Texture, callback: Callable[[], None],
               exit_on_confirm: bool = True, red: bool = False, *, description: str = "",
               description_icon: rl.Texture | None = None):
    super().__init__(text, "", icon, description=description, description_icon=description_icon)
    self.set_click_callback(lambda: _engaged_confirmation_click(callback, action_text, icon, exit_on_confirm=exit_on_confirm, red=red))


class DeviceInfoLayoutMici(InfoLayoutMici):
  def __init__(self):
    self._params = Params()
    super().__init__(tr("device ID"), "", tr("serial"), "", width=380)
    self._refresh()

  def show_event(self):
    super().show_event()
    self._refresh()

  def _update_state(self):
    super()._update_state()
    self._refresh()

  def _refresh(self):
    self.title1.set_text(tr("device ID"))
    self.title2.set_text(tr("serial"))
    self.subtext1.set_text(self._params.get("DongleId") or tr("N/A"))
    self.subtext2.set_text(self._params.get("HardwareSerial") or tr("N/A"))


class PairBigButton(BigButton):
  def __init__(self):
    self._commacare_badge = gui_app.texture("icons_mici/settings/device/commacare.png", 27, 32)
    self._show_commacare = False
    self._comma_icon = gui_app.texture("icons_mici/settings/comma_icon.png", 33, 60)
    self._provider_icons = {provider: gui_app.texture(f"icons_mici/settings/device/paired_{provider}.png", 64, 64)
                           for provider in ("github", "google", "apple")}
    super().__init__(tr("pair to connect"), "connect.comma.ai", self._comma_icon)

  def _update_state(self):
    super()._update_state()

    self._show_commacare = (ui_state.prime_state.is_paired() and ui_state.prime_state.is_prime()
                            and ui_state.prime_state.has_commacare())
    if ui_state.prime_state.is_paired():
      self.set_icon(self._provider_icons.get(ui_state.prime_state.get_pairing_provider(), self._comma_icon))
      self.set_text(tr("paired"))
      if ui_state.prime_state.is_prime():
        self.set_value("prime" if ui_state.prime_state.is_full_prime() else "prime lite")
      else:
        self.set_value(tr("claim prime trial") if ui_state.prime_state.can_claim_prime_trial() else tr("upgrade to prime"))
    else:
      self.set_icon(self._comma_icon)
      self.set_text(tr("pair to connect"))
      self.set_value("connect.comma.ai")

  def _draw_subtitle(self, rect: rl.Rectangle):
    if self._show_commacare:
      y = rect.y + rect.height - self._commacare_badge.height
      rl.draw_texture_v(self._commacare_badge, rl.Vector2(rect.x, y), rl.WHITE)
      offset = self._commacare_badge.width + 14
      rect = rl.Rectangle(rect.x + offset, rect.y, rect.width - offset, rect.height)
    super()._draw_subtitle(rect)

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)

    dlg: BigDialog | PrimeScroller
    readiness = check_pairing_readiness(ui_state.params)
    if not readiness.ready:
      dlg = BigDialog("", readiness.message)
    else:
      dlg = PrimeScroller()
    gui_app.push_widget(dlg)


class VehicleDiagnosticsBigButton(BigButton):
  def __init__(self):
    super().__init__(
      tr("vehicle\ndiagnostics"),
      "",
      gui_app.texture("icons_mici/settings/device/info.png", 64, 64),
      description=tr("Inspect vehicle recognition status, harness connection, detected ECUs, and comma support QR code."),
    )
    self.set_click_callback(lambda: gui_app.push_widget(VehicleDiagnosticsMici()))
    self.set_enabled(lambda: ui_state.is_offroad())

  def _update_state(self):
    super()._update_state()
    summary = get_vehicle_recognition_summary(ui_state)
    if summary.status == RecognitionStatus.RECOGNIZED:
      self.set_value(summary.car_fingerprint or summary.brand or tr("recognized"))
    elif summary.status == RecognitionStatus.UNRECOGNIZED:
      self.set_value(tr("unrecognized"))
    else:
      self.set_value(tr("waiting for vehicle"))


class SettingsBackupBigButton(BigButton):
  def __init__(self):
    super().__init__(
      tr("settings\nbackup"),
      "",
      gui_app.texture("icons_mici/settings/device/up_to_date.png", 64, 64),
      description=tr("Back up or restore preferences to persistent storage. (vehicle must be off)"),
    )
    self.set_enabled(lambda: ui_state.is_offroad())
    self.set_click_callback(lambda: gui_app.push_widget(SettingsBackupScroller(on_change=self.refresh_summary)))
    self.refresh_summary()

  def refresh_summary(self):
    metadata = read_backup_metadata()
    if metadata is None:
      self.set_value(tr("Backup unreadable") if is_backup_unreadable() else tr("No backup"))
    else:
      self.set_value(format_backup_timestamp(metadata.created_at))


class DeviceLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()

    self._fcc_dialog: MiciFccModal | None = None
    self._pairing_button = PairBigButton()
    self._vehicle_diagnostics_btn = VehicleDiagnosticsBigButton()
    self._settings_backup_btn = SettingsBackupBigButton()
    self._pending_pairing_grow_animation = False

    def power_off_callback():
      ui_state.params.put_bool("DoShutdown", True, block=True)

    def reboot_callback():
      ui_state.params.put_bool("DoReboot", True, block=True)

    def reset_calibration_callback():
      params = ui_state.params
      params.remove("CalibrationParams")
      params.remove("LiveTorqueParameters")
      params.remove("LiveParametersV2")
      params.remove("LiveDelay")
      params.put_bool("OnroadCycleRequested", True, block=True)

    reset_calibration_btn = EngagedConfirmationButton(
      tr("reset calibration"), tr("reset"), gui_app.texture("icons_mici/settings/device/lkas.png", 122, 64),
      reset_calibration_callback,
      description=tr("Mount the device within 4° left or right and 5° up or 9° down. openpilot calibrates continuously; resetting is rarely needed. Resetting clears learned calibration."),  # noqa: E501
    )

    reboot_btn = EngagedConfirmationCircleButton(tr("reboot"), gui_app.texture("icons_mici/settings/device/reboot.png", 64, 70),
                                                 reboot_callback, exit_on_confirm=False)

    self._power_off_btn = EngagedConfirmationCircleButton(tr("power off"), gui_app.texture("icons_mici/settings/device/power.png", 64, 66),
                                                          power_off_callback, exit_on_confirm=False, red=True)
    self._power_off_btn.set_visible(lambda: not ui_state.ignition)

    self._brightness_options = [tr("auto"), tr("dim"), tr("bright")]
    self._brightness_toggle = BigMultiParamToggle(
      tr("display brightness"), "DisplayBrightnessMode", self._brightness_options,
      select_callback=self._on_brightness_select,
      description=tr("Automatically dims below 30% backlight at night. Choose Dim for dark cabins or Bright for sunny drives."),
    )
    self._metric_toggle = BigToggle(tr("use metric units"), initial_state=ui_state.params.get_bool("IsMetric"), toggle_callback=self._on_metric_toggle)
    record_front = BigParamControl(tr("record & upload cabin camera"), "RecordFront",
                                   description_icon=gui_app.texture("icons_mici/settings/device/cameras.png", 64, 64),
                                   toggle_callback=restart_needed_callback, description=tr("Upload cabin camera data to help improve driver monitoring."))
    record_front.set_enabled(False if ui_state.params.get_bool("RecordFrontLock") else (lambda: not ui_state.engaged))
    record_mic = BigParamControl(
      tr("record & upload mic audio"), "RecordAudio", description_icon=gui_app.texture("icons_mici/microphone.png", 64, 64),
      toggle_callback=restart_needed_callback,
      description="\n".join([
        tr("Record microphone audio while driving."),
        tr("Audio is included in dashcam videos in comma connect."),
      ]),
    )
    record_mic.set_enabled(lambda: not ui_state.engaged)
    self._param_toggles = (("RecordFront", record_front), ("RecordAudio", record_mic))

    regulatory_btn = BigButton(tr("regulatory info"), "", gui_app.texture("icons_mici/settings/device/info.png", 64, 64))
    regulatory_btn.set_click_callback(self._on_regulatory)

    cabin_cam_btn = BigButton(tr("driver\ncamera preview"), "", gui_app.texture("icons_mici/settings/device/cameras.png", 64, 64),
                              description=tr("Preview the cabin camera to check driver monitoring visibility. The vehicle must be off."))
    cabin_cam_btn.set_click_callback(lambda: gui_app.push_widget(CabinCameraDialog()))
    cabin_cam_btn.set_enabled(lambda: ui_state.is_offroad())

    usb_export_btn = BigButton(tr("usb export\nmode"), "", gui_app.texture("icons_mici/settings/device/info.png", 64, 64),
                               description=tr("Access recorded dashcam footage over USB-C as a read-only drive. The vehicle must be off."))
    usb_export_btn.set_click_callback(lambda: gui_app.push_widget(UsbExportScroller()))
    usb_export_btn.set_enabled(lambda: ui_state.is_offroad())

    review_training_guide_btn = BigButton(tr("review\ntraining guide"), "", gui_app.texture("icons_mici/settings/device/info.png", 64, 64))
    review_training_guide_btn.set_click_callback(lambda: gui_app.push_widget(
      ReviewTrainingGuide(completed_callback=lambda: gui_app.pop_widgets_to(self, self._update_toggles))))
    review_training_guide_btn.set_enabled(lambda: ui_state.is_offroad())

    terms_btn = BigButton(tr("terms &\nconditions"), "", gui_app.texture("icons_mici/settings/device/info.png", 64, 64))
    terms_btn.set_click_callback(lambda: gui_app.push_widget(ReviewTermsPage()))

    self._scroller.add_widgets([
      DeviceInfoLayoutMici(),
      TripSummaryCardMici(),
      self._pairing_button,
      self._brightness_toggle,
      self._vehicle_diagnostics_btn,
      self._metric_toggle,
      record_front,
      record_mic,
      review_training_guide_btn,
      cabin_cam_btn,
      usb_export_btn,
      self._settings_backup_btn,
      terms_btn,
      regulatory_btn,
      reset_calibration_btn,
      reboot_btn,
      self._power_off_btn,
    ])

    ui_state.add_engaged_transition_callback(self._update_toggles)

  def _on_brightness_select(self, value: str):
    if value in self._brightness_options:
      ui_state.set_display_brightness_mode(DisplayBrightnessMode(self._brightness_options.index(value)))

  def _on_metric_toggle(self, state: bool):
    ui_state.params.put_bool("IsMetric", state, block=True)
    ui_state.update_params()

  def _update_toggles(self):
    # mirror external param changes
    self._brightness_toggle.refresh()
    self._metric_toggle.set_checked(ui_state.params.get_bool("IsMetric"))
    for key, item in self._param_toggles:
      item.set_checked(ui_state.params.get_bool(key))

  def _update_state(self):
    super()._update_state()
    if self._pending_pairing_grow_animation:
      btn_right = self._pairing_button.rect.x + self._pairing_button.rect.width
      visible_right = self._rect.x + self._rect.width
      if btn_right < visible_right + 50:
        self._pending_pairing_grow_animation = False
        self._pairing_button.trigger_grow_animation()

  def show_event(self):
    super().show_event()
    self._update_toggles()
    self._settings_backup_btn.refresh_summary()
    ui_state.prime_state.start_onroad_fetch_window()
    if not ui_state.prime_state.is_paired():
      self.set_shown_callback(self._pairing_button.trigger_grow_animation)

  def hide_event(self):
    super().hide_event()
    self.set_shown_callback(None)
    self._pending_pairing_grow_animation = False

  def scroll_to_pairing(self):
    self._scroller._layout()
    offset = (self._pairing_button.rect.x + self._pairing_button.rect.width / 2) - (self._rect.x + self._rect.width / 2)
    self._scroller.scroll_to(offset, smooth=True, block_interrupt=True, block_widget_interaction=True)
    self._pending_pairing_grow_animation = True

  def _on_regulatory(self):
    if not self._fcc_dialog:
      self._fcc_dialog = MiciFccModal(os.path.join(BASEDIR, "openpilot/selfdrive/assets/offroad/mici_fcc.html"))
    gui_app.push_widget(self._fcc_dialog)
