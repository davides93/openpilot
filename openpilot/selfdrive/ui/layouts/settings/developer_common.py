from dataclasses import dataclass
from typing import Any

from openpilot.common.params import Params
from openpilot.selfdrive.ui.layouts.settings.common import restart_needed_callback
from openpilot.system.ui.lib.application import gui_app

DEBUG_MODE_PARAMS: tuple[str, ...] = ("JoystickDebugMode", "LongitudinalManeuverMode", "LateralManeuverMode")

COMMON_REFRESH_PARAMS: tuple[str, ...] = (
  "AdbEnabled",
  "SshEnabled",
  "JoystickDebugMode",
  "LongitudinalManeuverMode",
  "LateralManeuverMode",
  "AlphaLongitudinalEnabled",
  "ShowDebugInfo",
)


@dataclass(frozen=True)
class DeveloperToggleState:
  alpha_long_visible: bool
  long_maneuver_enabled: bool
  lat_maneuver_enabled: bool
  remove_alpha_long_param: bool


def can_enable_adb(params: Params, is_offroad: bool) -> bool:
  return is_offroad and not params.get_bool("UsbExportMode")


def compute_developer_toggle_state(cp: Any, has_longitudinal_control: bool, is_offroad: bool, is_release: bool) -> DeveloperToggleState:
  if cp is None:
    return DeveloperToggleState(alpha_long_visible=False, long_maneuver_enabled=False, lat_maneuver_enabled=False, remove_alpha_long_param=False)

  remove_alpha_long = not cp.alphaLongitudinalAvailable or is_release
  return DeveloperToggleState(
    alpha_long_visible=not remove_alpha_long,
    long_maneuver_enabled=bool(has_longitudinal_control and is_offroad),
    lat_maneuver_enabled=bool(is_offroad),
    remove_alpha_long_param=remove_alpha_long,
  )


def apply_ui_debug_mode(state: bool, params: Params | None = None, write_param: bool = False) -> None:
  if write_param:
    if params is None:
      raise ValueError("params is required when write_param is True")
    params.put_bool("ShowDebugInfo", state, block=True)
  gui_app.set_show_touches(state)
  gui_app.set_show_fps(state)


def set_exclusive_debug_mode(params: Params, active_param: str, state: bool, request_restart: bool = False) -> tuple[str, ...]:
  if active_param not in DEBUG_MODE_PARAMS:
    raise ValueError(f"Unknown debug mode param: {active_param}")

  params.put_bool(active_param, state, block=True)
  cleared_params = tuple(param for param in DEBUG_MODE_PARAMS if param != active_param)
  for param in cleared_params:
    params.put_bool(param, False, block=True)

  if request_restart:
    restart_needed_callback()

  return cleared_params


def apply_alpha_longitudinal(params: Params, state: bool, block_restart: bool = True) -> None:
  params.put_bool("AlphaLongitudinalEnabled", state, block=True)
  params.put_bool("OnroadCycleRequested", True, block=block_restart)
