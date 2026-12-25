import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
import raylib_nb as rl

from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import ParamKeyFlag, Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.common.qrcode import _Qr, decode as decode_qr
from openpilot.selfdrive.selfdrived.alertmanager import set_offroad_alert
from openpilot.selfdrive.ui.layouts.settings.device import DeviceLayout
from openpilot.selfdrive.ui.lib.vehicle_diagnostics import (
  COMMA_SUPPORT_URL,
  DrivingAlertRecord,
  PARAMS_CACHE_TTL,
  RecognitionStatus,
  build_support_url,
  clear_recent_driving_alerts,
  collect_vehicle_diagnostics,
  dismiss_car_unrecognized_alert,
  format_alert_route,
  format_alert_timestamp,
  format_fw_version,
  parse_recent_driving_alerts,
  format_harness_status,
  format_panda_type,
  get_vehicle_recognition_summary,
  invalidate_vehicle_diagnostics_cache,
)
from openpilot.selfdrive.ui.mici.layouts.offroad_alerts import MiciOffroadAlerts
from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import DeviceLayoutMici, VehicleDiagnosticsBigButton
from openpilot.selfdrive.ui.mici.layouts.settings.device.vehicle_diagnostics import VehicleDiagnosticsMici
from openpilot.selfdrive.ui.widgets.offroad_alerts import OffroadAlert
from openpilot.selfdrive.ui.widgets.vehicle_diagnostics_dialog import VehicleDiagnosticsDialog
from openpilot.system.athena.registration import UNREGISTERED_DONGLE_ID


SENTINEL_VIN = "1HGCM82633A004352"


def _make_cp(
  *,
  brand: str = "mock",
  fingerprint: str = "mock",
  vin: str = SENTINEL_VIN,
  fws: list[tuple[car.CarParams.Ecu, int, bytes]] | None = None,
):
  cp = car.CarParams.new_message()
  cp.brand = brand
  cp.carFingerprint = fingerprint
  cp.carVin = vin
  if fws:
    cp.init("carFw", len(fws))
    for i, (ecu, bus, version) in enumerate(fws):
      cp.carFw[i].ecu = ecu
      cp.carFw[i].bus = bus
      cp.carFw[i].fwVersion = version
  return cp


def _make_panda_state(
  *,
  panda_type=log.PandaState.PandaType.redPanda,
  harness_status=log.PandaState.HarnessStatus.normal,
  ignition_line: bool = False,
  ignition_can: bool = False,
):
  ps = log.PandaState.new_message()
  ps.pandaType = panda_type
  ps.harnessStatus = harness_status
  ps.ignitionLine = ignition_line
  ps.ignitionCan = ignition_can
  return ps


def _make_ui_state(*, cp=None, panda_states=None, offroad: bool = True, ignition: bool = False):
  state = SimpleNamespace()
  state.CP = cp
  state.panda_type = log.PandaState.PandaType.unknown
  state.ignition = ignition
  state.sm = {"pandaStates": panda_states if panda_states is not None else []}
  state.is_offroad = lambda: offroad
  state.is_onroad = lambda: not offroad
  return state


class TestCarUnrecognizedAlertPersistence(unittest.TestCase):
  def test_offroad_car_unrecognized_persists_across_reboot_and_onroad(self):
    with OpenpilotPrefix():
      params = Params()
      set_offroad_alert("Offroad_CarUnrecognized", True)
      assert params.get("Offroad_CarUnrecognized") is not None

      # Simulate manager start (reboot) and onroad transition clears
      params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
      assert params.get("Offroad_CarUnrecognized") is not None

      params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)
      assert params.get("Offroad_CarUnrecognized") is not None

      # Recognized car clears the alert automatically
      car_recognized = _make_cp(brand="toyota", fingerprint="TOYOTA_RAV4_TSS2").brand != "mock"
      assert car_recognized is True
      set_offroad_alert("Offroad_CarUnrecognized", not car_recognized)
      assert params.get("Offroad_CarUnrecognized") is None

  def test_alert_copy_removes_pull_request_and_points_to_diagnostics(self):
    alerts_path = os.path.join(BASEDIR, "openpilot/selfdrive/selfdrived/alerts_offroad.json")
    with open(alerts_path, encoding="utf-8") as f:
      alerts = json.load(f)
    text = alerts["Offroad_CarUnrecognized"]["text"]
    assert "Vehicle Diagnostics" in text
    assert "pull request" not in text.lower()
    assert "discord" not in text.lower()

  def test_manual_dismissal_requires_offroad(self):
    with OpenpilotPrefix():
      params = Params()
      set_offroad_alert("Offroad_CarUnrecognized", True)

      assert dismiss_car_unrecognized_alert(params, is_offroad=False) is False
      assert params.get("Offroad_CarUnrecognized") is not None

      assert dismiss_car_unrecognized_alert(params, is_offroad=True) is True
      assert params.get("Offroad_CarUnrecognized") is None


