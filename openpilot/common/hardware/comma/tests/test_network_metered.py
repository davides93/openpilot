import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from openpilot.cereal import log
from openpilot.common.esim.base import WEBBING_ICCID_PREFIX
from openpilot.common.hardware.comma import hardware
from openpilot.common.hardware.comma.hardware import HardwareComma
from openpilot.common.test import OpenpilotTestCase

NetworkType = log.DeviceState.NetworkType


def _write_profile(path: Path, ssid: str, metered: int | str | None = None) -> Path:
  lines = ["[connection]", "id=test", "type=wifi"]
  if metered is not None:
    lines.append(f"metered={metered}")
  lines.extend(["", "[wifi]", f"ssid={ssid}", ""])
  path.write_text("\n".join(lines), encoding="utf-8")
  return path


class TestHardwareCommaNetworkMetered(OpenpilotTestCase):
  def setup_method(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.run_dir = Path(self._tmp.name) / "run_nm"
    self.data_dir = Path(self._tmp.name) / "data_nm"
    self.run_dir.mkdir()
    self.data_dir.mkdir()
    self.hw = HardwareComma()

    self.subprocess_calls: list[list[str]] = []
    self._real_run = subprocess.run

  def teardown_method(self):
    self._tmp.cleanup()

  def _fake_sudo_run(self, cmd, *args, delay: float = 0.0, **kwargs):
    assert isinstance(cmd, list), "batched sudo must pass explicit argument list"
    assert not kwargs.get("shell", False), "batched sudo must not use shell=True"
    assert cmd[0] == "sudo", f"expected sudo command, got {cmd}"
    self.subprocess_calls.append(list(cmd))
    if delay > 0:
      time.sleep(delay)
    # Run tar locally without requiring sudo in CI
    return self._real_run(cmd[1:], *args, **kwargs)

  def _patch_env(self, ssid: str = "TargetNet", delay: float = 0.0):
    def fake_run(cmd, *args, **kwargs):
      return self._fake_sudo_run(cmd, *args, delay=delay, **kwargs)

    self.enterContext(mock.patch.object(hardware, "NM_CONNECTION_DIRS", (str(self.run_dir), str(self.data_dir))))
    self.enterContext(mock.patch.object(hardware, "wpa_supplicant_cmd", return_value={"ssid": ssid}))
    self.enterContext(mock.patch.object(hardware.subprocess, "run", side_effect=fake_run))

  def test_cold_cache_50_profiles_single_sudo_and_warm_cache_zero_sudo(self):
    for i in range(49):
      _write_profile(self.data_dir / f"net_{i:02d}.nmconnection", ssid=f"OtherNet{i}", metered=2)
    _write_profile(self.data_dir / "net_49.nmconnection", ssid="TargetNet", metered=1)

    self._patch_env(ssid="TargetNet")

    # Cold start: 50 profiles must trigger at most 1 batched sudo subprocess
    assert self.hw.get_network_metered(NetworkType.wifi) is True
    assert len(self.subprocess_calls) == 1
    assert self.subprocess_calls[0][:7] == ["sudo", "tar", "-P", "-h", "-cf", "-", "--"]
    assert len(self.subprocess_calls[0]) == 7 + 50

    # Repeated warm calls: 0 additional sudo subprocesses
    for _ in range(10):
      assert self.hw.get_network_metered(NetworkType.wifi) is True
    assert len(self.subprocess_calls) == 1

  def test_modify_single_profile_refreshes_only_changed_file(self):
    for i in range(10):
      _write_profile(self.data_dir / f"other_{i}.nmconnection", ssid=f"Other{i}", metered=2)
    target = _write_profile(self.data_dir / "target.nmconnection", ssid="TargetNet", metered=1)

    self._patch_env(ssid="TargetNet")
    assert self.hw.get_network_metered(NetworkType.wifi) is True
    assert len(self.subprocess_calls) == 1

    # Rewrite target file via atomic rename (matching NetworkManager behavior)
    tmp_target = self.data_dir / ".target.tmp"
    _write_profile(tmp_target, ssid="TargetNet", metered=2)
    os.replace(tmp_target, target)

    assert self.hw.get_network_metered(NetworkType.wifi) is False
    assert len(self.subprocess_calls) == 2
    assert self.subprocess_calls[1][7:] == [str(target)]

    # Subsequent unchanged call uses cache
    assert self.hw.get_network_metered(NetworkType.wifi) is False
    assert len(self.subprocess_calls) == 2

  def test_delete_profile_evicts_cache_and_falls_back(self):
    target = _write_profile(self.data_dir / "target.nmconnection", ssid="TargetNet", metered=1)

    self._patch_env(ssid="TargetNet")
    assert self.hw.get_network_metered(NetworkType.wifi) is True
    assert str(target) in self.hw._nm_profile_cache
    assert len(self.subprocess_calls) == 1

    target.unlink()

    # Deleted file is evicted with 0 subprocesses and falls back to super() -> False for wifi
    assert self.hw.get_network_metered(NetworkType.wifi) is False
    assert str(target) not in self.hw._nm_profile_cache
    assert len(self.subprocess_calls) == 1

  def test_four_concurrent_threads_cold_cache_single_batched_read(self):
    for i in range(20):
      _write_profile(self.data_dir / f"p_{i:02d}.nmconnection", ssid=f"Net{i}", metered=1 if i == 19 else 2)

    self._patch_env(ssid="Net19", delay=0.05)

    barrier = threading.Barrier(4)
    results: list[bool] = []
    errors: list[Exception] = []
    lock = threading.Lock()

    def worker():
      try:
        barrier.wait()
        res = self.hw.get_network_metered(NetworkType.wifi)
        with lock:
          results.append(res)
      except Exception as e:
        with lock:
          errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
      t.start()
    for t in threads:
      t.join(timeout=5)

    assert not errors, f"unexpected worker errors: {errors}"
    assert results == [True, True, True, True]
    assert len(self.subprocess_calls) == 1

  def test_non_ascii_escaped_byte_list_ssid(self):
    # "WiFi-é" in UTF-8 bytes: 87, 105, 70, 105, 45, 195, 169
    _write_profile(self.data_dir / "utf8.nmconnection", ssid="87;105;70;105;45;195;169;", metered=1)

    self._patch_env(ssid=r"WiFi-\xc3\xa9")
    assert self.hw.get_network_metered(NetworkType.wifi) is True
    assert len(self.subprocess_calls) == 1

  def test_directory_precedence_run_before_data(self):
    _write_profile(self.run_dir / "wifi.nmconnection", ssid="DualNet", metered=2)
    _write_profile(self.data_dir / "wifi.nmconnection", ssid="DualNet", metered=1)

    self._patch_env(ssid="DualNet")
    assert self.hw.get_network_metered(NetworkType.wifi) is False

    # metered=0 in /run must break and fall back to super() (False), not continue to /data (True)
    tmp_run = self.run_dir / ".wifi.tmp"
    _write_profile(tmp_run, ssid="DualNet", metered=0)
    os.replace(tmp_run, self.run_dir / "wifi.nmconnection")
    assert self.hw.get_network_metered(NetworkType.wifi) is False

  def test_malformed_ini_and_invalid_metered_are_skipped_and_cached(self):
    (self.run_dir / "00_broken.nmconnection").write_text("[wifi\nnot valid ini", encoding="utf-8")
    _write_profile(self.run_dir / "01_bad_int.nmconnection", ssid="TargetNet", metered="not_an_int")
    _write_profile(self.data_dir / "02_valid.nmconnection", ssid="TargetNet", metered=1)

    self._patch_env(ssid="TargetNet")
    assert self.hw.get_network_metered(NetworkType.wifi) is True
    assert len(self.subprocess_calls) == 1

    # Malformed files must stay cached so subsequent calls spawn 0 subprocesses
    assert self.hw.get_network_metered(NetworkType.wifi) is True
    assert len(self.subprocess_calls) == 1

  def test_special_characters_in_filenames(self):
    tricky_name = "-my 'quoted' \"wifi\" $name; test.nmconnection"
    _write_profile(self.data_dir / tricky_name, ssid="TrickySSID", metered=1)

    self._patch_env(ssid="TrickySSID")
    assert self.hw.get_network_metered(NetworkType.wifi) is True
    assert len(self.subprocess_calls) == 1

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
