import unittest
from unittest import mock

from openpilot.cereal import log
from openpilot.common.esim.base import WEBBING_ICCID_PREFIX
from openpilot.common.hardware.comma import hardware
from openpilot.common.hardware.comma.hardware import HardwareComma
from openpilot.common.parameterized import parameterized
from openpilot.common.test import OpenpilotTestCase

NetworkType = log.DeviceState.NetworkType


class TestHardwareCommaNetworkMetered(OpenpilotTestCase):
  def setup_method(self):
    self.hw = HardwareComma()

  @parameterized.expand([
    ("metered", {"ssid": "net", "id_str": "1"}, True),
    ("unmetered", {"ssid": "net", "id_str": "2"}, False),
    ("automatic", {"ssid": "net", "id_str": "0"}, False),
    ("not_set", {"ssid": "net"}, False),
    ("malformed", {"ssid": "net", "id_str": "yes"}, False),
    ("no_status", {}, False),
  ])
  def test_wifi_follows_wpa_supplicant_id_str(self, _name, status, expected):
    with mock.patch.object(hardware, "wpa_supplicant_cmd", return_value=status) as cmd:
      assert self.hw.get_network_metered(NetworkType.wifi) is expected
      cmd.assert_called_once_with("STATUS")

  @parameterized.expand([(FileNotFoundError,), (ConnectionRefusedError,), (TimeoutError,)])
  def test_wifi_without_wpa_supplicant_is_not_metered(self, error):
    with mock.patch.object(hardware, "wpa_supplicant_cmd", side_effect=error):
      assert self.hw.get_network_metered(NetworkType.wifi) is False

  @parameterized.expand([
    ("timeout", TimeoutError()),
    ("gone", ConnectionRefusedError()),
    ("failed", {}),
    ("joining", {"wpa_state": "4WAY_HANDSHAKE", "ssid": "net"}),
  ])
  def test_wifi_keeps_the_last_known_value(self, _name, unknown):
    for id_str, metered in (("1", True), ("2", False)):
      known = {"wpa_state": "COMPLETED", "id_str": id_str}
      with mock.patch.object(hardware, "wpa_supplicant_cmd", side_effect=[known, unknown, unknown, known]):
        assert [self.hw.get_network_metered(NetworkType.wifi) for _ in range(4)] == [metered] * 4

  def test_wifi_last_known_value_ends_with_the_next_network(self):
    statuses = [{"wpa_state": "COMPLETED", "id_str": "1"}, TimeoutError(), {"wpa_state": "COMPLETED", "ssid": "other"}, TimeoutError()]
    with mock.patch.object(hardware, "wpa_supplicant_cmd", side_effect=statuses):
      assert [self.hw.get_network_metered(NetworkType.wifi) for _ in range(4)] == [True, True, False, False]

  def test_wifi_change_is_seen_at_once_without_subprocesses(self):
    with (mock.patch.object(hardware, "wpa_supplicant_cmd", side_effect=[{"id_str": "1"}, {"id_str": "2"}]),
          mock.patch.object(hardware.subprocess, "run") as run, mock.patch.object(hardware.subprocess, "check_output") as check_output):
      assert self.hw.get_network_metered(NetworkType.wifi) is True
      assert self.hw.get_network_metered(NetworkType.wifi) is False
      run.assert_not_called()
      check_output.assert_not_called()

  def test_cellular_and_non_wifi_semantics_unchanged(self):
    # Webbing SIM always metered
    with mock.patch.object(self.hw, "get_modem_state", return_value={"iccid": f"{WEBBING_ICCID_PREFIX}12345"}):
      assert self.hw.get_network_metered(NetworkType.cell4G) is True

    # Non-webbing SIM follows GsmMetered param
    mock_params = mock.MagicMock()
    mock_params.get_bool.return_value = False
    with mock.patch.object(self.hw, "get_modem_state", return_value={"iccid": "0000000000"}):
      with mock.patch("openpilot.common.params.Params", return_value=mock_params):
        assert self.hw.get_network_metered(NetworkType.cell5G) is False
        mock_params.get_bool.assert_called_once_with("GsmMetered")

    assert self.hw.get_network_metered(NetworkType.ethernet) is False
    assert self.hw.get_network_metered(NetworkType.none) is False


if __name__ == "__main__":
  unittest.main()
