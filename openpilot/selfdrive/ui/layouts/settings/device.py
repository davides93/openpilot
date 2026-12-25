import html
import os
import math

from openpilot.cereal import messaging, log
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.settings_backup import format_backup_timestamp, is_backup_unreadable, read_backup_metadata
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.lib.vehicle_diagnostics import RecognitionStatus, get_vehicle_recognition_summary
from openpilot.selfdrive.ui.onroad.cabin_camera_dialog import CabinCameraDialog
from openpilot.selfdrive.ui.lib.pairing import check_pairing_readiness
from openpilot.selfdrive.ui.ui_state import parse_display_brightness_mode, ui_state
from openpilot.selfdrive.ui.layouts.training_guide import TrainingGuide
from openpilot.selfdrive.ui.widgets.pairing_dialog import PairingDialog
from openpilot.selfdrive.ui.widgets.prime_dialog import PrimeDialog
from openpilot.selfdrive.ui.widgets.settings_backup_dialog import SettingsBackupDialog
from openpilot.selfdrive.ui.widgets.usb_export_dialog import UsbExportDialog
from openpilot.selfdrive.ui.widgets.vehicle_diagnostics_dialog import VehicleDiagnosticsDialog
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import multilang, tr, tr_noop
from openpilot.system.ui.widgets import Widget, DialogResult
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog, alert_dialog
from openpilot.system.ui.widgets.html_render import HtmlModal
from openpilot.system.ui.widgets.list_view import text_item, button_item, dual_button_item, multiple_button_item
from openpilot.system.ui.widgets.option_dialog import MultiOptionDialog
from openpilot.system.ui.widgets.scroller_tici import Scroller

PROVIDER_NAMES = {
  "google": "Google",
  "github": "GitHub",
  "apple": "Apple",
}

# Description constants
DESCRIPTIONS = {
  'display_brightness': tr_noop("Automatically dims below 30% backlight at night. Choose Dim for dark cabins or Bright for sunny drives."),
  'pair_device': tr_noop("Pair your device with comma connect (connect.comma.ai) and claim your comma prime offer."),
  'vehicle_diagnostics': tr_noop("Inspect vehicle recognition status, harness connection, detected ECUs, and comma support QR code."),
  'cabin_camera': tr_noop("Preview the cabin camera to ensure that driver monitoring has good visibility. (vehicle must be off)"),
  'usb_export': tr_noop("Access recorded dashcam footage over USB-C as a read-only drive on Windows, macOS, or Linux. (vehicle must be off)"),
  'settings_backup': tr_noop("Back up or restore preferences to persistent storage. (vehicle must be off)"),
  'reset_calibration': tr_noop("openpilot requires the device to be mounted within 4° left or right and within 5° up or 9° down."),
  'review_guide': tr_noop("Review the rules, features, and limitations of openpilot"),
}


