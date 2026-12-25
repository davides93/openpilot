from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import time
from typing import Any

from openpilot.cereal import log
from openpilot.system.athena.registration import UNREGISTERED_DONGLE_ID
from openpilot.system.ui.lib.multilang import tr, tr_noop

COMMA_SUPPORT_URL = "https://comma.ai/support"
PARAMS_CACHE_TTL = 1.0  # seconds
_MAX_PARAMS_CACHE_ENTRIES = 8


class RecognitionStatus(Enum):
  WAITING = "waiting"
  RECOGNIZED = "recognized"
  UNRECOGNIZED = "unrecognized"


@dataclass(frozen=True)
class EcuInfo:
  ecu: str
  bus: int
  fw_version: str


@dataclass(frozen=True)
class VehicleRecognitionSummary:
  status: RecognitionStatus
  brand: str
  car_fingerprint: str


@dataclass(frozen=True)
class VehicleDiagnosticsSnapshot:
  status: RecognitionStatus
  brand: str
  car_fingerprint: str
  panda_type: str
  panda_connected: bool
  harness_status: str
  ignition_on: bool
  ecus: tuple[EcuInfo, ...]
  dongle_id: str | None
  last_route: str | None
  branch: str | None
  unrecognized_alert_active: bool
  support_url: str


@dataclass(frozen=True)
class _ParamsDiagnostics:
  dongle_id: str | None
  branch: str | None
  last_route: str | None
  unrecognized_alert_active: bool


_params_cache: list[tuple[Any, float, _ParamsDiagnostics]] = []


def invalidate_vehicle_diagnostics_cache() -> None:
  _params_cache.clear()


PANDA_TYPE_NAMES: dict[int, str] = {
  int(log.PandaState.PandaType.unknown): tr_noop("Not Connected"),
  int(log.PandaState.PandaType.whitePanda): tr_noop("White Panda"),
  int(log.PandaState.PandaType.greyPanda): tr_noop("Grey Panda"),
  int(log.PandaState.PandaType.blackPanda): tr_noop("Black Panda"),
  int(log.PandaState.PandaType.pedal): tr_noop("Pedal"),
  int(log.PandaState.PandaType.uno): tr_noop("comma two"),
  int(log.PandaState.PandaType.dos): tr_noop("comma 3"),
  int(log.PandaState.PandaType.redPanda): tr_noop("Red Panda"),
  int(log.PandaState.PandaType.redPandaV2): tr_noop("Red Panda V2"),
  int(log.PandaState.PandaType.tres): tr_noop("comma 3X"),
  int(log.PandaState.PandaType.cuatro): tr_noop("comma four"),
}

HARNESS_STATUS_NAMES: dict[int, str] = {
  int(log.PandaState.HarnessStatus.notConnected): tr_noop("Not Connected"),
  int(log.PandaState.HarnessStatus.normal): tr_noop("Normal Orientation"),
  int(log.PandaState.HarnessStatus.flipped): tr_noop("Flipped Orientation"),
}

ECU_DISPLAY_NAMES: dict[str, str] = {
  "eps": "EPS",
  "abs": "ABS",
  "fwdRadar": "FWD Radar",
  "fwdCamera": "FWD Camera",
  "engine": "Engine",
  "unknown": "Unknown",
  "transmission": "Transmission",
  "hybrid": "Hybrid",
  "srs": "SRS",
  "gateway": "Gateway",
  "hud": "HUD",
  "combinationMeter": "Cluster",
  "electricBrakeBooster": "Brake Booster",
  "shiftByWire": "Shift By Wire",
  "adas": "ADAS",
  "cornerRadar": "Corner Radar",
  "hvac": "HVAC",
  "parkingAdas": "Parking ADAS",
  "epb": "EPB",
  "telematics": "Telematics",
  "body": "Body",
  "dsu": "DSU",
  "vsa": "VSA",
  "programmedFuelInjection": "PGM-FI",
  "debug": "Debug",
}


def format_ecu_name(ecu: Any) -> str:
  raw = str(ecu)
  if raw in ECU_DISPLAY_NAMES:
    return ECU_DISPLAY_NAMES[raw]
  return raw.upper() if len(raw) <= 4 else raw


def format_fw_version(fw_version: bytes | str) -> str:
  if isinstance(fw_version, str):
    cleaned = fw_version.strip("\x00").strip()
    return cleaned or "N/A"
  stripped = bytes(fw_version).rstrip(b"\x00").strip()
  if not stripped:
    return "N/A"
  if all(0x20 <= b <= 0x7E for b in stripped):
    return stripped.decode("ascii")
  return "".join(chr(b) if 0x20 <= b <= 0x7E else f"\\x{b:02x}" for b in stripped)


def format_panda_type(panda_type: Any) -> tuple[str, bool]:
  try:
    raw = int(panda_type.raw) if hasattr(panda_type, "raw") else int(panda_type)
  except (TypeError, ValueError):
    raw = int(log.PandaState.PandaType.unknown)
  connected = raw != int(log.PandaState.PandaType.unknown)
  if connected:
    name = tr(PANDA_TYPE_NAMES.get(raw, tr_noop("Connected")))
    return tr("{} (Connected)").format(name), True
  return tr(PANDA_TYPE_NAMES[int(log.PandaState.PandaType.unknown)]), False


