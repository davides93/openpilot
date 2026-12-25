import os
import datetime
import numpy as np
import time
import threading
from collections.abc import Callable
from enum import Enum, IntEnum
from dataclasses import dataclass, replace
from openpilot.cereal import messaging, log
from opendbc.car.structs import car
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.params import Params
from openpilot.common.realtime import drop_realtime
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.lib.prime_state import PrimeState
from openpilot.selfdrive.ui.lib.notifications import Notifications
from openpilot.selfdrive.ui.lib.trip_stats import TripStatsTracker
from openpilot.system.ui.lib.application import gui_app
from openpilot.common.hardware import HARDWARE, PC
from openpilot.common.hardware.usb import cable_connected, get_usb_state, is_chestnut_usb_id, usb_host_connected
from openpilot.selfdrive.modeld.helpers import chestnut_compiled
from openpilot.selfdrive.selfdrived.engagement import is_lateral_only, is_steering_engaged
from openpilot.selfdrive.selfdrived.alertmanager import OFFROAD_ALERTS

BACKLIGHT_OFFROAD = 65 if HARDWARE.get_device_type() == "mici" else 50
BACKLIGHT_MIN = 30  # the lowest backlight the display shows properly
# auto brightness goes below the backlight's floor by dimming the UI, down to 40% black
BRIGHTNESS_MIN = BACKLIGHT_MIN * 0.6
MAX_SOFTWARE_DIM = 0.65
PARAM_UPDATE_TIME = 1 / 5.0
ENGAGEABLE_HYSTERESIS = 0.25  # seconds to debounce readiness transitions
PERSONALITY_TAP_DEBOUNCE_SEC = 0.25  # seconds to debounce rapid HUD personality taps
PERSONALITY_PENDING_TIMEOUT_SEC = 0.5  # seconds to hold tapped personality while selfdrived syncs
PERSONALITY_COUNT = 3
PERSONALITY_TO_INT: dict[str, int] = dict(log.LongitudinalPersonality.schema.enumerants)
CHESTNUT_ALERT_KEYS: tuple[str, ...] = tuple(
  k for k, a in OFFROAD_ALERTS.items() if k.startswith("Offroad_Chestnut") and a["severity"] >= 0
)


class DisplayBrightnessMode(IntEnum):
  AUTO = 0
  DIM = 1
  BRIGHT = 2


def parse_display_brightness_mode(value: object) -> DisplayBrightnessMode:
  if isinstance(value, int) and not isinstance(value, bool):
    try:
      return DisplayBrightnessMode(value)
    except ValueError:
      pass
  return DisplayBrightnessMode.AUTO


class UIStatus(Enum):
  DISENGAGED = "disengaged"
  ENGAGED = "engaged"
  OVERRIDE = "override"
  LATERAL_ONLY = "lateral_only"


class ChestnutState(Enum):
  DISCONNECTED = "disconnected"
  UNCOMPILED = "uncompiled"
  READY = "ready"
  LOADING = "loading"
  ACTIVE = "active"
  FAILED = "failed"


def _decode_release_notes(raw: bytes | str | None) -> str:
  if isinstance(raw, bytes):
    return raw.decode("utf-8", "replace")
  return raw or ""


@dataclass(frozen=True, slots=True)
class SoftwareParamsSnapshot:
  updater_current_description: str = ""
  updater_current_release_notes: str = ""
  updater_state: str = ""
  update_failed_count: int = 0
  updater_fetch_available: bool = False
  update_available: bool = False
  last_update_time: datetime.datetime | None = None
  updater_target_branch: str = ""
  updater_new_description: str = ""
  updater_new_release_notes: str = ""
  version: str = ""
  git_branch: str = ""
  last_update_exception: str = ""


def parse_longitudinal_personality(value: object) -> int:
  raw = getattr(value, "raw", value)
  if isinstance(raw, int) and not isinstance(raw, bool):
    if 0 <= raw < PERSONALITY_COUNT:
      return raw
  elif isinstance(raw, str) and raw in PERSONALITY_TO_INT:
    return PERSONALITY_TO_INT[raw]
  return int(log.LongitudinalPersonality.standard)


