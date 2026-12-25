import datetime
import json
import tempfile
import unittest
from pathlib import Path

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


REMOVED_KEYS = (
  "GithubUsername",
  "GithubSshKeys",
  "SshEnabled",
  "AdbEnabled",
  "AlphaLongitudinalEnabled",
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
        "ShowDebugInfo": True,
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
      result = restore_settings_backup(params)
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
            restore_settings_backup(params, path=bad_path)
          assert key in str(ctx.exception)
          # Ensure no partial write occurred
          assert params.get_bool("IsMetric") is False

  def test_access_and_alpha_control_keys_are_not_backed_up(self):
    with OpenpilotPrefix():
      params = Params()
      params.put_bool("IsMetric", True, block=True)
      params.put("GithubUsername", "comma-driver", block=True)
      params.put("GithubSshKeys", "ssh-ed25519 AAAATestKey user@host", block=True)
      params.put_bool("SshEnabled", True, block=True)
      params.put_bool("AdbEnabled", True, block=True)
      params.put_bool("AlphaLongitudinalEnabled", True, block=True)

      doc = create_settings_backup(params, openpilot_version="0.9.9", device_type="tizi")
      raw_text = get_backup_path().read_text(encoding="utf-8")

      assert doc.params == {"IsMetric": True}
      for key in REMOVED_KEYS:
        assert key not in raw_text
      assert "comma-driver" not in raw_text

  def test_older_backup_skips_removed_keys_and_reports_them(self):
    with OpenpilotPrefix(), tempfile.TemporaryDirectory() as tmp:
      params = Params()
      path = Path(tmp) / "old.json"
      path.write_text(json.dumps({
        "schema_version": SCHEMA_VERSION,
        "created_at": "2026-12-21T14:15:30Z",
        "openpilot_version": "0.9.9",
        "device_type": "tizi",
        "params": {
          "IsMetric": True,
          "GithubUsername": "previous-owner",
          "GithubSshKeys": "ssh-ed25519 AAAATestKey user@host",
          "SshEnabled": True,
          "AdbEnabled": True,
          "AlphaLongitudinalEnabled": True,
        },
      }), encoding="utf-8")

      result = restore_settings_backup(params, path=path)

      assert result.applied_keys == ("IsMetric",)
      assert set(result.skipped_keys) == set(REMOVED_KEYS)
      assert params.get_bool("IsMetric") is True
      for key in ("SshEnabled", "AdbEnabled", "AlphaLongitudinalEnabled"):
        assert params.get_bool(key) is False
      assert params.get("GithubUsername") is None
      assert params.get("GithubSshKeys") is None

  def test_unknown_keys_are_skipped_instead_of_discarding_the_backup(self):
    with OpenpilotPrefix(), tempfile.TemporaryDirectory() as tmp:
      params = Params()
      path = Path(tmp) / "newer.json"
      path.write_text(json.dumps({
        "schema_version": SCHEMA_VERSION,
        "created_at": "2026-12-21T14:15:30Z",
        "openpilot_version": "1.0.0",
        "device_type": "tizi",
        "params": {"IsMetric": True, "SomeNewerPreference": 3},
      }), encoding="utf-8")

      metadata = read_backup_metadata(path)
      assert metadata is not None
      assert metadata.param_count == 1

      result = restore_settings_backup(params, path=path)
      assert result.applied_keys == ("IsMetric",)
      assert result.skipped_keys == ("SomeNewerPreference",)
      assert params.get_bool("IsMetric") is True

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

      result = restore_settings_backup(params)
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
          "params": {"GsmApn": "A" * (MAX_BACKUP_BYTES + 100)},
        }).encode(),
      ]

      with tempfile.TemporaryDirectory() as tmp:
        for idx, raw in enumerate(invalid_payloads):
          p = Path(tmp) / f"invalid_{idx}.json"
          p.write_bytes(raw)
          with self.assertRaises(SettingsBackupError):
            validate_backup_bytes(raw)
          with self.assertRaises(SettingsBackupError):
            restore_settings_backup(params, path=p)
          assert params.get_bool("IsMetric") is False

      # Missing file
      with self.assertRaises(SettingsBackupError):
        load_settings_backup(Path(Paths.persist_root()) / "comma" / "does_not_exist.json")

      # Oversized export blocked
      params.put("GsmApn", "B" * (MAX_BACKUP_BYTES + 1024), block=True)
      with self.assertRaises(SettingsBackupError):
        create_settings_backup(params, openpilot_version="0.9.9", device_type="tizi")

  def test_read_backup_metadata_returns_none_for_corrupt_file(self):
    with tempfile.TemporaryDirectory() as tmp:
      bad = Path(tmp) / "settings_backup.json"
      bad.write_text("{corrupt", encoding="utf-8")
      assert read_backup_metadata(bad) is None
      assert read_backup_metadata(Path(tmp) / "missing.json") is None

if __name__ == "__main__":
  unittest.main()