def format_harness_status(harness_status: Any) -> str:
  try:
    raw = int(harness_status.raw) if hasattr(harness_status, "raw") else int(harness_status)
  except (TypeError, ValueError):
    raw = int(log.PandaState.HarnessStatus.notConnected)
  return tr(HARNESS_STATUS_NAMES.get(raw, tr_noop("Not Connected")))


def get_last_route(params: Any) -> str | None:
  current_route = params.get("CurrentRoute")
  if isinstance(current_route, str) and current_route.strip():
    return current_route.strip()

  recent_routes = params.get("AthenadRecentlyViewedRoutes")
  if isinstance(recent_routes, str) and recent_routes.strip():
    routes = [r.strip() for r in recent_routes.split(",") if r.strip()]
    if routes:
      return routes[-1]
  return None


def build_support_url(dongle_id: str | None) -> str:
  if dongle_id and dongle_id.strip() and dongle_id.strip() != UNREGISTERED_DONGLE_ID:
    return f"https://connect.comma.ai/{dongle_id.strip()}"
  return COMMA_SUPPORT_URL


def dismiss_car_unrecognized_alert(params: Any, is_offroad: bool) -> bool:
  if not is_offroad:
    return False
  params.remove("Offroad_CarUnrecognized")
  invalidate_vehicle_diagnostics_cache()
  return True


def get_vehicle_recognition_summary(ui_state: Any) -> VehicleRecognitionSummary:
  cp = getattr(ui_state, "CP", None)
  if cp is None:
    return VehicleRecognitionSummary(status=RecognitionStatus.WAITING, brand="", car_fingerprint="")
  brand = str(getattr(cp, "brand", "") or "")
  car_fingerprint = str(getattr(cp, "carFingerprint", "") or "")
  status = RecognitionStatus.UNRECOGNIZED if (brand == "mock" or not brand) else RecognitionStatus.RECOGNIZED
  return VehicleRecognitionSummary(status=status, brand=brand, car_fingerprint=car_fingerprint)


def _read_params_diagnostics(params: Any, *, force_refresh: bool = False) -> _ParamsDiagnostics:
  now = time.monotonic()
  if not force_refresh:
    for idx, (cached_params, cached_at, cached_data) in enumerate(_params_cache):
      if cached_params is params:
        if now - cached_at < PARAMS_CACHE_TTL:
          return cached_data
        _params_cache.pop(idx)
        break
  else:
    for idx, (cached_params, _, _) in enumerate(_params_cache):
      if cached_params is params:
        _params_cache.pop(idx)
        break

  raw_dongle_id = params.get("DongleId")
  dongle_id = raw_dongle_id.strip() if isinstance(raw_dongle_id, str) and raw_dongle_id.strip() else None

  raw_branch = params.get("GitBranch")
  branch = raw_branch.strip() if isinstance(raw_branch, str) and raw_branch.strip() else None

  last_route = get_last_route(params)
  unrecognized_alert_active = params.get("Offroad_CarUnrecognized") is not None

  data = _ParamsDiagnostics(
    dongle_id=dongle_id,
    branch=branch,
    last_route=last_route,
    unrecognized_alert_active=unrecognized_alert_active,
  )
  _params_cache.append((params, now, data))
  if len(_params_cache) > _MAX_PARAMS_CACHE_ENTRIES:
    _params_cache.pop(0)
  return data


def collect_vehicle_diagnostics(ui_state: Any, params: Any, *, force_refresh: bool = False) -> VehicleDiagnosticsSnapshot:
  summary = get_vehicle_recognition_summary(ui_state)
  cp = getattr(ui_state, "CP", None)
  if cp is None:
    ecus: tuple[EcuInfo, ...] = ()
  else:
    car_fw = getattr(cp, "carFw", ()) or ()
    ecus = tuple(
      EcuInfo(
        ecu=format_ecu_name(fw.ecu),
        bus=int(fw.bus),
        fw_version=format_fw_version(fw.fwVersion),
      )
      for fw in car_fw
    )

  panda_states: list[Any] = []
  sm = getattr(ui_state, "sm", None)
  if sm is not None:
    try:
      panda_states = list(sm["pandaStates"])
    except (KeyError, TypeError):
      panda_states = []

  if panda_states:
    first_panda = panda_states[0]
    panda_type_label, panda_connected = format_panda_type(first_panda.pandaType)
    harness_status_label = format_harness_status(first_panda.harnessStatus)
    ignition_on = any(bool(s.ignitionLine or s.ignitionCan) for s in panda_states)
  else:
    panda_type_label, panda_connected = format_panda_type(getattr(ui_state, "panda_type", log.PandaState.PandaType.unknown))
    harness_status_label = format_harness_status(log.PandaState.HarnessStatus.notConnected)
    ignition_on = bool(getattr(ui_state, "ignition", False))

  params_data = _read_params_diagnostics(params, force_refresh=force_refresh)

  return VehicleDiagnosticsSnapshot(
    status=summary.status,
    brand=summary.brand,
    car_fingerprint=summary.car_fingerprint,
    panda_type=panda_type_label,
    panda_connected=panda_connected,
    harness_status=harness_status_label,
    ignition_on=ignition_on,
    ecus=ecus,
    dongle_id=params_data.dongle_id,
    last_route=params_data.last_route,
    branch=params_data.branch,
    unrecognized_alert_active=params_data.unrecognized_alert_active,
    support_url=build_support_url(params_data.dongle_id),
  )
