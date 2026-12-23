from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from openpilot.cereal import log
from openpilot.common.params import Params, UnknownKeyName
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.ui_state import DisplayBrightnessMode, parse_display_brightness_mode, ui_state
from openpilot.system.ui.lib.multilang import multilang, tr

PROFILES_PARAM_KEY = "DriverProfiles"
ACTIVE_PROFILE_PARAM_KEY = "ActiveDriverProfile"
DEFAULT_PROFILE_NAME = "Default"
MAX_PROFILES = 10
MAX_PROFILE_NAME_LENGTH = 24
SCHEMA_VERSION = 1

_STANDARD_PERSONALITY = int(log.LongitudinalPersonality.standard)
_VALID_PERSONALITIES = {
  int(log.LongitudinalPersonality.aggressive),
  int(log.LongitudinalPersonality.standard),
  int(log.LongitudinalPersonality.relaxed),
}

PROFILE_PARAM_DEFAULTS: dict[str, Any] = {
  "LongitudinalPersonality": _STANDARD_PERSONALITY,
  "InitialCruiseSpeedKph": 40,
  "DisengageOnAccelerator": False,
  "QuietMode": False,
  "DisplayBrightnessMode": int(DisplayBrightnessMode.AUTO),
  "IsLdwEnabled": False,
  "AlwaysOnDM": False,
  "IsMetric": False,
  "LanguageSetting": "en",
  "NavigationEnabled": False,
}

PROFILE_PARAM_KEYS: tuple[str, ...] = tuple(PROFILE_PARAM_DEFAULTS.keys())
_BOOL_PROFILE_KEYS: frozenset[str] = frozenset(k for k, v in PROFILE_PARAM_DEFAULTS.items() if isinstance(v, bool))


@dataclass
class DriverProfile:
  name: str
  settings: dict[str, Any]


def default_profile_settings() -> dict[str, Any]:
  return dict(PROFILE_PARAM_DEFAULTS)


def _normalize_language_code(value: Any, multilang_obj: Any = None) -> str:
  ml = multilang_obj or multilang
  if isinstance(value, str):
    code = value.strip().removeprefix("main_")
    if code in ml.codes:
      return code
  return "en"


def sanitize_profile_setting(key: str, value: Any, multilang_obj: Any = None) -> Any:
  default = PROFILE_PARAM_DEFAULTS[key]
  if key in _BOOL_PROFILE_KEYS:
    return value if isinstance(value, bool) else default
  if key == "LongitudinalPersonality":
    if isinstance(value, int) and not isinstance(value, bool) and value in _VALID_PERSONALITIES:
      return value
    return default
  if key == "InitialCruiseSpeedKph":
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
      return value
    return default
  if key == "DisplayBrightnessMode":
    return int(parse_display_brightness_mode(value))
  if key == "LanguageSetting":
    return _normalize_language_code(value, multilang_obj=multilang_obj)
  return default


def sanitize_profile_settings(raw_settings: Any, multilang_obj: Any = None) -> dict[str, Any]:
  source = raw_settings if isinstance(raw_settings, dict) else {}
  return {
    key: sanitize_profile_setting(key, source.get(key, PROFILE_PARAM_DEFAULTS[key]), multilang_obj=multilang_obj)
    for key in PROFILE_PARAM_KEYS
  }


def is_param_locked(params: Params, key: str) -> bool:
  try:
    return bool(params.get_bool(f"{key}Lock"))
  except UnknownKeyName:
    return False


def read_current_profile_settings(params: Params, multilang_obj: Any = None) -> dict[str, Any]:
  settings: dict[str, Any] = {}
  for key in PROFILE_PARAM_KEYS:
    if key in _BOOL_PROFILE_KEYS:
      raw_val: Any = params.get_bool(key)
    else:
      raw_val = params.get(key, return_default=True)
    settings[key] = sanitize_profile_setting(key, raw_val, multilang_obj=multilang_obj)
  return settings


