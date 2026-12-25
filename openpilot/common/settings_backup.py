from __future__ import annotations

import datetime
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from openpilot.common.hardware import HARDWARE
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import ParamKeyType, Params
from openpilot.common.utils import atomic_write
from openpilot.common.version import get_build_metadata

SCHEMA_VERSION = 1
MAX_BACKUP_BYTES = 64 * 1024  # 64 KiB cap to minimize /persist/ usage
BACKUP_SUBDIR = "comma"
BACKUP_FILENAME = "settings_backup.json"
USB_EXPORT_SETTINGS_DIR = "Settings"
USB_EXPORT_SETTINGS_PATH = f"{USB_EXPORT_SETTINGS_DIR}/{BACKUP_FILENAME}"

# Strict allowlist of portable PERSISTENT user preference keys from openpilot/common/params_keys.h
ALLOWED_SETTINGS_KEYS: dict[str, ParamKeyType] = {
  "OpenpilotEnabledToggle": ParamKeyType.BOOL,
  "LongitudinalPersonality": ParamKeyType.INT,
  "InitialCruiseSpeedKph": ParamKeyType.INT,
  "DisengageOnAccelerator": ParamKeyType.BOOL,
  "QuietMode": ParamKeyType.BOOL,
  "DisplayBrightnessMode": ParamKeyType.INT,
  "IsLdwEnabled": ParamKeyType.BOOL,
  "IsMetric": ParamKeyType.BOOL,
  "LanguageSetting": ParamKeyType.STRING,
  "AlwaysOnDM": ParamKeyType.BOOL,
  "RecordFront": ParamKeyType.BOOL,
  "RecordAudio": ParamKeyType.BOOL,
  "NavigationEnabled": ParamKeyType.BOOL,
  "GsmApn": ParamKeyType.STRING,
  "GsmMetered": ParamKeyType.BOOL,
  "GsmRoaming": ParamKeyType.BOOL,
  "NetworkMetered": ParamKeyType.BOOL,
  "ShowDebugInfo": ParamKeyType.BOOL,
}

# Sensitive, device-bound, fleet-locked, and calibration keys that must never be exported or imported
BLOCKED_SETTINGS_KEYS: frozenset[str] = frozenset({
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
})

assert BLOCKED_SETTINGS_KEYS.isdisjoint(ALLOWED_SETTINGS_KEYS), "Allowed and blocked settings keys must be disjoint"


class SettingsBackupError(ValueError):
  """Raised when creating, validating, or restoring a settings backup fails."""


class SettingsBackupNotFoundError(SettingsBackupError):
  """Raised when there is no settings backup file at all."""


class ParamsStore(Protocol):
  def get(self, key: str, block: bool = False, return_default: bool = False) -> Any: ...
  def get_bool(self, key: str, block: bool = False) -> bool: ...
  def put(self, key: str, dat: Any, block: bool = False) -> None: ...
  def put_bool(self, key: str, val: bool, block: bool = False) -> None: ...


@dataclass(frozen=True)
class BackupMetadata:
  schema_version: int
  created_at: str
  openpilot_version: str
  device_type: str
  param_count: int
  path: Path | None = None
  size_bytes: int = 0


@dataclass(frozen=True)
class BackupDocument:
  schema_version: int
  created_at: str
  openpilot_version: str
  device_type: str
  params: dict[str, bool | int | str]
  path: Path | None = None
  size_bytes: int = 0
  skipped_keys: tuple[str, ...] = ()

  @property
  def metadata(self) -> BackupMetadata:
    return BackupMetadata(
      schema_version=self.schema_version,
      created_at=self.created_at,
      openpilot_version=self.openpilot_version,
      device_type=self.device_type,
      param_count=len(self.params),
      path=self.path,
      size_bytes=self.size_bytes,
    )


@dataclass(frozen=True)
class RestoreResult:
  applied_keys: tuple[str, ...]
  skipped_keys: tuple[str, ...]
  metadata: BackupMetadata


def get_backup_path(persist_root: Path | str | None = None) -> Path:
  root = Path(persist_root) if persist_root is not None else Path(Paths.persist_root())
  return root / BACKUP_SUBDIR / BACKUP_FILENAME


