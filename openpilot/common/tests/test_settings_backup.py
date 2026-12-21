import datetime
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openpilot.common.hardware.hw import Paths
from openpilot.common.params import ParamKeyType, Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.common.settings_backup import (
  ALLOWED_SETTINGS_KEYS,
  BLOCKED_SETTINGS_KEYS,
  MAX_BACKUP_BYTES,
  SCHEMA_VERSION,
  SettingsBackupError,
  create_settings_backup,
  format_backup_timestamp,
  get_backup_path,
  load_settings_backup,
  read_backup_metadata,
  restore_settings_backup,
  validate_backup_bytes,
)


ALL_SENSITIVE_AND_DEVICE_KEYS = (
  "DongleId",
  "HardwareSerial",
  "CalibrationParams",
  "SecOCKey",
  "AccessToken",
  "AssistNowToken",
  "LiveDelay",
  "LiveParametersV2",
  "LiveTorqueParameters",
  "CarParamsPersistent",
  "CarParamsPrevRoute",
  "PairingEmail",
  "PairingProvider",
  "PrimeType",
  "RecordFrontLock",
  "AlwaysOnDMLock",
)


class TestSettingsBackup(unittest.TestCase):
  def test_allowlist_and_blocklist_match_params_types(self):
    with OpenpilotPrefix():
      params = Params()
      for key, expected_type in ALLOWED_SETTINGS_KEYS.items():
        assert key not in BLOCKED_SETTINGS_KEYS
        assert params.get_type(key) == expected_type

      for key in ALL_SENSITIVE_AND_DEVICE_KEYS:
        assert key in BLOCKED_SETTINGS_KEYS
        assert key not in ALLOWED_SETTINGS_KEYS

  def test_backup_and_restore_roundtrip_under_persist_root(self):
    with OpenpilotPrefix():
      params = Params()
      expected_values: dict[str, bool | int | str] = {
        "OpenpilotEnabledToggle": True,
        "LongitudinalPersonality": 2,
        "InitialCruiseSpeedKph": 55,
        "DisengageOnAccelerator": True,
        "QuietMode": True,
        "DisplayBrightnessMode": 1,
        "IsLdwEnabled": True,
        "IsMetric": True,
        "LanguageSetting": "es",
        "AlwaysOnDM": True,
        "RecordFront": True,
        "RecordAudio": True,
        "NavigationEnabled": True,
        "GsmApn": "fast.t-mobile.com",
        "GsmMetered": False,
        "GsmRoaming": True,
        "NetworkMetered": True,
        "GithubUsername": "comma-driver",
        "GithubSshKeys": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey user@host",
        "SshEnabled": True,
        "AdbEnabled": True,
        "ShowDebugInfo": True,
        "AlphaLongitudinalEnabled": True,
      }
      assert set(expected_values) == set(ALLOWED_SETTINGS_KEYS)

      for k, v in expected_values.items():
        if ALLOWED_SETTINGS_KEYS[k] == ParamKeyType.BOOL:
          params.put_bool(k, bool(v), block=True)
        else:
          params.put(k, v, block=True)

      fixed_now = datetime.datetime(2026, 12, 21, 14, 15, 30, tzinfo=datetime.UTC)
      doc = create_settings_backup(
        params,
        openpilot_version="0.9.9-test",
        device_type="tizi",
        now=fixed_now,
      )

      expected_path = Path(Paths.persist_root()) / "comma" / "settings_backup.json"
      assert get_backup_path() == expected_path
      assert expected_path.is_file()
      assert expected_path.stat().st_size < MAX_BACKUP_BYTES
      assert doc.schema_version == SCHEMA_VERSION
      assert doc.created_at == "2026-12-21T14:15:30Z"
      assert doc.openpilot_version == "0.9.9-test"
      assert doc.device_type == "tizi"
      assert doc.params == expected_values

      meta = read_backup_metadata()
      assert meta is not None
      assert meta.param_count == len(expected_values)
      assert format_backup_timestamp(meta.created_at) == "Dec 21, 2026 14:15 UTC"

      # Wipe params (simulating /data reset) and restore
      params.clear_all()
      result = restore_settings_backup(params, release_channel=False)
      assert set(result.applied_keys) == set(expected_values)
      assert result.skipped_keys == ()

      for k, v in expected_values.items():
        if ALLOWED_SETTINGS_KEYS[k] == ParamKeyType.BOOL:
          assert params.get_bool(k) is v
        else:
          assert params.get(k) == v

  def test_sensitive_and_device_keys_rejected_on_export_and_import(self):
    with OpenpilotPrefix():
      params = Params()
      params.put_bool("IsMetric", True, block=True)
      params.put("DongleId", "deadbeef12345678", block=True)
      params.put("HardwareSerial", "SERIAL9999", block=True)
      params.put("CalibrationParams", b"calib-bytes", block=True)
      params.put("SecOCKey", "super-secret-secoc-key", block=True)
      params.put("AccessToken", "secret-access-token", block=True)
      params.put("AssistNowToken", "secret-assistnow-token", block=True)
      params.put("LiveDelay", b"live-delay-bytes", block=True)
      params.put("LiveParametersV2", b"live-params-bytes", block=True)
      params.put("LiveTorqueParameters", b"live-torque-bytes", block=True)
      params.put("CarParamsPersistent", b"car-params-bytes", block=True)
      params.put("CarParamsPrevRoute", b"car-params-prev-bytes", block=True)
      params.put("PairingEmail", "driver@example.com", block=True)
      params.put("PairingProvider", "github", block=True)
      params.put("PrimeType", 2, block=True)
      params.put_bool("RecordFrontLock", True, block=True)
      params.put_bool("AlwaysOnDMLock", True, block=True)

      doc = create_settings_backup(params, openpilot_version="0.9.9", device_type="tizi")
      raw_text = (Path(Paths.persist_root()) / "comma" / "settings_backup.json").read_text(encoding="utf-8")

      # None of the blocked keys or their values may appear in the exported backup
      for key in ALL_SENSITIVE_AND_DEVICE_KEYS:
        assert key not in doc.params
        assert key not in raw_text
      assert "deadbeef12345678" not in raw_text
      assert "super-secret-secoc-key" not in raw_text
      assert "secret-access-token" not in raw_text
      assert "driver@example.com" not in raw_text

      # Every blocked key must be rejected on import without mutating any Param
      params.put_bool("IsMetric", False, block=True)
      with tempfile.TemporaryDirectory() as tmp:
        for key in ALL_SENSITIVE_AND_DEVICE_KEYS:
          bad_path = Path(tmp) / f"bad_{key}.json"
          bad_payload = {
            "schema_version": SCHEMA_VERSION,
            "created_at": "2026-12-21T14:15:30Z",
            "openpilot_version": "0.9.9",
            "device_type": "tizi",
            "params": {
              "IsMetric": True,
              key: "injected" if key not in ("PrimeType", "RecordFrontLock", "AlwaysOnDMLock") else True,
            },
          }
          bad_path.write_text(json.dumps(bad_payload), encoding="utf-8")
          with self.assertRaises(SettingsBackupError) as ctx:
            restore_settings_backup(params, path=bad_path, release_channel=False)
          assert key in str(ctx.exception)
          # Ensure no partial write occurred
          assert params.get_bool("IsMetric") is False

  def test_release_channel_skips_development_only_keys(self):
    with OpenpilotPrefix():
      params = Params()
      params.put_bool("IsMetric", True, block=True)
      params.put_bool("AlphaLongitudinalEnabled", True, block=True)
      params.put("GsmApn", "internet", block=True)

      create_settings_backup(params, openpilot_version="0.9.9", device_type="mici")
      params.clear_all()

      result = restore_settings_backup(params, release_channel=True)
      assert "AlphaLongitudinalEnabled" in result.skipped_keys
      assert "AlphaLongitudinalEnabled" not in result.applied_keys
      assert "IsMetric" in result.applied_keys
      assert "GsmApn" in result.applied_keys
      assert params.get_bool("AlphaLongitudinalEnabled") is False
      assert params.get_bool("IsMetric") is True
      assert params.get("GsmApn") == "internet"

  def test_fleet_locks_preserved_on_restore(self):
    with OpenpilotPrefix():
      params = Params()
      params.put_bool("RecordFront", False, block=True)
      params.put_bool("AlwaysOnDM", False, block=True)
      params.put_bool("QuietMode", True, block=True)
      create_settings_backup(params, openpilot_version="0.9.9", device_type="tizi")

      # Device has fleet locks active
      params.put_bool("RecordFrontLock", True, block=True)
      params.put_bool("RecordFront", True, block=True)
      params.put_bool("AlwaysOnDMLock", True, block=True)
      params.put_bool("AlwaysOnDM", True, block=True)
      params.put_bool("QuietMode", False, block=True)

      result = restore_settings_backup(params, release_channel=False)
      assert "RecordFront" in result.skipped_keys
      assert "AlwaysOnDM" in result.skipped_keys
      assert "QuietMode" in result.applied_keys
      assert params.get_bool("RecordFront") is True
      assert params.get_bool("AlwaysOnDM") is True
      assert params.get_bool("QuietMode") is True

  def test_invalid_backups_fail_cleanly_without_partial_writes(self):
    with OpenpilotPrefix():
      params = Params()
      params.put_bool("IsMetric", False, block=True)

      invalid_payloads: list[bytes] = [
        b"{not json",
        b"\xff\xfeinvalid utf8",
        json.dumps({"schema_version": 99, "created_at": "2026-12-21T00:00:00Z", "params": {}}).encode(),
        json.dumps({"schema_version": True, "created_at": "2026-12-21T00:00:00Z", "params": {}}).encode(),
        json.dumps({"schema_version": 1, "created_at": "2026-12-21T00:00:00Z", "params": {"UnknownKey": True}}).encode(),
        # bool is a subclass of int in Python; must be rejected for INT params
        json.dumps({
          "schema_version": 1,
          "created_at": "2026-12-21T00:00:00Z",
          "params": {"IsMetric": True, "LongitudinalPersonality": True},
        }).encode(),
        # int must be rejected for BOOL params
        json.dumps({
          "schema_version": 1,
          "created_at": "2026-12-21T00:00:00Z",
          "params": {"IsMetric": 1},
        }).encode(),
        # null byte in STRING must be rejected
        json.dumps({
          "schema_version": 1,
          "created_at": "2026-12-21T00:00:00Z",
          "params": {"GsmApn": "bad\x00apn"},
        }).encode(),
        # oversized payload > 64 KiB
        json.dumps({
          "schema_version": 1,
          "created_at": "2026-12-21T00:00:00Z",
          "params": {"GithubSshKeys": "A" * (MAX_BACKUP_BYTES + 100)},
        }).encode(),
      ]

      with tempfile.TemporaryDirectory() as tmp:
        for idx, raw in enumerate(invalid_payloads):
          p = Path(tmp) / f"invalid_{idx}.json"
          p.write_bytes(raw)
          with self.assertRaises(SettingsBackupError):
            validate_backup_bytes(raw)
          with self.assertRaises(SettingsBackupError):
            restore_settings_backup(params, path=p, release_channel=False)
          assert params.get_bool("IsMetric") is False

      # Missing file
      with self.assertRaises(SettingsBackupError):
        load_settings_backup(Path(Paths.persist_root()) / "comma" / "does_not_exist.json")

      # Oversized export blocked
      params.put("GithubSshKeys", "B" * (MAX_BACKUP_BYTES + 1024), block=True)
      with self.assertRaises(SettingsBackupError):
        create_settings_backup(params, openpilot_version="0.9.9", device_type="tizi")

  def test_read_backup_metadata_returns_none_for_corrupt_file(self):
    with tempfile.TemporaryDirectory() as tmp:
      bad = Path(tmp) / "settings_backup.json"
      bad.write_text("{corrupt", encoding="utf-8")
      assert read_backup_metadata(bad) is None
      assert read_backup_metadata(Path(tmp) / "missing.json") is None

  def test_restore_uses_build_metadata_release_channel_by_default(self):
    with OpenpilotPrefix():
      params = Params()
      params.put_bool("AlphaLongitudinalEnabled", True, block=True)
      params.put_bool("QuietMode", True, block=True)
      create_settings_backup(params, openpilot_version="0.9.9", device_type="tizi")
      params.clear_all()

      fake_meta = mock.Mock(release_channel=True)
      with mock.patch("openpilot.common.settings_backup.get_build_metadata", return_value=fake_meta):
        res = restore_settings_backup(params)
      assert "AlphaLongitudinalEnabled" in res.skipped_keys
      assert "QuietMode" in res.applied_keys


if __name__ == "__main__":
  unittest.main()
