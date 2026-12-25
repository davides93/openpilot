from __future__ import annotations

from dataclasses import dataclass
import datetime
import math
from typing import Any

from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.system.ui.lib.multilang import tr, trn

TRIP_STATS_PARAM = "TripStats"
MIN_TRIP_DURATION_S = 10.0
MIN_TRIP_DISTANCE_M = 50.0
CHECKPOINT_INTERVAL_S = 60.0
MAX_DT_S = 2.0
MIN_VALID_TIMESTAMP = 1577836800  # 2020-01-01T00:00:00Z


def _non_negative_float(value: Any, default: float = 0.0) -> float:
  if isinstance(value, bool) or not isinstance(value, (int, float)):
    return default
  f = float(value)
  if not math.isfinite(f) or f < 0.0:
    return default
  return f


def _non_negative_int(value: Any, default: int = 0) -> int:
  if isinstance(value, bool) or not isinstance(value, (int, float)):
    return default
  if isinstance(value, float) and not math.isfinite(value):
    return default
  i = int(value)
  return i if i >= 0 else default


@dataclass(frozen=True, slots=True)
class TripRecord:
  distance_m: float = 0.0
  duration_s: float = 0.0
  engaged_s: float = 0.0
  disengagements: int = 0
  ended_at: int = 0

  @property
  def engagement_pct(self) -> int:
    if self.duration_s <= 0.0:
      return 0
    pct = round(100.0 * self.engaged_s / self.duration_s)
    return max(0, min(100, pct))

  def to_dict(self) -> dict[str, int | float]:
    data: dict[str, int | float] = {
      "distance_m": round(self.distance_m, 1),
      "duration_s": round(self.duration_s, 1),
      "engaged_s": round(self.engaged_s, 1),
      "disengagements": int(self.disengagements),
    }
    if self.ended_at >= MIN_VALID_TIMESTAMP:
      data["ended_at"] = int(self.ended_at)
    return data

  @classmethod
  def from_dict(cls, raw: Any) -> TripRecord | None:
    if not isinstance(raw, dict):
      return None
    distance_m = _non_negative_float(raw.get("distance_m"))
    duration_s = _non_negative_float(raw.get("duration_s"))
    engaged_s = min(_non_negative_float(raw.get("engaged_s")), duration_s)
    disengagements = _non_negative_int(raw.get("disengagements"))
    ended_at = _non_negative_int(raw.get("ended_at"))
    if duration_s < MIN_TRIP_DURATION_S or distance_m < MIN_TRIP_DISTANCE_M:
      return None
    return cls(
      distance_m=distance_m,
      duration_s=duration_s,
      engaged_s=engaged_s,
      disengagements=disengagements,
      ended_at=ended_at if ended_at >= MIN_VALID_TIMESTAMP else 0,
    )


@dataclass(frozen=True, slots=True)
class LifetimeStats:
  distance_m: float = 0.0
  duration_s: float = 0.0
  engaged_s: float = 0.0
  disengagements: int = 0
  drives: int = 0
  since: int = 0

  @property
  def engagement_pct(self) -> int:
    if self.duration_s <= 0.0:
      return 0
    pct = round(100.0 * self.engaged_s / self.duration_s)
    return max(0, min(100, pct))

  def to_dict(self) -> dict[str, int | float]:
    data: dict[str, int | float] = {
      "distance_m": round(self.distance_m, 1),
      "duration_s": round(self.duration_s, 1),
      "engaged_s": round(self.engaged_s, 1),
      "disengagements": int(self.disengagements),
      "drives": int(self.drives),
    }
    if self.since >= MIN_VALID_TIMESTAMP:
      data["since"] = int(self.since)
    return data

  @classmethod
  def from_dict(cls, raw: Any) -> LifetimeStats:
    if not isinstance(raw, dict):
      return cls()
    distance_m = _non_negative_float(raw.get("distance_m"))
    duration_s = _non_negative_float(raw.get("duration_s"))
    engaged_s = min(_non_negative_float(raw.get("engaged_s")), duration_s)
    disengagements = _non_negative_int(raw.get("disengagements"))
    drives = _non_negative_int(raw.get("drives"))
    since = _non_negative_int(raw.get("since"))
    return cls(
      distance_m=distance_m,
      duration_s=duration_s,
      engaged_s=engaged_s,
      disengagements=disengagements,
      drives=drives,
      since=since if since >= MIN_VALID_TIMESTAMP else 0,
    )


