import os
import tempfile
import unittest
from unittest.mock import patch

from opendbc.car.structs import car
from openpilot.common.params import Params
from openpilot.selfdrive.selfdrived.alertmanager import OFFROAD_ALERTS
from openpilot.selfdrive.ui import ui_state as ui_state_module
from openpilot.selfdrive.ui.ui_state import CHESTNUT_ALERT_KEYS, PARAM_UPDATE_TIME, UIState


def _make_car_params(*, brand: str = "toyota", alpha_long_available: bool = False, op_long: bool = True) -> bytes:
  cp = car.CarParams.new_message()
  cp.brand = brand
  cp.alphaLongitudinalAvailable = alpha_long_available
  cp.openpilotLongitudinalControl = op_long
  return cp.to_bytes()


def _bump_dir_mtime_if_unchanged(path: str, prev_stat: tuple[int, int] | None) -> None:
  st = os.stat(path)
  if prev_stat is not None and (st.st_mtime_ns, st.st_ino) == prev_stat:
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))


class TestUIStateParamsCaching(unittest.TestCase):
  def setUp(self) -> None:
    self.tmpdir = tempfile.TemporaryDirectory()
    self.params = Params(self.tmpdir.name)
    with patch.object(ui_state_module, "Params", return_value=self.params):
      self.ui = object.__new__(UIState)
      self.ui._initialize()

  def tearDown(self) -> None:
    self.tmpdir.cleanup()

  def test_chestnut_alert_keys_precomputed(self) -> None:
    expected = tuple(k for k, a in OFFROAD_ALERTS.items() if k.startswith("Offroad_Chestnut") and a["severity"] >= 0)
    assert CHESTNUT_ALERT_KEYS == expected

  def test_unchanged_background_tick_skips_disk_reads(self) -> None:
    self.params.put("CarParamsPersistent", _make_car_params(brand="honda", op_long=True), block=True)
    self.params.put("NavDestination", {"latitude": 32.7, "longitude": -117.1}, block=True)
    self.params.put_bool("IsMetric", True, block=True)
    self.params.put_bool("RecordAudio", True, block=True)

    self.ui.update_params(force=False)
    assert self.ui.CP is not None
    assert self.ui.CP.brand == "honda"
    assert self.ui.has_longitudinal_control is True
    assert self.ui.is_metric is True
    assert self.ui.nav_destination_set is True

    with (
      patch.object(self.params, "get", wraps=self.params.get) as mock_get,
      patch.object(self.params, "get_bool", wraps=self.params.get_bool) as mock_get_bool,
      patch.object(ui_state_module.messaging, "log_from_bytes", wraps=ui_state_module.messaging.log_from_bytes) as mock_log,
    ):
      self.ui.update_params(force=False)
      mock_get.assert_not_called()
      mock_get_bool.assert_not_called()
      mock_log.assert_not_called()

  def test_unrelated_param_write_skips_car_params_and_nav_json(self) -> None:
    self.params.put("CarParamsPersistent", _make_car_params(brand="toyota", op_long=True), block=True)
    self.params.put("NavDestination", {"latitude": 32.7, "longitude": -117.1}, block=True)
    self.params.put_bool("IsMetric", False, block=True)

    self.ui.update_params(force=False)
    assert self.ui.is_metric is False
    assert self.ui.nav_destination_set is True

    prev_dir_stat = self.ui._params_dir_stat
    self.params.put_bool("IsMetric", True, block=True)
    _bump_dir_mtime_if_unchanged(self.ui._params_dir, prev_dir_stat)

    with (
      patch.object(ui_state_module.messaging, "log_from_bytes", wraps=ui_state_module.messaging.log_from_bytes) as mock_log,
      patch("openpilot.common.params.json.loads", side_effect=AssertionError("json.loads should not be called")),
    ):
      self.ui.update_params(force=False)
      assert self.ui.is_metric is True
      assert self.ui.nav_destination_set is True
      mock_log.assert_not_called()

  def test_car_params_updates_and_alpha_longitudinal_toggle(self) -> None:
    cp_bytes_v1 = _make_car_params(brand="toyota", alpha_long_available=True, op_long=False)
    self.params.put("CarParamsPersistent", cp_bytes_v1, block=True)
    self.params.put_bool("AlphaLongitudinalEnabled", False, block=True)

    self.ui.update_params(force=False)
    assert self.ui.CP is not None
    assert self.ui.CP.brand == "toyota"
    assert self.ui.has_longitudinal_control is False

    # Toggling AlphaLongitudinalEnabled updates has_longitudinal_control without re-deserializing CarParams
    prev_dir_stat = self.ui._params_dir_stat
    self.params.put_bool("AlphaLongitudinalEnabled", True, block=True)
    _bump_dir_mtime_if_unchanged(self.ui._params_dir, prev_dir_stat)
    with patch.object(ui_state_module.messaging, "log_from_bytes", wraps=ui_state_module.messaging.log_from_bytes) as mock_log:
      self.ui.update_params(force=False)
      assert self.ui.has_longitudinal_control is True
      mock_log.assert_not_called()

    # Re-writing identical CarParamsPersistent bytes (new inode/mtime) skips deserialization
    prev_dir_stat = self.ui._params_dir_stat
    self.params.put("CarParamsPersistent", cp_bytes_v1, block=True)
    _bump_dir_mtime_if_unchanged(self.ui._params_dir, prev_dir_stat)
    with patch.object(ui_state_module.messaging, "log_from_bytes", wraps=ui_state_module.messaging.log_from_bytes) as mock_log:
      self.ui.update_params(force=False)
      mock_log.assert_not_called()

    # Writing new CarParamsPersistent bytes deserializes and updates CP + has_longitudinal_control
    prev_dir_stat = self.ui._params_dir_stat
    cp_bytes_v2 = _make_car_params(brand="hyundai", alpha_long_available=False, op_long=False)
    self.params.put("CarParamsPersistent", cp_bytes_v2, block=True)
    _bump_dir_mtime_if_unchanged(self.ui._params_dir, prev_dir_stat)
    with patch.object(ui_state_module.messaging, "log_from_bytes", wraps=ui_state_module.messaging.log_from_bytes) as mock_log:
      self.ui.update_params(force=False)
      mock_log.assert_called_once()
      assert self.ui.CP is not None
      assert self.ui.CP.brand == "hyundai"
      assert self.ui.has_longitudinal_control is False

  def test_absent_car_params_keeps_cp_unchanged(self) -> None:
    self.ui.update_params(force=False)
    assert self.ui.CP is None

    prev_dir_stat = self.ui._params_dir_stat
    self.params.put("CarParamsPersistent", _make_car_params(brand="ford"), block=True)
    _bump_dir_mtime_if_unchanged(self.ui._params_dir, prev_dir_stat)
    self.ui.update_params(force=False)
    assert self.ui.CP is not None
    assert self.ui.CP.brand == "ford"

    prev_dir_stat = self.ui._params_dir_stat
    self.params.remove("CarParamsPersistent")
    _bump_dir_mtime_if_unchanged(self.ui._params_dir, prev_dir_stat)
    self.ui.update_params(force=False)
    assert self.ui.CP is not None
    assert self.ui.CP.brand == "ford"
    assert self.ui._car_params_stat is None

  def test_started_transitions_update_recording_audio_without_disk_reads(self) -> None:
    self.params.put_bool("RecordAudio", True, block=True)
    self.ui.started = False
    self.ui.update_params(force=False)
    assert self.ui.recording_audio is False

    with (
      patch.object(self.params, "get", wraps=self.params.get) as mock_get,
      patch.object(self.params, "get_bool", wraps=self.params.get_bool) as mock_get_bool,
    ):
      self.ui.started = True
      self.ui.update_params(force=False)
      assert self.ui.recording_audio is True

      self.ui.started = False
      self.ui.update_params(force=False)
      assert self.ui.recording_audio is False

      mock_get.assert_not_called()
      mock_get_bool.assert_not_called()

  def test_synchronous_update_params_reads_fresh_without_usb_polling(self) -> None:
    self.params.put("CarParamsPersistent", _make_car_params(brand="toyota"), block=True)
    self.params.put_bool("IsMetric", False, block=True)
    self.ui.update_params(force=False)
    assert self.ui.is_metric is False

    # Write param while preserving cached dir stat to verify force=True bypasses mtime gate
    self.params.put_bool("IsMetric", True, block=True)
    st = os.stat(self.ui._params_dir)
    self.ui._params_dir_stat = (st.st_mtime_ns, st.st_ino)

    with (
      patch.object(ui_state_module, "cable_connected", side_effect=AssertionError("USB polling should not run in update_params")),
      patch.object(ui_state_module, "get_usb_state", side_effect=AssertionError("USB polling should not run in update_params")),
      patch.object(ui_state_module.messaging, "log_from_bytes", wraps=ui_state_module.messaging.log_from_bytes) as mock_log,
    ):
      self.ui.update_params()
      assert self.ui.is_metric is True
      mock_log.assert_not_called()

  def test_nav_destination_removal_clears_flag(self) -> None:
    self.params.put("NavDestination", {"latitude": 32.7, "longitude": -117.1}, block=True)
    self.ui.update_params(force=False)
    assert self.ui.nav_destination_set is True

    prev_dir_stat = self.ui._params_dir_stat
    self.params.remove("NavDestination")
    _bump_dir_mtime_if_unchanged(self.ui._params_dir, prev_dir_stat)
    self.ui.update_params(force=False)
    assert self.ui.nav_destination_set is False
    assert self.ui._nav_destination_stat is None

  def test_oserror_on_stat_clears_cache_and_falls_back(self) -> None:
    self.params.put("CarParamsPersistent", _make_car_params(brand="toyota"), block=True)
    self.params.put_bool("IsMetric", False, block=True)
    self.ui.update_params(force=False)
    assert self.ui._params_dir_stat is not None
    assert self.ui._car_params_stat is not None

    self.params.put_bool("IsMetric", True, block=True)
    self.params.put("CarParamsPersistent", _make_car_params(brand="subaru"), block=True)

    with patch.object(ui_state_module.os, "stat", side_effect=OSError("stat failed")):
      self.ui.update_params(force=False)

    assert self.ui._params_dir_stat is None
    assert self.ui._car_params_stat is None
    assert self.ui.is_metric is True
    assert self.ui.CP is not None
    assert self.ui.CP.brand == "subaru"

  def test_update_usb_state_transitions(self) -> None:
    now = 100.0
    with (
      patch.object(ui_state_module.time, "monotonic", side_effect=lambda: now),
      patch.object(ui_state_module, "cable_connected", return_value=True),
      patch.object(ui_state_module, "get_usb_state", return_value=[]),
    ):
      self.ui._update_usb_state()
      assert self.ui.usb_connected is True
      assert self.ui.usb_unknown is False

      now += 10.5
      self.ui._update_usb_state()
      assert self.ui.usb_unknown is True
      assert self.ui.usb_connected_ts is None

    with (
      patch.object(ui_state_module.time, "monotonic", side_effect=lambda: now),
      patch.object(ui_state_module, "cable_connected", return_value=False),
    ):
      self.ui._update_usb_state()
      assert self.ui.usb_connected is True
      assert self.ui.usb_disconnected_ts == now

      now += PARAM_UPDATE_TIME + 0.05
      self.ui._update_usb_state()
      assert self.ui.usb_connected is False
      assert self.ui.usb_unknown is False