def _is_valid_value_for_type(value: Any, expected_type: ParamKeyType) -> bool:
  if expected_type == ParamKeyType.BOOL:
    return isinstance(value, bool)
  if expected_type == ParamKeyType.INT:
    return isinstance(value, int) and not isinstance(value, bool)
  if expected_type == ParamKeyType.STRING:
    return isinstance(value, str) and "\x00" not in value
  return False


def _expected_type_name(expected_type: ParamKeyType) -> str:
  if expected_type == ParamKeyType.BOOL:
    return "BOOL"
  if expected_type == ParamKeyType.INT:
    return "INT"
  if expected_type == ParamKeyType.STRING:
    return "STRING"
  return str(expected_type)


def validate_backup_bytes(raw: bytes, path: Path | None = None) -> BackupDocument:
  """Validate a raw UTF-8 JSON settings backup payload without mutating Params."""
  if len(raw) > MAX_BACKUP_BYTES:
    raise SettingsBackupError(f"Settings backup exceeds maximum size of {MAX_BACKUP_BYTES} bytes ({len(raw)} bytes).")

  try:
    text = raw.decode("utf-8")
  except UnicodeDecodeError as e:
    raise SettingsBackupError("Settings backup is not valid UTF-8.") from e

  try:
    payload = json.loads(text)
  except json.JSONDecodeError as e:
    raise SettingsBackupError(f"Settings backup contains invalid JSON: {e.msg}.") from e

  if not isinstance(payload, dict):
    raise SettingsBackupError("Settings backup must be a JSON object.")

  schema_version = payload.get("schema_version")
  if isinstance(schema_version, bool) or not isinstance(schema_version, int):
    raise SettingsBackupError("Settings backup is missing a valid integer schema_version.")
  if schema_version != SCHEMA_VERSION:
    raise SettingsBackupError(f"Unsupported settings backup schema_version: {schema_version} (expected {SCHEMA_VERSION}).")

  created_at = payload.get("created_at", "")
  if not isinstance(created_at, str) or not created_at.strip():
    raise SettingsBackupError("Settings backup is missing a valid created_at timestamp.")

  openpilot_version = payload.get("openpilot_version", "")
  if not isinstance(openpilot_version, str):
    raise SettingsBackupError("Settings backup openpilot_version must be a string.")

  device_type = payload.get("device_type", "")
  if not isinstance(device_type, str):
    raise SettingsBackupError("Settings backup device_type must be a string.")

  raw_params = payload.get("params")
  if not isinstance(raw_params, dict):
    raise SettingsBackupError("Settings backup params field must be a JSON object.")

  validated_params: dict[str, bool | int | str] = {}
  skipped_keys: list[str] = []
  for key, value in raw_params.items():
    if not isinstance(key, str):
      raise SettingsBackupError("Settings backup contains a non-string parameter key.")
    if key in BLOCKED_SETTINGS_KEYS:
      raise SettingsBackupError(f"Blocked sensitive or device-specific key is not allowed in backup: {key}.")
    expected_type = ALLOWED_SETTINGS_KEYS.get(key)
    if expected_type is None:
      # Written by another version: ignore it and report it, keep the rest of the backup usable
      skipped_keys.append(key)
      continue
    if not _is_valid_value_for_type(value, expected_type):
      raise SettingsBackupError(
        f"Invalid value type for '{key}': expected {_expected_type_name(expected_type)}, got {type(value).__name__}."
      )
    validated_params[key] = value

  return BackupDocument(
    schema_version=schema_version,
    created_at=created_at,
    openpilot_version=openpilot_version,
    device_type=device_type,
    params=validated_params,
    path=path,
    size_bytes=len(raw),
    skipped_keys=tuple(skipped_keys),
  )