class UIState:
  _instance: 'UIState | None' = None
  has_longitudinal_control: bool = False
  personality_param: int = int(log.LongitudinalPersonality.standard)
  _last_personality_tap_time: float = -1.0
  _pending_personality: int | None = None
  _pending_personality_until: float = 0.0

  def __new__(cls):
    if cls._instance is None:
      cls._instance = super().__new__(cls)
      cls._instance._initialize()
    return cls._instance

  def _initialize(self):
    self.params = Params()
    self.sm = messaging.SubMaster(
      [
        "modelV2",
        "controlsState",
        "onroadEvents",
        "extrinsicsCalibration",
        "radarState",
        "deviceState",
        "pandaStates",
        "carParams",
        "driverMonitoringState",
        "carState",
        "driverStateV2",
        "narrowRoadCameraState",
        "wideRoadCameraState",
        "managerState",
        "selfdriveState",
        "longitudinalPlan",
        "gpsLocationExternal",
        "gpsLocation",
        "navInstruction",
        "carOutput",
        "carControl",
        "vehicleParameters",
        "testJoystick",
        "rawAudioData",
      ]
    )

    self.prime_state = PrimeState()
    self.notifications = Notifications()
    self.trip_stats = TripStatsTracker(self.params)

    # UI Status tracking
    self.status: UIStatus = UIStatus.DISENGAGED
    self._started_frame: int = 0
    self.started_time: float = 0.0
    self._engaged_prev: bool = False
    self._started_prev: bool = False
    self._engageable: bool = False
    self._engageable_prev_available: bool = False
    self._engageable_pending_time: float | None = None

    # Core state variables
    self.is_metric: bool = self.params.get_bool("IsMetric")
    self.initial_cruise_speed: int = self.params.get("InitialCruiseSpeedKph", return_default=True)
    self.speed_limit_assist_enabled: bool = self.params.get_bool("SpeedLimitAssistEnabled")
    self.speed_limit_offset_type: int = int(self.params.get("SpeedLimitOffsetType", return_default=True) or 0)
    self.speed_limit_offset: int = int(self.params.get("SpeedLimitOffset", return_default=True) or 0)
    self.is_release = self.params.get_bool("IsReleaseBranch")
    self.always_on_dm: bool = self.params.get_bool("AlwaysOnDM")
    self.navigation_enabled: bool = self.params.get_bool("NavigationEnabled")
    self.nav_destination_set: bool = self.params.get("NavDestination") is not None
    self.display_brightness_mode: DisplayBrightnessMode = parse_display_brightness_mode(
      self.params.get("DisplayBrightnessMode", return_default=True)
    )
    self.chestnut_present: bool = False
    self.chestnut_compiled: bool = chestnut_compiled()
    self.chestnut_active: bool | None = None
    self.chestnut_loading: bool = False
    self.chestnut_alert: bool = False
    self.usb_connected: bool = False
    self.usb_connected_ts: float | None = None
    self.usb_disconnected_ts: float | None = None
    self.usb_unknown: bool = False
    self.chestnut_state = ChestnutState.DISCONNECTED
    self.started: bool = False
    self.ignition: bool = False
    self.recording_audio: bool = False
    self.panda_type: log.PandaState.PandaType = log.PandaState.PandaType.unknown
    self.personality: log.LongitudinalPersonality = log.LongitudinalPersonality.standard
    self.has_longitudinal_control: bool = False
    self.personality_param: int = int(log.LongitudinalPersonality.standard)
    self._last_personality_tap_time: float = -1.0
    self._pending_personality: int | None = None
    self._pending_personality_until: float = 0.0
    self.is_body: bool | None = False
    self.CP: car.CarParams | None = None
    self.light_sensor: float = -1.0

    self._params_thread: threading.Thread | None = None
    self._params_dir: str = self.params.get_param_path()
    self._car_params_path: str = self.params.get_param_path("CarParamsPersistent")
    self._nav_destination_path: str = self.params.get_param_path("NavDestination")
    self._params_dir_stat: tuple[int, int] | None = None
    self._car_params_stat: tuple[int, int, int] | None = None
    self._car_params_bytes: bytes | None = None
    self._nav_destination_stat: tuple[int, int, int] | None = None
    self._record_audio_param: bool = False
    self._params_wakeup_event = threading.Event()

    # Software settings parameter snapshot (refreshed in background only while visible)
    self._software_params_lock = threading.Lock()
    self._software_params_subscribers: int = 0
    self._software_params_refresh_requested: bool = False
    self._current_release_notes_bytes: bytes | None = None
    self._current_release_notes_text: str = ""
    self._new_release_notes_bytes: bytes | None = None
    self._new_release_notes_text: str = ""
    self.software_params: SoftwareParamsSnapshot = SoftwareParamsSnapshot()
    self.update_software_params()

    # Callbacks
    self._offroad_transition_callbacks: list[Callable[[], None]] = []
    self._engaged_transition_callbacks: list[Callable[[], None]] = []
    self._on_body_changed_callbacks: list[Callable[[], None]] = []

  def add_offroad_transition_callback(self, callback: Callable[[], None]):
    if callback not in self._offroad_transition_callbacks:
      self._offroad_transition_callbacks.append(callback)

  def remove_offroad_transition_callback(self, callback: Callable[[], None]):
    if callback in self._offroad_transition_callbacks:
      self._offroad_transition_callbacks.remove(callback)

  def add_engaged_transition_callback(self, callback: Callable[[], None]):
    self._engaged_transition_callbacks.append(callback)

  def add_on_body_changed_callbacks(self, callback: Callable[[], None]):
    self._on_body_changed_callbacks.append(callback)

  @property
  def engaged(self) -> bool:
    if not self.started:
      return False
    ss = self.sm["selfdriveState"]
    return is_steering_engaged(ss.enabled, ss.active, ss.state)

  @property
  def lateral_only(self) -> bool:
    if not self.started:
      return False
    ss = self.sm["selfdriveState"]
    return is_lateral_only(ss.enabled, ss.active, ss.state)

  @property
  def engageable(self) -> bool:
    return self.started and self._engageable

  def is_onroad(self) -> bool:
    return self.started

  def is_offroad(self) -> bool:
    return not self.started

  def received_since_started(self, service: str) -> bool:
    return self.sm.recv_frame[service] > self._started_frame

  def active_personality(self, now: float | None = None) -> int:
    live = self.received_since_started("selfdriveState")
    current = (
      parse_longitudinal_personality(self.sm["selfdriveState"].personality)
      if live else parse_longitudinal_personality(self.personality_param)
    )
    if self._pending_personality is not None:
      ts = time.monotonic() if now is None else now
      if current == self._pending_personality or ts >= self._pending_personality_until:
        self._pending_personality = None
      else:
        return self._pending_personality
    return current

  def cycle_personality(self, now: float | None = None) -> int | None:
    if not self.has_longitudinal_control:
      return None
    ts = time.monotonic() if now is None else now
    if self._last_personality_tap_time >= 0.0 and ts - self._last_personality_tap_time < PERSONALITY_TAP_DEBOUNCE_SEC:
      return None

    new_personality = (self.active_personality(ts) - 1) % PERSONALITY_COUNT
    self._last_personality_tap_time = ts
    self._pending_personality = new_personality
    self._pending_personality_until = ts + PERSONALITY_PENDING_TIMEOUT_SEC
    self.personality_param = new_personality
    self.params.put("LongitudinalPersonality", new_personality)
    return new_personality

  def update(self) -> None:
    self.prime_state.start()  # start thread after manager forks ui
    self.notifications.start()
    if self._params_thread is None:
      self._params_thread = threading.Thread(target=self._params_refresh_worker, daemon=True)
      self._params_thread.start()

    self.sm.update(0)
    self._update_state()
    self._update_status()
    self._update_chestnut_state()
    device.update()

  @property
  def software_params_refresh_enabled(self) -> bool:
    with self._software_params_lock:
      return self._software_params_subscribers > 0

  def enable_software_params_refresh(self) -> None:
    with self._software_params_lock:
      self._software_params_subscribers += 1
      self._software_params_refresh_requested = True
    self._params_wakeup_event.set()

  def disable_software_params_refresh(self) -> None:
    with self._software_params_lock:
      self._software_params_subscribers = max(0, self._software_params_subscribers - 1)

  def request_software_params_refresh(self, *, updater_target_branch: str | None = None) -> None:
    if updater_target_branch is not None:
      self.software_params = replace(self.software_params, updater_target_branch=updater_target_branch)
    with self._software_params_lock:
      self._software_params_refresh_requested = True
    self._params_wakeup_event.set()

  def _should_refresh_software_params(self) -> bool:
    with self._software_params_lock:
      return self._software_params_subscribers > 0 or self._software_params_refresh_requested

  def update_software_params(self) -> None:
    with self._software_params_lock:
      self._software_params_refresh_requested = False

    current_notes_raw = self.params.get("UpdaterCurrentReleaseNotes")
    if current_notes_raw != self._current_release_notes_bytes:
      self._current_release_notes_bytes = current_notes_raw
      self._current_release_notes_text = _decode_release_notes(current_notes_raw)

    new_notes_raw = self.params.get("UpdaterNewReleaseNotes")
    if new_notes_raw != self._new_release_notes_bytes:
      self._new_release_notes_bytes = new_notes_raw
      self._new_release_notes_text = _decode_release_notes(new_notes_raw)

    self.software_params = SoftwareParamsSnapshot(
      updater_current_description=self.params.get("UpdaterCurrentDescription") or "",
      updater_current_release_notes=self._current_release_notes_text,
      updater_state=self.params.get("UpdaterState") or "",
      update_failed_count=int(self.params.get("UpdateFailedCount") or 0),
      updater_fetch_available=self.params.get_bool("UpdaterFetchAvailable"),
      update_available=self.params.get_bool("UpdateAvailable"),
      last_update_time=self.params.get("LastUpdateTime"),
      updater_target_branch=self.params.get("UpdaterTargetBranch") or "",
      updater_new_description=self.params.get("UpdaterNewDescription") or "",
      updater_new_release_notes=self._new_release_notes_text,
      version=self.params.get("Version") or "",
      git_branch=self.params.get("GitBranch") or "",
      last_update_exception=self.params.get("LastUpdateException") or "",
    )

  def _params_refresh_worker(self):
    drop_realtime()
    next_params_update = 0.0
    while True:
      now = time.monotonic()
      if now >= next_params_update:
        self.update_params(force=False)
        self._update_usb_state()
        next_params_update = time.monotonic() + PARAM_UPDATE_TIME
      elif self._should_refresh_software_params():
        self.update_software_params()

      timeout = max(0.0, next_params_update - time.monotonic())
      if self._params_wakeup_event.wait(timeout):
        self._params_wakeup_event.clear()

  def _update_state(self) -> None:
    # Handle panda states updates
    if self.sm.updated["pandaStates"]:
      panda_states = self.sm["pandaStates"]

      if len(panda_states) > 0:
        # Get panda type from first panda
        self.panda_type = panda_states[0].pandaType
        # Check ignition status across all pandas
        if self.panda_type != log.PandaState.PandaType.unknown:
          self.ignition = any(state.ignitionLine or state.ignitionCan for state in panda_states)
    elif not self.sm.alive["pandaStates"]:
      self.panda_type = log.PandaState.PandaType.unknown

    # Handle wide road camera state updates
    if self.sm.updated["wideRoadCameraState"]:
      cam_state = self.sm["wideRoadCameraState"]
      self.light_sensor = max(100.0 - cam_state.exposureValPercent, 0.0)
    elif not self.sm.alive["wideRoadCameraState"] or not self.sm.valid["wideRoadCameraState"]:
      self.light_sensor = -1

    # Update started state
    self.started = self.sm["deviceState"].started and self.ignition

    # Update body state
    if self.CP is not None and self.is_body != self.CP.notCar:
      self.is_body = self.CP.notCar
      for callback in self._on_body_changed_callbacks:
        callback()

  def _update_status(self) -> None:
    if self.started and self.sm.updated["selfdriveState"]:
      ss = self.sm["selfdriveState"]
      state = ss.state

      if is_lateral_only(ss.enabled, ss.active, state):
        self.status = UIStatus.LATERAL_ONLY
      elif state in (log.SelfdriveState.OpenpilotState.preEnabled, log.SelfdriveState.OpenpilotState.overriding):
        self.status = UIStatus.OVERRIDE
      else:
        self.status = UIStatus.ENGAGED if ss.enabled else UIStatus.DISENGAGED

    self._update_engageable()

    # Check for engagement state changes
    active_control = self.engaged or self.lateral_only
    if active_control != self._engaged_prev:
      for callback in self._engaged_transition_callbacks:
        callback()
      self._engaged_prev = active_control

    # Handle onroad/offroad transition
    now = time.monotonic()
    trip_stats = getattr(self, "trip_stats", None)
    if self.started != self._started_prev or self.sm.frame == 1:
      self.status = UIStatus.DISENGAGED
      self._reset_engageable()
      if trip_stats is not None:
        if self.started and not self._started_prev:
          trip_stats.on_drive_start(now)
        elif not self.started and self._started_prev:
          trip_stats.on_drive_end(now)

      self._pending_personality = None
      if self.started:
        self._started_frame = self.sm.frame
        self.started_time = now
        self.chestnut_present = self.sm["deviceState"].chestnutPresent or (self.chestnut_compiled and self.usb_connected and not usb_host_connected())

      for callback in list(self._offroad_transition_callbacks):
        callback()

      self._started_prev = self.started

    if self.started and trip_stats is not None:
      v_ego = self.sm["carState"].vEgo if self.received_since_started("carState") else 0.0
      trip_stats.update(now, v_ego, self.engaged)

  def _reset_engageable(self) -> None:
    self._engageable = False
    self._engageable_prev_available = False
    self._engageable_pending_time = None

  def _update_engageable(self) -> None:
    if not self.started or not self.received_since_started("selfdriveState"):
      self._reset_engageable()
      return

    ss = self.sm["selfdriveState"]
    cs = self.sm["carState"]
    # braking disengages without making openpilot unavailable while otherwise ready
    if not cs.brakePressed:
      self._engageable_prev_available = bool(ss.enabled or ss.engageable)
    raw_engageable = bool(ss.enabled or ss.engageable or (cs.brakePressed and self._engageable_prev_available))

    now = time.monotonic()
    if raw_engageable == self._engageable:
      self._engageable_pending_time = None
    elif self._engageable_pending_time is None:
      self._engageable_pending_time = now
    elif now - self._engageable_pending_time >= ENGAGEABLE_HYSTERESIS:
      self._engageable = raw_engageable
      self._engageable_pending_time = None

  def _update_chestnut_state(self) -> None:
    detected = self.sm["deviceState"].chestnutPresent
    if not self.started:
      self.chestnut_present = detected
      self.chestnut_state = (ChestnutState.FAILED if self.chestnut_alert else
                             ChestnutState.READY if detected and self.chestnut_compiled else
                             ChestnutState.UNCOMPILED if detected else ChestnutState.DISCONNECTED)
      return

    model_seen = self.received_since_started("modelV2")
    if not self.chestnut_present:
      self.chestnut_state = ChestnutState.DISCONNECTED
    elif not self.chestnut_compiled:
      self.chestnut_state = ChestnutState.UNCOMPILED
    elif self.chestnut_loading or not model_seen:
      self.chestnut_state = ChestnutState.LOADING
    elif self.chestnut_state == ChestnutState.FAILED or not detected or (model_seen and (not self.sm.alive["modelV2"] or not self.sm["modelV2"].big)):
      self.chestnut_state = ChestnutState.FAILED
    elif self.chestnut_active is False:
      self.chestnut_state = ChestnutState.FAILED
    else:
      self.chestnut_state = ChestnutState.ACTIVE

  def _update_usb_state(self) -> None:
    now = time.monotonic()
    if cable_connected():
      self.usb_disconnected_ts = None
      if not self.usb_connected:
        self.usb_connected = True
        self.usb_connected_ts = now
        self.usb_unknown = False
      elif self.usb_connected_ts is not None and now - self.usb_connected_ts > 10.:
        self.usb_unknown = not any(is_chestnut_usb_id(d["vendorId"], d["productId"], True) for d in get_usb_state())
        self.usb_connected_ts = None
    elif self.usb_connected:
      if self.usb_disconnected_ts is None:
        self.usb_disconnected_ts = now
      elif now - self.usb_disconnected_ts > PARAM_UPDATE_TIME:
        self.usb_connected = False
        self.usb_connected_ts = None
        self.usb_unknown = False

  def update_params(self, force: bool = True) -> None:
    if self._should_refresh_software_params():
      self.update_software_params()
    # For slower operations
    try:
      dir_st = os.stat(self._params_dir)
      dir_stat: tuple[int, int] | None = (dir_st.st_mtime_ns, dir_st.st_ino)
    except OSError:
      dir_stat = None
      self._params_dir_stat = None

    if not force and dir_stat is not None and dir_stat == self._params_dir_stat:
      self.recording_audio = self._record_audio_param and self.started
      return

    # Update longitudinal control state
    try:
      cp_st = os.stat(self._car_params_path)
      cp_stat: tuple[int, int, int] | None = (cp_st.st_mtime_ns, cp_st.st_size, cp_st.st_ino)
    except OSError:
      cp_stat = None
      self._car_params_stat = None

    if cp_stat is None or cp_stat != self._car_params_stat:
      CP_bytes = self.params.get("CarParamsPersistent")
      if CP_bytes is not None:
        self._car_params_stat = cp_stat
        if CP_bytes != self._car_params_bytes:
          self.CP = messaging.log_from_bytes(CP_bytes, car.CarParams)
          self._car_params_bytes = CP_bytes
      else:
        self._car_params_stat = None

    if self.CP is not None:
      if self.CP.alphaLongitudinalAvailable:
        self.has_longitudinal_control = self.params.get_bool("AlphaLongitudinalEnabled")
      else:
        self.has_longitudinal_control = self.CP.openpilotLongitudinalControl

    self._record_audio_param = self.params.get_bool("RecordAudio")
    self.recording_audio = self._record_audio_param and self.started
    self.is_metric = self.params.get_bool("IsMetric")
    self.initial_cruise_speed = self.params.get("InitialCruiseSpeedKph", return_default=True)
    self.speed_limit_assist_enabled = self.params.get_bool("SpeedLimitAssistEnabled")
    self.speed_limit_offset_type = int(self.params.get("SpeedLimitOffsetType", return_default=True) or 0)
    self.speed_limit_offset = int(self.params.get("SpeedLimitOffset", return_default=True) or 0)
    self.display_brightness_mode = parse_display_brightness_mode(
      self.params.get("DisplayBrightnessMode", return_default=True)
    )
    self.always_on_dm = self.params.get_bool("AlwaysOnDM")
    self.personality_param = self.params.get("LongitudinalPersonality", return_default=True)
    self.navigation_enabled = self.params.get_bool("NavigationEnabled")

    try:
      nav_st = os.stat(self._nav_destination_path)
      nav_stat: tuple[int, int, int] | None = (nav_st.st_mtime_ns, nav_st.st_size, nav_st.st_ino)
    except OSError:
      nav_stat = None
      self._nav_destination_stat = None

    if nav_stat is None or nav_stat != self._nav_destination_stat:
      self.nav_destination_set = self.params.get("NavDestination") is not None
      self._nav_destination_stat = nav_stat

    self.chestnut_active = self.params.get("ChestnutActive")
    self.chestnut_loading = self.params.get_bool("ChestnutLoading")
    self.chestnut_alert = any(self.params.get(k) is not None for k in CHESTNUT_ALERT_KEYS)
    self._params_dir_stat = dir_stat

  def set_display_brightness_mode(self, mode: int | DisplayBrightnessMode) -> None:
    self.display_brightness_mode = parse_display_brightness_mode(int(mode))