class DeviceLayout(Widget):
  def __init__(self):
    super().__init__()

    self._params = Params()
    self._select_language_dialog: MultiOptionDialog | None = None
    self._fcc_dialog: HtmlModal | None = None
    self._training_guide: TrainingGuide | None = None
    self._settings_backup_summary = ""
    self._refresh_settings_backup_summary()

    items = self._initialize_items()
    self._scroller = Scroller(items, line_separator=True, spacing=0)

    ui_state.add_offroad_transition_callback(self._offroad_transition)

  def _initialize_items(self):
    self._brightness_setting = multiple_button_item(
      lambda: tr("Display Brightness"),
      lambda: tr(DESCRIPTIONS['display_brightness']),
      buttons=[lambda: tr("Auto"), lambda: tr("Dim"), lambda: tr("Bright")],
      button_width=255,
      callback=self._set_display_brightness,
      selected_index=int(parse_display_brightness_mode(self._params.get("DisplayBrightnessMode", return_default=True))),
    )

    self._pair_device_btn = button_item(lambda: tr("Pair Device"), lambda: tr("PAIR"), lambda: tr(DESCRIPTIONS['pair_device']),
                                        callback=self._show_pairing)
    self._pair_device_btn.set_visible(lambda: not ui_state.prime_state.is_paired())

    self._prime_account_btn = button_item(lambda: tr("comma prime"), self._get_prime_button_text,
                                          self._get_prime_account_description,
                                          callback=lambda: gui_app.push_widget(PrimeDialog()))
    self._prime_account_btn.action_item.set_value(self._get_prime_account_summary)
    self._prime_account_btn.set_visible(ui_state.prime_state.is_paired)

    self._reset_calib_btn = button_item(lambda: tr("Reset Calibration"), lambda: tr("RESET"), lambda: tr(DESCRIPTIONS['reset_calibration']),
                                        callback=self._reset_calibration_prompt)
    self._reset_calib_btn.set_description_opened_callback(self._update_calib_description)

    self._power_off_btn = dual_button_item(lambda: tr("Reboot"), lambda: tr("Power Off"),
                                           left_callback=self._reboot_prompt, right_callback=self._power_off_prompt)

    self._vehicle_diagnostics_btn = button_item(
      lambda: tr("Vehicle Diagnostics"),
      lambda: tr("VIEW"),
      lambda: tr(DESCRIPTIONS['vehicle_diagnostics']),
      callback=lambda: gui_app.push_widget(VehicleDiagnosticsDialog()),
      enabled=ui_state.is_offroad,
    )
    self._vehicle_diagnostics_btn.action_item.set_value(self._get_vehicle_diagnostics_summary)

    self._settings_backup_btn = button_item(
      lambda: tr("Settings Backup"),
      lambda: tr("MANAGE"),
      lambda: tr(DESCRIPTIONS['settings_backup']),
      callback=self._show_settings_backup,
      enabled=ui_state.is_offroad,
    )
    self._settings_backup_btn.action_item.set_value(lambda: self._settings_backup_summary)

    items = [
      text_item(lambda: tr("Dongle ID"), lambda: self._params.get("DongleId") or tr("N/A")),
      text_item(lambda: tr("Serial"), lambda: self._params.get("HardwareSerial") or tr("N/A")),
      self._brightness_setting,
      self._pair_device_btn,
      self._prime_account_btn,
      self._vehicle_diagnostics_btn,
      button_item(lambda: tr("Cabin Camera"), lambda: tr("PREVIEW"), lambda: tr(DESCRIPTIONS['cabin_camera']),
                  callback=lambda: gui_app.push_widget(CabinCameraDialog()), enabled=ui_state.is_offroad),
      button_item(lambda: tr("USB Export Mode"), lambda: tr("OPEN"), lambda: tr(DESCRIPTIONS['usb_export']),
                  callback=lambda: gui_app.push_widget(UsbExportDialog()), enabled=ui_state.is_offroad),
      self._settings_backup_btn,
      self._reset_calib_btn,
      button_item(lambda: tr("Review Training Guide"), lambda: tr("REVIEW"), lambda: tr(DESCRIPTIONS['review_guide']),
                  self._on_review_training_guide, enabled=ui_state.is_offroad),
      button_item(lambda: tr("Regulatory"), lambda: tr("VIEW"), callback=self._on_regulatory, enabled=ui_state.is_offroad),
      button_item(lambda: tr("Change Language"), lambda: tr("CHANGE"), callback=self._show_language_dialog),
      self._power_off_btn,
    ]
    return items

  def _offroad_transition(self):
    self._power_off_btn.action_item.right_button.set_visible(ui_state.is_offroad())

  def show_event(self):
    super().show_event()
    self._scroller.show_event()
    self._refresh_settings_backup_summary()
    mode = parse_display_brightness_mode(self._params.get("DisplayBrightnessMode", return_default=True))
    self._brightness_setting.action_item.set_selected_button(int(mode))
    ui_state.prime_state.start_onroad_fetch_window()

  def _refresh_settings_backup_summary(self):
    metadata = read_backup_metadata()
    if metadata is None:
      self._settings_backup_summary = tr("Backup unreadable") if is_backup_unreadable() else tr("No backup")
    else:
      self._settings_backup_summary = format_backup_timestamp(metadata.created_at)

  def _show_settings_backup(self):
    gui_app.push_widget(SettingsBackupDialog(on_change=self._refresh_settings_backup_summary))

  def _set_display_brightness(self, button_index: int):
    mode = parse_display_brightness_mode(button_index)
    self._params.put("DisplayBrightnessMode", int(mode), block=True)
    ui_state.set_display_brightness_mode(mode)

  def _render(self, rect):
    self._scroller.render(rect)

  @staticmethod
  def _get_prime_status() -> str:
    if ui_state.prime_state.is_prime():
      return tr("prime") if ui_state.prime_state.is_full_prime() else tr("prime lite")
    return tr("not subscribed")

  @staticmethod
  def _get_prime_button_text() -> str:
    if ui_state.prime_state.is_prime():
      return tr("MANAGE")
    if ui_state.prime_state.can_claim_prime_trial():
      return tr("TRIAL")
    return tr("UPGRADE")

  @staticmethod
  def _get_vehicle_diagnostics_summary() -> str:
    summary = get_vehicle_recognition_summary(ui_state)
    if summary.status == RecognitionStatus.RECOGNIZED:
      return summary.car_fingerprint or summary.brand or tr("Recognized")
    if summary.status == RecognitionStatus.UNRECOGNIZED:
      return tr("Unrecognized")
    return tr("Waiting for vehicle")

  def _get_prime_account_summary(self) -> str:
    account = ui_state.prime_state.get_pairing_account()
    status = self._get_prime_status()
    return f"{account} • {status}"

  def _get_prime_account_description(self) -> str:
    account = html.escape(ui_state.prime_state.get_pairing_account())
    provider = ui_state.prime_state.get_pairing_provider()
    provider_display = html.escape(PROVIDER_NAMES.get(provider, provider)) if provider else tr("Unknown")
    status = self._get_prime_status()
    commacare = tr("Active") if ui_state.prime_state.has_commacare() else tr("Not active")
    return "<br>".join([
      f"{tr('Account')}: {account}",
      f"{tr('Login provider')}: {provider_display}",
      f"{tr('Subscription')}: {status}",
      f"{tr('commacare')}: {commacare}",
    ])

  def _show_pairing(self):
    readiness = check_pairing_readiness(self._params)
    if not readiness.ready:
      gui_app.push_widget(alert_dialog(readiness.message))
      return

    gui_app.push_widget(PairingDialog())

  def _show_language_dialog(self):
    def handle_language_selection(result: DialogResult):
      if result == DialogResult.CONFIRM and self._select_language_dialog:
        selected_language = multilang.languages[self._select_language_dialog.selection]
        multilang.change_language(selected_language)
        self._update_calib_description()
      self._select_language_dialog = None

    self._select_language_dialog = MultiOptionDialog(tr("Select a language"), multilang.languages, multilang.codes[multilang.language],
                                                     option_font_weight=FontWeight.UNIFONT, callback=handle_language_selection)
    gui_app.push_widget(self._select_language_dialog)

  def _reset_calibration_prompt(self):
    if ui_state.engaged:
      gui_app.push_widget(alert_dialog(tr("Disengage to Reset Calibration")))
      return

    def reset_calibration(result: DialogResult):
      # Check engaged again in case it changed while the dialog was open
      if ui_state.engaged or result != DialogResult.CONFIRM:
        return

      self._params.remove("CalibrationParams")
      self._params.remove("LiveTorqueParameters")
      self._params.remove("LiveParametersV2")
      self._params.remove("LiveDelay")
      self._params.put_bool("OnroadCycleRequested", True, block=True)
      self._update_calib_description()

    dialog = ConfirmDialog(tr("Are you sure you want to reset calibration?"), tr("Reset"), callback=reset_calibration)
    gui_app.push_widget(dialog)

  def _update_calib_description(self):
    desc = tr(DESCRIPTIONS['reset_calibration'])

    calib_bytes = self._params.get("CalibrationParams")
    if calib_bytes:
      try:
        calib = messaging.log_from_bytes(calib_bytes, log.Event).extrinsicsCalibration

        if calib.calStatus != log.ExtrinsicsCalibration.Status.uncalibrated:
          pitch = math.degrees(calib.rpyCalib[1])
          yaw = math.degrees(calib.rpyCalib[2])
          desc += tr(" Your device is pointed {:.1f}° {} and {:.1f}° {}.").format(abs(pitch), tr("down") if pitch > 0 else tr("up"),
                                                                                  abs(yaw), tr("left") if yaw > 0 else tr("right"))
      except Exception:
        cloudlog.exception("invalid CalibrationParams")

    lag_perc = 0
    lag_bytes = self._params.get("LiveDelay")
    if lag_bytes:
      try:
        lag_perc = messaging.log_from_bytes(lag_bytes, log.Event).lateralDelay.calPerc
      except Exception:
        cloudlog.exception("invalid LiveDelay")
    if lag_perc < 100:
      desc += tr("<br><br>Steering lag calibration is {}% complete.").format(lag_perc)
    else:
      desc += tr("<br><br>Steering lag calibration is complete.")

    torque_bytes = self._params.get("LiveTorqueParameters")
    if torque_bytes:
      try:
        torque = messaging.log_from_bytes(torque_bytes, log.Event).lateralTorqueParameters
        # don't add for non-torque cars
        if torque.useParams:
          torque_perc = torque.calPerc
          if torque_perc < 100:
            desc += tr(" Steering torque response calibration is {}% complete.").format(torque_perc)
          else:
            desc += tr(" Steering torque response calibration is complete.")
      except Exception:
        cloudlog.exception("invalid LiveTorqueParameters")

    desc += "<br><br>"
    desc += tr("openpilot is continuously calibrating, resetting is rarely required. " +
               "Resetting calibration will restart openpilot if the car is powered on.")

    self._reset_calib_btn.set_description(desc)

  def _reboot_prompt(self):
    if ui_state.engaged:
      gui_app.push_widget(alert_dialog(tr("Disengage to Reboot")))
      return

    def perform_reboot(result: DialogResult):
      if not ui_state.engaged and result == DialogResult.CONFIRM:
        self._params.put_bool("DoReboot", True)

    dialog = ConfirmDialog(tr("Are you sure you want to reboot?"), tr("Reboot"), callback=perform_reboot)
    gui_app.push_widget(dialog)

  def _power_off_prompt(self):
    if ui_state.engaged:
      gui_app.push_widget(alert_dialog(tr("Disengage to Power Off")))
      return

    def perform_power_off(result: DialogResult):
      if not ui_state.engaged and result == DialogResult.CONFIRM:
        self._params.put_bool("DoShutdown", True)

    dialog = ConfirmDialog(tr("Are you sure you want to power off?"), tr("Power Off"), callback=perform_power_off)
    gui_app.push_widget(dialog)

  def _on_regulatory(self):
    if not self._fcc_dialog:
      self._fcc_dialog = HtmlModal(os.path.join(BASEDIR, "openpilot/selfdrive/assets/offroad/fcc.html"))
    gui_app.push_widget(self._fcc_dialog)

  def _on_review_training_guide(self):
    if not self._training_guide:
      self._training_guide = TrainingGuide()
    gui_app.push_widget(self._training_guide)