def write_profile_settings(params: Params, settings: dict[str, Any], multilang_obj: Any = None) -> None:
  sanitized = sanitize_profile_settings(settings, multilang_obj=multilang_obj)
  for key in PROFILE_PARAM_KEYS:
    if is_param_locked(params, key):
      continue
    val = sanitized[key]
    if key in _BOOL_PROFILE_KEYS:
      params.put_bool(key, bool(val), block=True)
    else:
      params.put(key, val, block=True)


def apply_live_preferences(params: Params, *, ui_state_obj: Any = None, multilang_obj: Any = None) -> None:
  state = ui_state_obj or ui_state
  ml = multilang_obj or multilang

  state.update_params(force=True)
  brightness_mode = parse_display_brightness_mode(params.get("DisplayBrightnessMode", return_default=True))
  state.set_display_brightness_mode(brightness_mode)

  lang_code = _normalize_language_code(params.get("LanguageSetting", return_default=True), multilang_obj=ml)
  ml.change_language(lang_code)


def format_profile_summary(settings: dict[str, Any], multilang_obj: Any = None) -> str:
  ml = multilang_obj or multilang
  sanitized = sanitize_profile_settings(settings, multilang_obj=ml)

  personality_labels = {
    int(log.LongitudinalPersonality.aggressive): tr("Aggressive"),
    int(log.LongitudinalPersonality.standard): tr("Standard"),
    int(log.LongitudinalPersonality.relaxed): tr("Relaxed"),
  }
  brightness_labels = {
    int(DisplayBrightnessMode.AUTO): tr("Auto Brightness"),
    int(DisplayBrightnessMode.DIM): tr("Dim Brightness"),
    int(DisplayBrightnessMode.BRIGHT): tr("Bright"),
  }

  personality = personality_labels.get(sanitized["LongitudinalPersonality"], tr("Standard"))
  quiet = tr("Quiet Mode On") if sanitized["QuietMode"] else tr("Quiet Mode Off")
  brightness = brightness_labels.get(sanitized["DisplayBrightnessMode"], tr("Auto Brightness"))
  units = tr("km/h") if sanitized["IsMetric"] else tr("mph")
  lang_code = sanitized["LanguageSetting"]
  language = ml.codes.get(lang_code, lang_code)

  return " • ".join([personality, quiet, brightness, units, language])