class Device:
  def __init__(self):
    self._ignition = False
    self._interaction_time: float = -1
    self._override_interactive_timeout: int | None = None
    self._interactive_timeout_callbacks: list[Callable] = []
    self._prev_timed_out = False
    self._awake: bool = True

    self._offroad_brightness_override: int | None = None
    self._last_brightness: int = 0
    self._brightness_filter = FirstOrderFilter(BACKLIGHT_OFFROAD, 10.00, 1 / gui_app.target_fps)
    self._brightness_thread: threading.Thread | None = None
    self._brightness_event = threading.Event()
    self._brightness_target: int = 0

  @property
  def awake(self) -> bool:
    return self._awake

  @property
  def is_interacting(self) -> bool:
    return time.monotonic() <= self._interaction_time

  def set_override_interactive_timeout(self, timeout: int | None) -> None:
    # Override the interactive timeout duration temporarily
    self._override_interactive_timeout = timeout
    self._reset_interactive_timeout()

  @property
  def interactive_timeout(self) -> int:
    if self._override_interactive_timeout is not None:
      return self._override_interactive_timeout

    ignition_timeout = 10 if gui_app.big_ui() else 5
    return ignition_timeout if ui_state.ignition else 30

  def _reset_interactive_timeout(self) -> None:
    self._interaction_time = time.monotonic() + self.interactive_timeout

  def add_interactive_timeout_callback(self, callback: Callable):
    if callback not in self._interactive_timeout_callbacks:
      self._interactive_timeout_callbacks.append(callback)

  def remove_interactive_timeout_callback(self, callback: Callable):
    if callback in self._interactive_timeout_callbacks:
      self._interactive_timeout_callbacks.remove(callback)

  def update(self):
    self._start_brightness_thread()  # start thread after manager forks ui

    # do initial reset
    if self._interaction_time <= 0:
      self._reset_interactive_timeout()

    self._update_brightness()
    self._update_wakefulness()

  def _start_brightness_thread(self):
    if self._brightness_thread is None or not self._brightness_thread.is_alive():
      self._brightness_thread = threading.Thread(target=self._brightness_worker, daemon=True)
      self._brightness_thread.start()

  def _brightness_worker(self):
    drop_realtime()
    while True:
      self._brightness_event.wait()
      self._brightness_event.clear()
      HARDWARE.set_screen_brightness(self._brightness_target)

  def set_offroad_brightness(self, brightness: int | None):
    if brightness is None:
      self._offroad_brightness_override = None
    else:
      self._offroad_brightness_override = min(max(brightness, 0), 100)

  @staticmethod
  def _get_brightness_bounds(mode: DisplayBrightnessMode) -> tuple[float, float, int]:
    if mode == DisplayBrightnessMode.DIM:
      return BACKLIGHT_MIN * 0.35, 65.0, 35
    if mode == DisplayBrightnessMode.BRIGHT:
      return 50.0, 100.0, 80
    return BRIGHTNESS_MIN, 100.0, BACKLIGHT_OFFROAD

  def _update_brightness(self):
    mode = ui_state.display_brightness_mode
    onroad_min, onroad_max, default_offroad = self._get_brightness_bounds(mode)
    clipped_brightness: float = float(
      self._offroad_brightness_override if self._offroad_brightness_override is not None else default_offroad
    )

    if ui_state.started and ui_state.light_sensor >= 0:
      clipped_brightness = ui_state.light_sensor

      # CIE 1931 - https://www.photonstophotos.net/GeneralTopics/Exposure/Psychometric_Lightness_and_Gamma.htm
      if clipped_brightness <= 8:
        clipped_brightness = clipped_brightness / 903.3
      else:
        clipped_brightness = ((clipped_brightness + 16.0) / 116.0) ** 3.0

      clipped_brightness = float(np.interp(clipped_brightness, [0, 1], [onroad_min, onroad_max]))

    brightness = self._brightness_filter.update(clipped_brightness)
    if mode == DisplayBrightnessMode.BRIGHT:
      dim = 0.0
    else:
      dim = min(max(1.0 - brightness / BACKLIGHT_MIN, 0.0), MAX_SOFTWARE_DIM)
    gui_app.set_dim(dim)
    brightness = round(max(brightness, BACKLIGHT_MIN))
    if not self._awake:
      brightness = 0

    if brightness != self._last_brightness:
      self._brightness_target = brightness
      self._brightness_event.set()
      self._last_brightness = brightness

  def _update_wakefulness(self):
    # Handle interactive timeout
    ignition_just_turned_off = not ui_state.ignition and self._ignition
    self._ignition = ui_state.ignition

    if ignition_just_turned_off or any(ev.left_down for ev in gui_app.mouse_events):
      self._reset_interactive_timeout()

    interaction_timeout = not self.is_interacting
    if interaction_timeout and not self._prev_timed_out:
      for callback in list(self._interactive_timeout_callbacks):
        callback()
    self._prev_timed_out = interaction_timeout

    self._set_awake(ui_state.ignition or not interaction_timeout or PC)

  def _set_awake(self, on: bool):
    if on != self._awake:
      self._awake = on
      cloudlog.debug(f"setting display power {int(on)}")
      HARDWARE.set_display_power(on)
      gui_app.set_should_render(on)


# Global instance
ui_state = UIState()
device = Device()