def create_settings_backup(
  params: ParamsStore | None = None,
  path: Path | str | None = None,
  *,
  openpilot_version: str | None = None,
  device_type: str | None = None,
  now: datetime.datetime | None = None,
) -> BackupDocument:
  """Collect allowlisted user preferences and atomically write a versioned JSON backup."""
  store: ParamsStore = params if params is not None else Params()
  target_path = Path(path) if path is not None else get_backup_path()

  exported_params: dict[str, bool | int | str] = {}
  for key, expected_type in ALLOWED_SETTINGS_KEYS.items():
    if key in BLOCKED_SETTINGS_KEYS:
      continue
    val = store.get(key)
    if val is None:
      continue
    if not _is_valid_value_for_type(val, expected_type):
      continue
    exported_params[key] = val

  timestamp = (now if now is not None else datetime.datetime.now(datetime.UTC)).astimezone(datetime.UTC)
  created_at = timestamp.replace(microsecond=0).isoformat().replace("+00:00", "Z")

  if openpilot_version is None:
    try:
      openpilot_version = get_build_metadata().openpilot.version
    except Exception:
      openpilot_version = str(store.get("Version") or "unknown")

  if device_type is None:
    try:
      device_type = str(HARDWARE.get_device_type())
    except Exception:
      device_type = "unknown"

  payload = {
    "schema_version": SCHEMA_VERSION,
    "created_at": created_at,
    "openpilot_version": openpilot_version,
    "device_type": device_type,
    "params": exported_params,
  }
  encoded = (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
  if len(encoded) > MAX_BACKUP_BYTES:
    raise SettingsBackupError(f"Settings backup exceeds maximum size of {MAX_BACKUP_BYTES} bytes ({len(encoded)} bytes).")

  # Re-validate serialized bytes before writing to guarantee output contract
  doc = validate_backup_bytes(encoded, path=target_path)

  try:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_write(str(target_path), mode="wb", overwrite=True) as f:
      f.write(encoded)
      f.flush()
      os.fsync(f.fileno())
  except OSError as e:
    raise SettingsBackupError(f"Failed to write settings backup to {target_path}: {e}.") from e

  return doc


def load_settings_backup(path: Path | str | None = None) -> BackupDocument:
  """Load and validate a settings backup JSON file."""
  target_path = Path(path) if path is not None else get_backup_path()
  try:
    st = target_path.stat()
  except FileNotFoundError as e:
    raise SettingsBackupNotFoundError("No local settings backup found.") from e
  except OSError as e:
    raise SettingsBackupError(f"Failed to read settings backup: {e}.") from e

  if st.st_size > MAX_BACKUP_BYTES:
    raise SettingsBackupError(f"Settings backup exceeds maximum size of {MAX_BACKUP_BYTES} bytes ({st.st_size} bytes).")

  try:
    raw = target_path.read_bytes()
  except OSError as e:
    raise SettingsBackupError(f"Failed to read settings backup: {e}.") from e

  return validate_backup_bytes(raw, path=target_path)


def read_backup_metadata(path: Path | str | None = None) -> BackupMetadata | None:
  """Return BackupMetadata if a valid backup exists at path, otherwise None."""
  try:
    return load_settings_backup(path=path).metadata
  except SettingsBackupError:
    return None


def is_backup_unreadable(path: Path | str | None = None) -> bool:
  """Return True if a backup file is there but cannot be read, as opposed to there being none."""
  try:
    load_settings_backup(path=path)
  except SettingsBackupNotFoundError:
    return False
  except SettingsBackupError:
    return True
  return False


def restore_settings_backup(
  params: ParamsStore | None = None,
  path: Path | str | None = None,
) -> RestoreResult:
  """Validate a backup file completely, then apply allowlisted preferences to Params."""
  store: ParamsStore = params if params is not None else Params()
  doc = load_settings_backup(path=path)

  record_front_locked = bool(store.get_bool("RecordFrontLock"))
  always_on_dm_locked = bool(store.get_bool("AlwaysOnDMLock"))

  applied: list[str] = []
  skipped: list[str] = list(doc.skipped_keys)

  for key, value in doc.params.items():
    if key == "RecordFront" and record_front_locked:
      skipped.append(key)
      continue
    if key == "AlwaysOnDM" and always_on_dm_locked:
      skipped.append(key)
      continue

    expected_type = ALLOWED_SETTINGS_KEYS[key]
    if expected_type == ParamKeyType.BOOL:
      store.put_bool(key, bool(value), block=True)
    else:
      store.put(key, value, block=True)
    applied.append(key)

  return RestoreResult(
    applied_keys=tuple(applied),
    skipped_keys=tuple(skipped),
    metadata=doc.metadata,
  )


def format_backup_timestamp(created_at: str) -> str:
  """Format an ISO-8601 backup timestamp for concise UI display."""
  try:
    dt = datetime.datetime.fromisoformat(created_at.replace("Z", "+00:00"))
  except ValueError:
    return created_at

  if dt.tzinfo is None:
    dt = dt.replace(tzinfo=datetime.UTC)
  return dt.astimezone(datetime.UTC).strftime("%b %d, %Y %H:%M UTC")