class DriverProfileManager:
  def __init__(self, params: Params | None = None, *, ui_state_obj: Any = None, multilang_obj: Any = None):
    self._params = params if params is not None else Params()
    self._ui_state = ui_state_obj if ui_state_obj is not None else ui_state
    self._multilang = multilang_obj if multilang_obj is not None else multilang

  def is_offroad(self) -> bool:
    return bool(self._ui_state.is_offroad())

  def _require_offroad(self) -> None:
    if not self.is_offroad():
      raise RuntimeError(tr("Profile changes are unavailable while driving."))

  def _parse_store(self, raw_data: Any) -> list[DriverProfile]:
    if not isinstance(raw_data, dict):
      return []
    raw_profiles = raw_data.get("profiles")
    if not isinstance(raw_profiles, list):
      return []

    profiles: list[DriverProfile] = []
    seen_lower: set[str] = set()
    for entry in raw_profiles:
      if not isinstance(entry, dict):
        continue
      raw_name = entry.get("name")
      if not isinstance(raw_name, str):
        continue
      name = raw_name.strip()
      if not name or len(name) > MAX_PROFILE_NAME_LENGTH:
        continue
      lower = name.casefold()
      if lower in seen_lower:
        continue
      seen_lower.add(lower)
      settings = sanitize_profile_settings(entry.get("settings"), multilang_obj=self._multilang)
      profiles.append(DriverProfile(name=name, settings=settings))
      if len(profiles) >= MAX_PROFILES:
        break
    return profiles

  def _store_exists(self) -> bool:
    try:
      os.stat(self._params.get_param_path(PROFILES_PARAM_KEY))
    except FileNotFoundError:
      return False
    except OSError:
      pass
    return True

  def _load_store(self, *, for_write: bool = False) -> tuple[list[DriverProfile], str]:
    needs_save = False
    try:
      raw_data = self._params.get(PROFILES_PARAM_KEY)
    except Exception:
      cloudlog.warning("Failed to read DriverProfiles param; falling back to global Params")
      raw_data = None

    profiles = self._parse_store(raw_data)
    if not profiles:
      profiles = [
        DriverProfile(
          name=DEFAULT_PROFILE_NAME,
          settings=read_current_profile_settings(self._params, multilang_obj=self._multilang),
        )
      ]
      # A failed or corrupt read looks like no data. Only write on first run, when there is no store to lose.
      if self._store_exists():
        cloudlog.warning("Unreadable DriverProfiles data; keeping it and using global Params")
        if for_write:
          # not wrapped in tr(): a new string would mean regenerating every translation file
          raise RuntimeError("Driver profiles could not be read. Nothing was changed.")
        return profiles, DEFAULT_PROFILE_NAME
      needs_save = True

    raw_active = self._params.get(ACTIVE_PROFILE_PARAM_KEY)
    active_name = raw_active.strip() if isinstance(raw_active, str) else ""
    names = {p.name for p in profiles}
    if active_name not in names:
      active_name = profiles[0].name
      needs_save = True

    if needs_save:
      self._save_store(profiles, active_name)

    return profiles, active_name

  def _save_store(self, profiles: list[DriverProfile], active_name: str) -> None:
    payload = {
      "version": SCHEMA_VERSION,
      "profiles": [{"name": p.name, "settings": sanitize_profile_settings(p.settings, multilang_obj=self._multilang)} for p in profiles],
    }
    self._params.put(PROFILES_PARAM_KEY, payload, block=True)
    self._params.put(ACTIVE_PROFILE_PARAM_KEY, active_name, block=True)

  def ensure_initialized(self) -> tuple[list[DriverProfile], str]:
    return self._load_store()

  def list_profiles(self) -> list[DriverProfile]:
    profiles, _ = self._load_store()
    return profiles

  def active_profile_name(self) -> str:
    _, active_name = self._load_store()
    return active_name

  def get_active_profile(self) -> DriverProfile:
    profiles, active_name = self._load_store()
    for profile in profiles:
      if profile.name == active_name:
        return profile
    return profiles[0]

  def validate_profile_name(self, name: str, *, exclude_name: str | None = None) -> str:
    cleaned = name.strip()
    if not cleaned:
      raise ValueError(tr("Profile name cannot be empty."))
    if len(cleaned) > MAX_PROFILE_NAME_LENGTH:
      raise ValueError(tr("Profile name must be {} characters or fewer.").format(MAX_PROFILE_NAME_LENGTH))

    profiles, _ = self._load_store()
    exclude_lower = exclude_name.casefold() if exclude_name is not None else None
    cleaned_lower = cleaned.casefold()
    for existing in profiles:
      existing_lower = existing.name.casefold()
      if exclude_lower is not None and existing_lower == exclude_lower:
        continue
      if existing_lower == cleaned_lower:
        raise ValueError(tr("A profile named '{}' already exists.").format(cleaned))
    return cleaned

  def sync_active_profile(self) -> DriverProfile:
    try:
      profiles, active_name = self._load_store(for_write=True)
    except RuntimeError:
      # called when the panel opens: skip the save instead of failing
      return self.get_active_profile()
    current_settings = read_current_profile_settings(self._params, multilang_obj=self._multilang)
    active_profile = profiles[0]
    for profile in profiles:
      if profile.name == active_name:
        profile.settings = current_settings
        active_profile = profile
        break
    self._save_store(profiles, active_name)
    return active_profile

  def create_profile(self, name: str, *, activate: bool = True, copy_current: bool = False) -> DriverProfile:
    self._require_offroad()
    profiles, active_name = self._load_store(for_write=True)
    if len(profiles) >= MAX_PROFILES:
      raise ValueError(tr("Maximum of {} driver profiles reached.").format(MAX_PROFILES))

    cleaned = self.validate_profile_name(name)

    # Auto-save active profile before creating/switching
    current_settings = read_current_profile_settings(self._params, multilang_obj=self._multilang)
    for profile in profiles:
      if profile.name == active_name:
        profile.settings = current_settings
        break

    new_settings = dict(current_settings)
    if not copy_current:
      # language and units belong to the person at the screen: a new profile keeps the current ones
      new_settings = default_profile_settings() | {key: current_settings[key] for key in ("LanguageSetting", "IsMetric")}
    new_profile = DriverProfile(name=cleaned, settings=new_settings)
    profiles.append(new_profile)

    if activate:
      active_name = new_profile.name
      write_profile_settings(self._params, new_profile.settings, multilang_obj=self._multilang)
      new_profile.settings = read_current_profile_settings(self._params, multilang_obj=self._multilang)
      self._save_store(profiles, active_name)
      apply_live_preferences(self._params, ui_state_obj=self._ui_state, multilang_obj=self._multilang)
    else:
      self._save_store(profiles, active_name)

    return new_profile

  def switch_profile(self, name: str) -> DriverProfile:
    self._require_offroad()
    profiles, active_name = self._load_store(for_write=True)

    # Auto-save current active profile's allowlisted params before switching
    current_settings = read_current_profile_settings(self._params, multilang_obj=self._multilang)
    target_profile: DriverProfile | None = None
    for profile in profiles:
      if profile.name == active_name:
        profile.settings = current_settings
      if profile.name == name:
        target_profile = profile

    if target_profile is None:
      raise ValueError(tr("Profile '{}' not found.").format(name))

    active_name = target_profile.name
    write_profile_settings(self._params, target_profile.settings, multilang_obj=self._multilang)
    self._save_store(profiles, active_name)
    apply_live_preferences(self._params, ui_state_obj=self._ui_state, multilang_obj=self._multilang)
    return target_profile

  def rename_profile(self, old_name: str, new_name: str) -> DriverProfile:
    self._require_offroad()
    profiles, active_name = self._load_store(for_write=True)

    target_profile: DriverProfile | None = None
    for profile in profiles:
      if profile.name == old_name:
        target_profile = profile
        break
    if target_profile is None:
      raise ValueError(tr("Profile '{}' not found.").format(old_name))

    cleaned = self.validate_profile_name(new_name, exclude_name=old_name)
    target_profile.name = cleaned
    if active_name == old_name:
      active_name = cleaned
      target_profile.settings = read_current_profile_settings(self._params, multilang_obj=self._multilang)

    self._save_store(profiles, active_name)
    return target_profile

  def reset_profile(self, name: str) -> DriverProfile:
    self._require_offroad()
    profiles, active_name = self._load_store(for_write=True)

    target_profile: DriverProfile | None = None
    for profile in profiles:
      if profile.name == name:
        target_profile = profile
        break
    if target_profile is None:
      raise ValueError(tr("Profile '{}' not found.").format(name))

    target_profile.settings = default_profile_settings()
    if active_name == name:
      write_profile_settings(self._params, target_profile.settings, multilang_obj=self._multilang)
      target_profile.settings = read_current_profile_settings(self._params, multilang_obj=self._multilang)
      self._save_store(profiles, active_name)
      apply_live_preferences(self._params, ui_state_obj=self._ui_state, multilang_obj=self._multilang)
    else:
      self._save_store(profiles, active_name)

    return target_profile

  def delete_profile(self, name: str) -> str:
    self._require_offroad()
    profiles, active_name = self._load_store(for_write=True)

    if len(profiles) <= 1:
      raise ValueError(tr("Cannot delete the last remaining profile."))

    remaining = [p for p in profiles if p.name != name]
    if len(remaining) == len(profiles):
      raise ValueError(tr("Profile '{}' not found.").format(name))

    deleting_active = active_name == name
    if not deleting_active:
      current_settings = read_current_profile_settings(self._params, multilang_obj=self._multilang)
      for profile in remaining:
        if profile.name == active_name:
          profile.settings = current_settings
          break
      self._save_store(remaining, active_name)
      return active_name

    new_active = remaining[0]
    write_profile_settings(self._params, new_active.settings, multilang_obj=self._multilang)
    self._save_store(remaining, new_active.name)
    apply_live_preferences(self._params, ui_state_obj=self._ui_state, multilang_obj=self._multilang)
    return new_active.name