@dataclass(frozen=True, slots=True)
class TripStatsSnapshot:
  last_trip: TripRecord | None = None
  lifetime: LifetimeStats = LifetimeStats()


def _default_wall_clock() -> float:
  return datetime.datetime.now(datetime.UTC).timestamp()


class TripStatsTracker:
  def __init__(self, params: Params, *, wall_clock=_default_wall_clock):
    self._params = params
    self._wall_clock = wall_clock

    self._last_trip: TripRecord | None = None
    self._lifetime: LifetimeStats = LifetimeStats()

    # Active onroad session state
    self._active: bool = False
    self._last_update_t: float | None = None
    self._last_checkpoint_t: float = 0.0
    self._distance_m: float = 0.0
    self._duration_s: float = 0.0
    self._engaged_s: float = 0.0
    self._disengagements: int = 0
    self._prev_engaged: bool = False

    # Checkpointed deltas already applied to _lifetime during current drive
    self._cp_distance_m: float = 0.0
    self._cp_duration_s: float = 0.0
    self._cp_engaged_s: float = 0.0
    self._cp_disengagements: int = 0
    self._cp_drive_counted: bool = False

    self.reload()

  def reload(self) -> None:
    try:
      raw = self._params.get(TRIP_STATS_PARAM)
    except Exception:
      cloudlog.exception("Failed to read TripStats param")
      raw = None

    if not isinstance(raw, dict):
      self._last_trip = None
      self._lifetime = LifetimeStats()
      return

    self._last_trip = TripRecord.from_dict(raw.get("last_trip"))
    self._lifetime = LifetimeStats.from_dict(raw.get("lifetime"))

  def snapshot(self) -> TripStatsSnapshot:
    return TripStatsSnapshot(last_trip=self._last_trip, lifetime=self._lifetime)

  def _reset_active(self) -> None:
    self._active = False
    self._last_update_t = None
    self._last_checkpoint_t = 0.0
    self._distance_m = 0.0
    self._duration_s = 0.0
    self._engaged_s = 0.0
    self._disengagements = 0
    self._prev_engaged = False
    self._cp_distance_m = 0.0
    self._cp_duration_s = 0.0
    self._cp_engaged_s = 0.0
    self._cp_disengagements = 0
    self._cp_drive_counted = False

  def _current_timestamp(self) -> int:
    try:
      ts = int(self._wall_clock())
    except Exception:
      return 0
    return ts if ts >= MIN_VALID_TIMESTAMP else 0

  def _qualifies(self) -> bool:
    return self._duration_s >= MIN_TRIP_DURATION_S and self._distance_m >= MIN_TRIP_DISTANCE_M

  def _commit_active_to_storage(self, *, block: bool = False) -> None:
    now_ts = self._current_timestamp()

    delta_dist = max(0.0, self._distance_m - self._cp_distance_m)
    delta_dur = max(0.0, self._duration_s - self._cp_duration_s)
    delta_eng = max(0.0, self._engaged_s - self._cp_engaged_s)
    delta_dis = max(0, self._disengagements - self._cp_disengagements)
    delta_drives = 0 if self._cp_drive_counted else 1

    since = self._lifetime.since
    if since < MIN_VALID_TIMESTAMP and now_ts >= MIN_VALID_TIMESTAMP:
      since = now_ts

    self._last_trip = TripRecord(
      distance_m=self._distance_m,
      duration_s=self._duration_s,
      engaged_s=min(self._engaged_s, self._duration_s),
      disengagements=self._disengagements,
      ended_at=now_ts,
    )
    new_duration = self._lifetime.duration_s + delta_dur
    self._lifetime = LifetimeStats(
      distance_m=self._lifetime.distance_m + delta_dist,
      duration_s=new_duration,
      engaged_s=min(self._lifetime.engaged_s + delta_eng, new_duration),
      disengagements=self._lifetime.disengagements + delta_dis,
      drives=self._lifetime.drives + delta_drives,
      since=since,
    )

    self._cp_distance_m = self._distance_m
    self._cp_duration_s = self._duration_s
    self._cp_engaged_s = self._engaged_s
    self._cp_disengagements = self._disengagements
    self._cp_drive_counted = True

    payload: dict[str, Any] = {
      "last_trip": self._last_trip.to_dict(),
      "lifetime": self._lifetime.to_dict(),
    }
    try:
      self._params.put(TRIP_STATS_PARAM, payload, block=block)
    except Exception:
      cloudlog.exception("Failed to write TripStats param")

  def on_drive_start(self, now: float) -> None:
    self._reset_active()
    self._active = True
    self._last_update_t = now
    self._last_checkpoint_t = now

  def update(self, now: float, v_ego: float, engaged: bool) -> None:
    if not self._active:
      self.on_drive_start(now)
      return

    if self._last_update_t is None:
      self._last_update_t = now
      return

    dt = now - self._last_update_t
    self._last_update_t = now
    if dt > 0.0:
      dt = min(dt, MAX_DT_S)
      speed = float(v_ego) if isinstance(v_ego, (int, float)) and math.isfinite(v_ego) else 0.0
      speed = max(speed, 0.0)
      self._distance_m += speed * dt
      self._duration_s += dt
      if engaged:
        self._engaged_s += dt

    if self._prev_engaged and not engaged:
      self._disengagements += 1
    self._prev_engaged = engaged

    if now - self._last_checkpoint_t >= CHECKPOINT_INTERVAL_S:
      self._last_checkpoint_t = now
      if self._qualifies():
        self._commit_active_to_storage(block=True)

  def on_drive_end(self, now: float) -> None:
    if not self._active:
      return
    if self._qualifies():
      self._commit_active_to_storage(block=True)
    self._reset_active()