class TestVehicleDiagnosticsSnapshot(unittest.TestCase):
  def test_waiting_state_when_car_params_absent(self):
    params = MagicMock()
    params.get.side_effect = lambda key: {
      "DongleId": "8a4f2c91b03e7d12",
      "GitBranch": "release-mici",
    }.get(key)

    snap = collect_vehicle_diagnostics(_make_ui_state(cp=None), params)
    assert snap.status == RecognitionStatus.WAITING
    assert snap.brand == ""
    assert snap.car_fingerprint == ""
    assert snap.ecus == ()
    assert snap.panda_connected is False
    assert snap.harness_status == "Not Connected"
    assert snap.ignition_on is False
    assert snap.dongle_id == "8a4f2c91b03e7d12"
    assert snap.last_route is None
    assert snap.support_url == "https://connect.comma.ai/8a4f2c91b03e7d12"

  def test_unrecognized_car_with_ecus_and_no_vin_leak(self):
    cp = _make_cp(
      brand="mock",
      fingerprint="mock",
      vin=SENTINEL_VIN,
      fws=[
        (car.CarParams.Ecu.eps, 0, b"8965B-0R010\x00"),
        (car.CarParams.Ecu.adas, 0, b"8821F-42040"),
        (car.CarParams.Ecu.fwdRadar, 0, b"88210-0R040"),
        (car.CarParams.Ecu.engine, 0, b"\x01\x0239110"),
      ],
    )
    panda = _make_panda_state(
      panda_type=log.PandaState.PandaType.redPanda,
      harness_status=log.PandaState.HarnessStatus.normal,
      ignition_line=False,
    )
    params = MagicMock()
    params.get.side_effect = lambda key: {
      "DongleId": "8a4f2c91b03e7d12",
      "GitBranch": "release-mici",
      "AthenadRecentlyViewedRoutes": "2026-12-17--10-00-00,2026-12-18--13-42-10",
      "Offroad_CarUnrecognized": {"text": "Car not recognized.", "severity": 0},
    }.get(key)

    snap = collect_vehicle_diagnostics(_make_ui_state(cp=cp, panda_states=[panda]), params)
    assert snap.status == RecognitionStatus.UNRECOGNIZED
    assert snap.panda_type == "Red Panda (Connected)"
    assert snap.harness_status == "Normal Orientation"
    assert snap.ignition_on is False
    assert len(snap.ecus) == 4
    assert snap.ecus[0].ecu == "EPS"
    assert snap.ecus[0].bus == 0
    assert snap.ecus[0].fw_version == "8965B-0R010"
    assert snap.ecus[3].fw_version == "\\x01\\x0239110"
    assert snap.last_route == "2026-12-18--13-42-10"
    assert snap.unrecognized_alert_active is True

    # Ensure VIN never appears anywhere in snapshot or QR payload
    assert SENTINEL_VIN not in repr(snap)
    assert SENTINEL_VIN not in snap.support_url

  def test_recognized_car_and_current_route_precedence(self):
    cp = _make_cp(
      brand="hyundai",
      fingerprint="HYUNDAI_TUCSON_4TH_GEN",
      vin=SENTINEL_VIN,
      fws=[(car.CarParams.Ecu.fwdCamera, 1, b"99211-N9100")],
    )
    panda = _make_panda_state(
      panda_type=log.PandaState.PandaType.cuatro,
      harness_status=log.PandaState.HarnessStatus.flipped,
      ignition_can=True,
    )
    params = MagicMock()
    params.get.side_effect = lambda key: {
      "DongleId": "abcdef0123456789",
      "CurrentRoute": "2026-12-19--08-15-00",
      "AthenadRecentlyViewedRoutes": "2026-12-18--13-42-10",
    }.get(key)

    snap = collect_vehicle_diagnostics(_make_ui_state(cp=cp, panda_states=[panda]), params)
    assert snap.status == RecognitionStatus.RECOGNIZED
    assert snap.brand == "hyundai"
    assert snap.car_fingerprint == "HYUNDAI_TUCSON_4TH_GEN"
    assert snap.panda_type == "comma four (Connected)"
    assert snap.harness_status == "Flipped Orientation"
    assert snap.ignition_on is True
    assert snap.last_route == "2026-12-19--08-15-00"
    assert SENTINEL_VIN not in repr(snap)

  def test_support_url_and_scannable_qr_roundtrip(self):
    assert build_support_url(None) == COMMA_SUPPORT_URL
    assert build_support_url("") == COMMA_SUPPORT_URL
    assert build_support_url(UNREGISTERED_DONGLE_ID) == COMMA_SUPPORT_URL

    url = build_support_url("8a4f2c91b03e7d12")
    assert url == "https://connect.comma.ai/8a4f2c91b03e7d12"
    assert SENTINEL_VIN not in url

    modules = np.pad(_Qr(3, url.encode()).modules, 4)
    modules = np.repeat(np.repeat(modules, 8, axis=0), 8, axis=1)
    gray = np.logical_not(modules).astype(np.uint8) * 255
    decoded = decode_qr(gray)
    assert decoded == url

  def test_format_fw_version_handles_empty(self):
    assert format_fw_version(b"\x00\x00") == "N/A"
    assert format_fw_version("  ") == "N/A"

  def test_recognition_summary_matches_all_states(self):
    waiting = get_vehicle_recognition_summary(_make_ui_state(cp=None))
    assert waiting.status == RecognitionStatus.WAITING
    assert waiting.brand == ""
    assert waiting.car_fingerprint == ""

    mock_car = get_vehicle_recognition_summary(_make_ui_state(cp=_make_cp(brand="mock", fingerprint="mock")))
    assert mock_car.status == RecognitionStatus.UNRECOGNIZED
    assert mock_car.brand == "mock"
    assert mock_car.car_fingerprint == "mock"

    empty_brand = get_vehicle_recognition_summary(_make_ui_state(cp=_make_cp(brand="", fingerprint="")))
    assert empty_brand.status == RecognitionStatus.UNRECOGNIZED
    assert empty_brand.brand == ""
    assert empty_brand.car_fingerprint == ""

    recognized = get_vehicle_recognition_summary(_make_ui_state(cp=_make_cp(brand="hyundai", fingerprint="HYUNDAI_TUCSON_4TH_GEN")))
    assert recognized.status == RecognitionStatus.RECOGNIZED
    assert recognized.brand == "hyundai"
    assert recognized.car_fingerprint == "HYUNDAI_TUCSON_4TH_GEN"

  def test_params_reads_cached_within_ttl_and_invalidated_on_dismiss(self):
    invalidate_vehicle_diagnostics_cache()
    store: dict = {
      "DongleId": "8a4f2c91b03e7d12",
      "GitBranch": "release-mici",
      "CurrentRoute": "2026-12-19--08-15-00",
      "Offroad_CarUnrecognized": {"text": "Car not recognized.", "severity": 0},
    }
    params = MagicMock()
    params.get.side_effect = lambda key: store.get(key)
    params.remove.side_effect = lambda key: store.pop(key, None)

    now = [100.0]
    ui_state = _make_ui_state(cp=_make_cp())

    with patch("openpilot.selfdrive.ui.lib.vehicle_diagnostics.time.monotonic", side_effect=lambda: now[0]):
      snap1 = collect_vehicle_diagnostics(ui_state, params)
      first_calls = params.get.call_count
      assert first_calls > 0
      assert snap1.unrecognized_alert_active is True

      # Within TTL: no additional Params.get() calls
      now[0] = 100.0 + PARAMS_CACHE_TTL * 0.5
      snap2 = collect_vehicle_diagnostics(ui_state, params)
      assert params.get.call_count == first_calls
      assert snap2 == snap1

      # After TTL expires: refreshes from Params
      now[0] = 100.0 + PARAMS_CACHE_TTL + 0.1
      store["GitBranch"] = "master-ci"
      snap3 = collect_vehicle_diagnostics(ui_state, params)
      assert params.get.call_count > first_calls
      assert snap3.branch == "master-ci"

      # Dismissal offroad invalidates cache immediately without waiting for TTL
      calls_before_dismiss = params.get.call_count
      assert dismiss_car_unrecognized_alert(params, is_offroad=False) is False
      collect_vehicle_diagnostics(ui_state, params)
      assert params.get.call_count == calls_before_dismiss

      assert dismiss_car_unrecognized_alert(params, is_offroad=True) is True
      snap4 = collect_vehicle_diagnostics(ui_state, params)
      assert params.get.call_count > calls_before_dismiss
      assert snap4.unrecognized_alert_active is False

  def test_hardware_and_harness_labels_use_translations(self):
    translations = {
      "Not Connected": "TR:Not Connected",
      "Red Panda": "TR:Red Panda",
      "{} (Connected)": "TR:{} (Connected)",
      "Normal Orientation": "TR:Normal Orientation",
      "Flipped Orientation": "TR:Flipped Orientation",
    }
    with patch("openpilot.selfdrive.ui.lib.vehicle_diagnostics.tr", side_effect=lambda s: translations.get(s, s)):
      label, connected = format_panda_type(log.PandaState.PandaType.redPanda)
      assert connected is True
      assert label == "TR:TR:Red Panda (Connected)"

      unconn_label, unconn = format_panda_type(log.PandaState.PandaType.unknown)
      assert unconn is False
      assert unconn_label == "TR:Not Connected"

      assert format_harness_status(log.PandaState.HarnessStatus.normal) == "TR:Normal Orientation"
      assert format_harness_status(log.PandaState.HarnessStatus.flipped) == "TR:Flipped Orientation"
      assert format_harness_status(log.PandaState.HarnessStatus.notConnected) == "TR:Not Connected"

      params = MagicMock()
      params.get.return_value = None
      snap = collect_vehicle_diagnostics(_make_ui_state(cp=None), params)
      assert snap.panda_type == "TR:Not Connected"
      assert snap.harness_status == "TR:Not Connected"

  def test_lightweight_recognition_summary_reads_only_cp(self):
    waiting = get_vehicle_recognition_summary(_make_ui_state(cp=None))
    assert waiting.status == RecognitionStatus.WAITING

    unrec = get_vehicle_recognition_summary(_make_ui_state(cp=_make_cp(brand="mock", fingerprint="mock")))
    assert unrec.status == RecognitionStatus.UNRECOGNIZED

    rec = get_vehicle_recognition_summary(_make_ui_state(cp=_make_cp(brand="toyota", fingerprint="TOYOTA_RAV4_TSS2")))
    assert rec.status == RecognitionStatus.RECOGNIZED
    assert rec.car_fingerprint == "TOYOTA_RAV4_TSS2"