def format_distance(distance_m: float, is_metric: bool) -> str:
  dist = max(0.0, distance_m)
  if is_metric:
    value = dist / 1000.0
    unit = tr("km")
  else:
    value = dist * CV.METER_TO_MILE
    unit = tr("mi")

  if round(value, 1) >= 1000.0:
    return f"{value:,.0f} {unit}"
  return f"{value:.1f} {unit}"


def format_duration(duration_s: float) -> str:
  total_s = max(0.0, duration_s)
  if total_s < 60.0:
    return f"{round(total_s)} {tr('sec')}"
  if total_s < 3600.0:
    return f"{round(total_s / 60.0)} {tr('min')}"
  if total_s < 36000.0:
    hours = int(total_s // 3600.0)
    minutes = round((total_s % 3600.0) / 60.0)
    if minutes >= 60:
      hours += 1
      minutes = 0
    if minutes > 0:
      return f"{hours} {tr('hr')} {minutes} {tr('min')}"
    return f"{hours} {tr('hr')}"
  return f"{round(total_s / 3600.0):,} {tr('hr')}"


def format_engagement_pct(pct: int) -> str:
  return f"{max(0, min(100, int(pct)))}%"


def format_disengagements(count: int) -> str:
  n = max(0, int(count))
  return trn("{} disengagement", "{} disengagements", n).format(n)


def format_drives(count: int) -> str:
  n = max(0, int(count))
  return trn("{} drive", "{} drives", n).format(n)


def format_trip_timestamp(ended_at: int, *, now_ts: float | None = None) -> str:
  if ended_at < MIN_VALID_TIMESTAMP:
    return ""
  dt = datetime.datetime.fromtimestamp(ended_at)
  now_dt = datetime.datetime.fromtimestamp(now_ts) if now_ts is not None else datetime.datetime.now()
  time_str = dt.strftime("%I:%M %p").lstrip("0")
  if dt.date() == now_dt.date():
    return tr("Today {}").format(time_str)
  if dt.date() == (now_dt.date() - datetime.timedelta(days=1)):
    return tr("Yesterday {}").format(time_str)
  return dt.strftime("%b %d").replace(" 0", " ")


def format_since_month(since_ts: int) -> str:
  if since_ts < MIN_VALID_TIMESTAMP:
    return ""
  dt = datetime.datetime.fromtimestamp(since_ts)
  return tr("Since {}").format(dt.strftime("%b %Y"))


def format_mici_home_summary(last_trip: TripRecord | None, is_metric: bool) -> str:
  if last_trip is None:
    return ""
  return tr("Last: {} · {} · {}").format(
    format_distance(last_trip.distance_m, is_metric),
    format_duration(last_trip.duration_s),
    format_engagement_pct(last_trip.engagement_pct),
  )