class TestVehicleDiagnosticsUIWiring(unittest.TestCase):
  def test_comma_3x_offroad_alert_shows_vehicle_diagnostics_button(self):
    params = MagicMock()
    params.get.side_effect = lambda key: (
      {"text": "Car not recognized. Open Vehicle Diagnostics.", "severity": 0}
      if key == "Offroad_CarUnrecognized"
      else None
    )
    mock_font = MagicMock()
    with (
      patch("openpilot.selfdrive.ui.widgets.offroad_alerts.Params", return_value=params),
      patch("openpilot.selfdrive.ui.widgets.offroad_alerts.gui_app.font", return_value=mock_font),
    ):
      alert = OffroadAlert()
      count = alert.refresh()
      assert count == 1
      assert alert.vehicle_diagnostics_btn.is_visible is True

      fake_dialog = MagicMock(spec=VehicleDiagnosticsDialog)
      with (
        patch("openpilot.selfdrive.ui.widgets.offroad_alerts.VehicleDiagnosticsDialog", return_value=fake_dialog) as mock_cls,
        patch("openpilot.selfdrive.ui.widgets.offroad_alerts.gui_app.push_widget") as mock_push,
      ):
        alert._open_vehicle_diagnostics()
        mock_cls.assert_called_once()
        mock_push.assert_called_once_with(fake_dialog)

  def test_comma_3x_device_layout_includes_vehicle_diagnostics(self):
    params = MagicMock()
    params.get.side_effect = lambda key, *args, **kwargs: "8a4f2c91b03e7d12" if key == "DongleId" else (0 if key == "DisplayBrightnessMode" else None)
    mock_ui_state = _make_ui_state(cp=_make_cp(brand="mock", fingerprint="mock"), offroad=True)
    mock_ui_state.prime_state = MagicMock()
    mock_ui_state.prime_state.is_paired.return_value = False
    mock_ui_state.add_offroad_transition_callback = MagicMock()
    mock_font = MagicMock()

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.device.Params", return_value=params),
      patch("openpilot.selfdrive.ui.layouts.settings.device.ui_state", mock_ui_state),
      patch("openpilot.system.ui.widgets.list_view.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.list_view.measure_text_cached", return_value=rl.Vector2(100, 50)),
      patch("openpilot.system.ui.widgets.button.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.html_render.gui_app.font", return_value=mock_font),
    ):
      layout = DeviceLayout()
      assert layout._vehicle_diagnostics_btn.action_item.value == "Unrecognized"

      fake_dialog = MagicMock(spec=VehicleDiagnosticsDialog)
      with (
        patch("openpilot.selfdrive.ui.layouts.settings.device.VehicleDiagnosticsDialog", return_value=fake_dialog) as mock_cls,
        patch("openpilot.selfdrive.ui.layouts.settings.device.gui_app.push_widget") as mock_push,
      ):
        assert layout._vehicle_diagnostics_btn.callback is not None
        layout._vehicle_diagnostics_btn.callback()
        mock_cls.assert_called_once()
        mock_push.assert_called_once_with(fake_dialog)

  def test_comma_3x_dialog_dismiss_respects_offroad_guard(self):
    params = MagicMock()
    params.get.side_effect = lambda key: (
      {"text": "Car not recognized.", "severity": 0} if key == "Offroad_CarUnrecognized" else "8a4f2c91b03e7d12" if key == "DongleId" else None
    )
    on_dismissed = MagicMock()
    ui_onroad = _make_ui_state(cp=_make_cp(), offroad=False)
    ui_offroad = _make_ui_state(cp=_make_cp(), offroad=True)

    with (
      patch("openpilot.selfdrive.ui.widgets.vehicle_diagnostics_dialog.Params", return_value=params),
      patch("openpilot.selfdrive.ui.widgets.vehicle_diagnostics_dialog.ui_state", ui_onroad),
    ):
      dialog = VehicleDiagnosticsDialog(on_alert_dismissed=on_dismissed)
      dialog._update_state()
      assert dialog._dismiss_btn.enabled is False
      dialog._on_dismiss_alert()
      params.remove.assert_not_called()
      on_dismissed.assert_not_called()

    with patch("openpilot.selfdrive.ui.widgets.vehicle_diagnostics_dialog.ui_state", ui_offroad):
      dialog._update_state()
      assert dialog._dismiss_btn.enabled is True
      dialog._on_dismiss_alert()
      params.remove.assert_called_once_with("Offroad_CarUnrecognized")
      on_dismissed.assert_called_once()

  def test_mici_vehicle_diagnostics_cards_and_offroad_alerts_wiring(self):
    params = MagicMock()
    params.get.side_effect = lambda key: {
      "DongleId": "8a4f2c91b03e7d12",
      "Offroad_CarUnrecognized": {"text": "Car not recognized.", "severity": 0},
    }.get(key)
    cp = _make_cp(
      brand="mock",
      fingerprint="mock",
      fws=[
        (car.CarParams.Ecu.eps, 0, b"8965B-0R010"),
        (car.CarParams.Ecu.adas, 0, b"8821F-42040"),
        (car.CarParams.Ecu.engine, 0, b"39110-2S140"),
      ],
    )
    mock_ui_state = _make_ui_state(cp=cp, panda_states=[_make_panda_state()], offroad=True)
    mock_font = MagicMock()
    mock_tex = MagicMock(width=64, height=64, id=0)

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.vehicle_diagnostics.Params", return_value=params),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.vehicle_diagnostics.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.vehicle_diagnostics.gui_app.texture", return_value=mock_tex),
      patch("openpilot.selfdrive.ui.mici.widgets.qr.make_texture", return_value=mock_tex),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", return_value=mock_tex),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(100, 36)),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, *args, **kwargs: (text, {})),
    ):
      on_dismissed = MagicMock()
      mici_diag = VehicleDiagnosticsMici(on_alert_dismissed=on_dismissed)
      # 3 info cards + 2 ECU cards (3 ECUs, 2 per card) + 1 empty recent alerts card + QR + support card + dismiss button = 9 widgets
      assert len(mici_diag._scroller.items) == 9
      assert mici_diag._dismiss_btn is not None
      assert mici_diag._dismiss_btn.enabled is True

      with patch.object(mici_diag, "dismiss") as mock_dismiss:
        mici_diag._on_dismiss_alert()
        params.remove.assert_called_once_with("Offroad_CarUnrecognized")
        on_dismissed.assert_called_once()
        mock_dismiss.assert_called_once()

  def test_mici_offroad_alerts_and_device_layout_wiring(self):
    mock_tex = MagicMock(width=64, height=64, id=0)
    mock_font = MagicMock()
    mock_params = MagicMock()
    mock_params.get.return_value = None
    mock_params.get_bool.return_value = False

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.offroad_alerts.Params", return_value=mock_params),
      patch("openpilot.selfdrive.ui.mici.layouts.offroad_alerts.threading.Thread"),
      patch("openpilot.selfdrive.ui.mici.layouts.offroad_alerts.gui_app.texture", return_value=mock_tex),
      patch("openpilot.selfdrive.ui.mici.layouts.offroad_alerts.gui_app.add_nav_stack_tick"),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(100, 36)),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, *args, **kwargs: (text, {})),
    ):
      alerts = MiciOffroadAlerts()
      car_unrec_item = next(w for w in alerts.alert_items if w.alert_data.key == "Offroad_CarUnrecognized")
      assert car_unrec_item._click_callback is not None

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.Params", return_value=mock_params),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.gui_app.texture", return_value=mock_tex),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", return_value=mock_tex),
      patch("openpilot.selfdrive.ui.mici.widgets.button.Params", return_value=mock_params),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(100, 36)),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, *args, **kwargs: (text, {})),
    ):
      device_layout = DeviceLayoutMici()
      assert device_layout._vehicle_diagnostics_btn in device_layout._scroller.items

  def test_device_layout_summary_does_not_read_params(self):
    params = MagicMock()
    params.get.side_effect = lambda key, *args, **kwargs: "8a4f2c91b03e7d12" if key == "DongleId" else (0 if key == "DisplayBrightnessMode" else None)
    mock_ui_state = _make_ui_state(cp=None, offroad=True)
    mock_ui_state.prime_state = MagicMock()
    mock_ui_state.prime_state.is_paired.return_value = False
    mock_ui_state.add_offroad_transition_callback = MagicMock()
    mock_font = MagicMock()

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.device.Params", return_value=params),
      patch("openpilot.selfdrive.ui.layouts.settings.device.ui_state", mock_ui_state),
      patch("openpilot.system.ui.widgets.list_view.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.list_view.measure_text_cached", return_value=rl.Vector2(100, 50)),
      patch("openpilot.system.ui.widgets.button.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.html_render.gui_app.font", return_value=mock_font),
    ):
      layout = DeviceLayout()
      params.get.reset_mock()

      assert layout._get_vehicle_diagnostics_summary() == "Waiting for vehicle"

      mock_ui_state.CP = _make_cp(brand="mock", fingerprint="mock")
      assert layout._get_vehicle_diagnostics_summary() == "Unrecognized"

      mock_ui_state.CP = _make_cp(brand="", fingerprint="")
      assert layout._get_vehicle_diagnostics_summary() == "Unrecognized"

      mock_ui_state.CP = _make_cp(brand="toyota", fingerprint="TOYOTA_RAV4_TSS2")
      assert layout._get_vehicle_diagnostics_summary() == "TOYOTA_RAV4_TSS2"

      mock_ui_state.CP = _make_cp(brand="toyota", fingerprint="")
      assert layout._get_vehicle_diagnostics_summary() == "toyota"

      params.get.assert_not_called()

  def test_mici_vehicle_diagnostics_button_does_not_read_params(self):
    mock_tex = MagicMock(width=64, height=64, id=0)
    mock_font = MagicMock()
    mock_ui_state = _make_ui_state(cp=None, offroad=True)

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.Params") as mock_params_cls,
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.gui_app.texture", return_value=mock_tex),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", return_value=mock_tex),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(100, 36)),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, *args, **kwargs: (text, {})),
    ):
      btn = VehicleDiagnosticsBigButton()

      btn._update_state()
      assert btn.get_value() == "waiting for vehicle"

      mock_ui_state.CP = _make_cp(brand="mock", fingerprint="mock")
      btn._update_state()
      assert btn.get_value() == "unrecognized"

      mock_ui_state.CP = _make_cp(brand="toyota", fingerprint="TOYOTA_RAV4_TSS2")
      btn._update_state()
      assert btn.get_value() == "TOYOTA_RAV4_TSS2"

      mock_ui_state.CP = _make_cp(brand="toyota", fingerprint="")
      btn._update_state()
      assert btn.get_value() == "toyota"

      mock_params_cls.assert_not_called()

  def test_comma_3x_dialog_throttles_snapshot_and_refreshes_on_events(self):
    alert_active = True
    params = MagicMock()
    params.get.side_effect = lambda key: (
      ({"text": "Car not recognized.", "severity": 0} if alert_active else None)
      if key == "Offroad_CarUnrecognized"
      else "8a4f2c91b03e7d12"
      if key == "DongleId"
      else None
    )

    def remove_param(key):
      nonlocal alert_active
      if key == "Offroad_CarUnrecognized":
        alert_active = False

    params.remove.side_effect = remove_param

    offroad_flag = False
    cp1 = _make_cp(brand="mock", fingerprint="mock")
    cp2 = _make_cp(brand="toyota", fingerprint="TOYOTA_RAV4_TSS2")
    mock_ui_state = _make_ui_state(cp=cp1, offroad=False)
    mock_ui_state.is_offroad = lambda: offroad_flag
    now = 100.0

    with (
      patch("openpilot.selfdrive.ui.widgets.vehicle_diagnostics_dialog.Params", return_value=params),
      patch("openpilot.selfdrive.ui.widgets.vehicle_diagnostics_dialog.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.widgets.vehicle_diagnostics_dialog.time.monotonic", side_effect=lambda: now),
      patch(
        "openpilot.selfdrive.ui.widgets.vehicle_diagnostics_dialog.collect_vehicle_diagnostics",
        wraps=collect_vehicle_diagnostics,
      ) as mock_collect,
    ):
      dialog = VehicleDiagnosticsDialog()
      assert mock_collect.call_count == 1

      # Within 1.0 s with unchanged CP: throttled, no snapshot refresh
      now = 100.2
      dialog._update_state()
      assert mock_collect.call_count == 1
      assert dialog._dismiss_btn.enabled is False

      # Offroad transition updates dismiss button immediately without snapshot refresh
      now = 100.5
      offroad_flag = True
      dialog._update_state()
      assert mock_collect.call_count == 1
      assert dialog._dismiss_btn.enabled is True

      # After 1.0 s elapsed: refreshes snapshot
      now = 101.0
      dialog._update_state()
      assert mock_collect.call_count == 2

      # Immediate refresh when ui_state.CP reference changes
      now = 101.1
      mock_ui_state.CP = cp2
      dialog._update_state()
      assert mock_collect.call_count == 3
      assert dialog._snapshot.status == RecognitionStatus.RECOGNIZED

      # Immediate refresh on show_event
      now = 101.2
      dialog.show_event()
      assert mock_collect.call_count == 4

      # Immediate refresh on alert dismissal
      now = 101.3
      dialog._on_dismiss_alert()
      assert mock_collect.call_count == 5
      assert dialog._snapshot.unrecognized_alert_active is False

      # Next frame within 1.0 s reflects dismissed alert without another refresh
      now = 101.4
      dialog._update_state()
      assert mock_collect.call_count == 5
      assert dialog._dismiss_btn.enabled is False


class TestRecentDrivingAlertsDiagnostics(unittest.TestCase):
  def _sample_alerts(self, count: int = 2) -> list[dict[str, str]]:
    return [
      {
        "alert_text_1": f"Alert Title {i}",
        "alert_text_2": f"Alert Detail {i}",
        "alert_type": f"event_{i}/immediateDisable",
        "event_type": "immediateDisable" if i % 2 == 0 else "noEntry",
        "alert_status": "critical" if i % 2 == 0 else "normal",
        "timestamp": f"2026-12-21T09:{i % 60:02d}:00Z",
        "route": f"000001{i:02d}",
      }
      for i in range(count)
    ]

  def test_parse_recent_driving_alerts_ordering_capping_and_malformed_resilience(self):
    assert parse_recent_driving_alerts(None) == ()
    assert parse_recent_driving_alerts("{bad json") == ()
    assert parse_recent_driving_alerts(b"\xff\xfe") == ()
    assert parse_recent_driving_alerts({"not": "a list"}) == ()
    assert parse_recent_driving_alerts(["bad", 123, {}]) == ()

    raw = self._sample_alerts(60)
    parsed = parse_recent_driving_alerts(raw)
    assert len(parsed) == 50
    # Reverse-chronological: most recent entry (59) appears first, oldest kept (10) appears last
    assert parsed[0] == DrivingAlertRecord(
      alert_text_1="Alert Title 59",
      alert_text_2="Alert Detail 59",
      alert_type="event_59/immediateDisable",
      event_type="noEntry",
      alert_status="normal",
      timestamp="2026-12-21T09:59:00Z",
      route="00000159",
    )
    assert parsed[-1].alert_type == "event_10/immediateDisable"

  def test_format_alert_timestamp_and_route(self):
    from datetime import UTC, datetime

    now = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)
    assert format_alert_timestamp("2026-12-21T09:42:00Z", now=now) == "Today, 9:42 AM"
    assert format_alert_timestamp("2026-12-20T18:05:00Z", now=now) == "Yesterday, 6:05 PM"
    assert format_alert_timestamp("2026-12-18T17:51:00Z", now=now) == "Dec 18, 5:51 PM"
    assert format_alert_timestamp("not-a-timestamp", now=now) == "not-a-timestamp"
    assert format_alert_route("00000142") == "Route 00000142"
    assert format_alert_route("Route 00000142") == "Route 00000142"
    assert format_alert_route(None) == ""

  def test_clear_recent_driving_alerts_requires_offroad(self):
    with OpenpilotPrefix():
      params = Params()
      params.put("RecentDrivingAlerts", self._sample_alerts(2), block=True)
      assert params.get("RecentDrivingAlerts") is not None

      assert clear_recent_driving_alerts(params, is_offroad=False) is False
      assert params.get("RecentDrivingAlerts") is not None

      assert clear_recent_driving_alerts(params, is_offroad=True) is True
      assert params.get("RecentDrivingAlerts") is None

  def test_comma_3x_dialog_tabs_and_clear_history_guard(self):
    stored_alerts: list[dict[str, str]] | None = self._sample_alerts(3)

    params = MagicMock()
    params.get.side_effect = lambda key: stored_alerts if key == "RecentDrivingAlerts" else ("8a4f2c91b03e7d12" if key == "DongleId" else None)

    def _remove(key: str):
      nonlocal stored_alerts
      if key == "RecentDrivingAlerts":
        stored_alerts = None

    params.remove.side_effect = _remove

    ui_onroad = _make_ui_state(cp=_make_cp(brand="toyota", fingerprint="TOYOTA_RAV4_TSS2"), offroad=False)
    ui_offroad = _make_ui_state(cp=_make_cp(brand="toyota", fingerprint="TOYOTA_RAV4_TSS2"), offroad=True)

    with (
      patch("openpilot.selfdrive.ui.widgets.vehicle_diagnostics_dialog.Params", return_value=params),
      patch("openpilot.selfdrive.ui.widgets.vehicle_diagnostics_dialog.ui_state", ui_onroad),
    ):
      dialog = VehicleDiagnosticsDialog()
      assert dialog._active_tab == "vehicle"
      assert len(dialog._snapshot.recent_alerts) == 3

      dialog.set_active_tab("alerts")
      assert dialog._active_tab == "alerts"

      dialog._update_state()
      assert dialog._clear_history_btn.enabled is False
      dialog._on_clear_history()
      params.remove.assert_not_called()
      assert len(dialog._snapshot.recent_alerts) == 3

    with patch("openpilot.selfdrive.ui.widgets.vehicle_diagnostics_dialog.ui_state", ui_offroad):
      dialog._update_state()
      assert dialog._clear_history_btn.enabled is True
      dialog._on_clear_history()
      params.remove.assert_called_once_with("RecentDrivingAlerts")
      assert dialog._snapshot.recent_alerts == ()

      dialog._update_state()
      assert dialog._clear_history_btn.enabled is False

  def test_mici_recent_alerts_cards_and_offroad_clear_history(self):
    stored_alerts: list[dict[str, str]] | None = self._sample_alerts(2)
    params = MagicMock()
    params.get.side_effect = lambda key: stored_alerts if key == "RecentDrivingAlerts" else ("8a4f2c91b03e7d12" if key == "DongleId" else None)

    def _remove(key: str):
      nonlocal stored_alerts
      if key == "RecentDrivingAlerts":
        stored_alerts = None

    params.remove.side_effect = _remove

    cp = _make_cp(brand="toyota", fingerprint="TOYOTA_RAV4_TSS2")
    ui_onroad = _make_ui_state(cp=cp, panda_states=[_make_panda_state()], offroad=False)
    ui_offroad = _make_ui_state(cp=cp, panda_states=[_make_panda_state()], offroad=True)
    mock_font = MagicMock()
    mock_tex = MagicMock(width=64, height=64, id=0)

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.vehicle_diagnostics.Params", return_value=params),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.vehicle_diagnostics.ui_state", ui_onroad),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.vehicle_diagnostics.gui_app.texture", return_value=mock_tex),
      patch("openpilot.selfdrive.ui.mici.widgets.qr.make_texture", return_value=mock_tex),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", return_value=mock_tex),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(100, 36)),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, *args, **kwargs: (text, {})),
    ):
      mici_diag = VehicleDiagnosticsMici()
      assert mici_diag._clear_history_btn is not None
      assert mici_diag._clear_history_btn.enabled is False
      mici_diag._on_clear_history()
      params.remove.assert_not_called()

      with patch("openpilot.selfdrive.ui.mici.layouts.settings.device.vehicle_diagnostics.ui_state", ui_offroad):
        assert mici_diag._clear_history_btn.enabled is True
        mici_diag._on_clear_history()
        params.remove.assert_called_once_with("RecentDrivingAlerts")
        assert mici_diag._snapshot.recent_alerts == ()
        assert mici_diag._clear_history_btn is None

  def test_mici_vehicle_diagnostics_live_refresh_branch_scroll_and_texture_reuse(self):
    invalidate_vehicle_diagnostics_cache()
    store: dict = {
      "DongleId": "8a4f2c91b03e7d12",
      "GitBranch": "release-mici",
      "Offroad_CarUnrecognized": {"text": "Car not recognized.", "severity": 0},
    }
    params = MagicMock()
    params.get.side_effect = lambda key: store.get(key)
    params.remove.side_effect = lambda key: store.pop(key, None)

    cp_unrec = _make_cp(
      brand="mock",
      fingerprint="mock",
      fws=[
        (car.CarParams.Ecu.eps, 0, b"8965B-0R010"),
        (car.CarParams.Ecu.adas, 0, b"8821F-42040"),
        (car.CarParams.Ecu.engine, 0, b"39110-2S140"),
      ],
    )
    cp_rec = _make_cp(
      brand="toyota",
      fingerprint="TOYOTA_RAV4_TSS2",
      fws=[(car.CarParams.Ecu.eps, 0, b"8965B-0R010")],
    )
    mock_ui_state = _make_ui_state(cp=cp_unrec, panda_states=[_make_panda_state()], offroad=True)
    mock_font = MagicMock()
    mock_tex = MagicMock(width=64, height=64, id=0)
    now = [200.0]

    with (
      patch("openpilot.selfdrive.ui.lib.vehicle_diagnostics.time.monotonic", side_effect=lambda: now[0]),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.vehicle_diagnostics.Params", return_value=params),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.vehicle_diagnostics.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.vehicle_diagnostics.gui_app.texture", return_value=mock_tex) as mock_gui_tex,
      patch("openpilot.selfdrive.ui.mici.widgets.qr.make_texture", return_value=mock_tex) as mock_qr_tex,
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", return_value=mock_tex),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(100, 36)),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, *args, **kwargs: (text, {})),
    ):
      mici_diag = VehicleDiagnosticsMici()
      assert "release-mici" in str(mici_diag._device_card.subtext1._text)
      assert len(mici_diag._scroller.items) == 9
      init_tex_calls = mock_gui_tex.call_count
      assert mock_qr_tex.call_count == 1

      # Simulate user scrolling partway through the cards
      mici_diag._scroller.scroll_panel.set_offset(-150.0)

      # Unchanged snapshot: no texture reloads, no item duplication, scroll preserved
      mici_diag._update_state()
      assert len(mici_diag._scroller.items) == 9
      assert mock_gui_tex.call_count == init_tex_calls
      assert mock_qr_tex.call_count == 1
      assert mici_diag._scroller.scroll_panel.get_offset() == -150.0

      # Live update: vehicle recognized, branch changed, alert dismissed, same DongleId (QR URL unchanged)
      now[0] = 202.0
      mock_ui_state.CP = cp_rec
      store["GitBranch"] = "master-ci"
      store.pop("Offroad_CarUnrecognized")
      mici_diag._update_state()

      assert "master-ci" in str(mici_diag._device_card.subtext1._text)
      assert mici_diag._vehicle_card.subtext2._text == "TOYOTA_RAV4_TSS2"
      assert mici_diag._dismiss_btn is None
      # 3 info cards + 1 ECU card + recent alerts card + QR + support card = 7 widgets (no duplicates)
      assert len(mici_diag._scroller.items) == 7
      assert len(set(mici_diag._scroller.items)) == 7
      # Phone icon and QR texture were NOT reloaded because support_url did not change
      assert mock_gui_tex.call_count == init_tex_calls
      assert mock_qr_tex.call_count == 1
      assert mici_diag._scroller.scroll_panel.get_offset() == -150.0

      # Changing DongleId updates support_url and regenerates QR texture once
      now[0] = 204.0
      store["DongleId"] = "1111222233334444"
      mici_diag._update_state()
      assert mock_qr_tex.call_count == 2
      assert mock_gui_tex.call_count == init_tex_calls

  def test_mici_vehicle_diagnostics_big_button_offroad_gating_and_no_params_reads(self):
    mock_tex = MagicMock(width=64, height=64, id=0)
    mock_font = MagicMock()
    mock_ui_state = _make_ui_state(cp=_make_cp(brand="toyota", fingerprint="TOYOTA_RAV4_TSS2"), offroad=True)

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.gui_app.texture", return_value=mock_tex),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", return_value=mock_tex),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(100, 36)),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, *args, **kwargs: (text, {})),
      patch("openpilot.selfdrive.ui.lib.vehicle_diagnostics.collect_vehicle_diagnostics") as mock_collect,
    ):
      btn = VehicleDiagnosticsBigButton()
      assert btn.enabled is True
      btn._update_state()
      assert btn.get_value() == "TOYOTA_RAV4_TSS2"
      mock_collect.assert_not_called()

      mock_ui_state.is_offroad = lambda: False
      assert btn.enabled is False

  def test_tici_device_layout_summary_does_not_read_params_per_frame(self):
    params = MagicMock()
    params.get.side_effect = lambda key, *args, **kwargs: "8a4f2c91b03e7d12" if key == "DongleId" else (0 if key == "DisplayBrightnessMode" else None)
    mock_ui_state = _make_ui_state(cp=_make_cp(brand="toyota", fingerprint="TOYOTA_RAV4_TSS2"), offroad=True)
    mock_ui_state.prime_state = MagicMock()
    mock_ui_state.prime_state.is_paired.return_value = False
    mock_ui_state.add_offroad_transition_callback = MagicMock()
    mock_font = MagicMock()

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.device.Params", return_value=params),
      patch("openpilot.selfdrive.ui.layouts.settings.device.ui_state", mock_ui_state),
      patch("openpilot.system.ui.widgets.list_view.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.list_view.measure_text_cached", return_value=rl.Vector2(100, 50)),
      patch("openpilot.system.ui.widgets.button.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.html_render.gui_app.font", return_value=mock_font),
    ):
      layout = DeviceLayout()
      params.get.reset_mock()
      assert layout._get_vehicle_diagnostics_summary() == "TOYOTA_RAV4_TSS2"
      params.get.assert_not_called()


if __name__ == "__main__":
  unittest.main()
