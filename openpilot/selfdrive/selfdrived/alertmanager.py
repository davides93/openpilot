import copy
from datetime import UTC, datetime
import os
import json
import threading
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from openpilot.cereal import log
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.selfdrived.events import Alert, EmptyAlert, ET, EVENT_NAME, EventName, Priority
from openpilot.selfdrive.selfdrived.offroad_alert_actions import (
  OffroadAlertAction as OffroadAlertAction,
  OffroadAlertActionId as OffroadAlertActionId,
  load_offroad_alert_actions,
  parse_offroad_alert_actions as parse_offroad_alert_actions,
)

RECENT_DRIVING_ALERTS_KEY = "RecentDrivingAlerts"
MAX_RECENT_DRIVING_ALERTS = 50
MAX_RECENT_DRIVING_ALERTS_BYTES = 32 * 1024
ALERT_HISTORY_DEDUP_SECONDS = 10.0
ALERT_HISTORY_DEDUP_FRAMES = int(ALERT_HISTORY_DEDUP_SECONDS / DT_CTRL)

ALWAYS_PERSIST_EVENT_TYPES = frozenset({
  ET.IMMEDIATE_DISABLE,
  ET.SOFT_DISABLE,
  ET.NO_ENTRY,
})
PRIORITY_PERSIST_EVENT_TYPES = frozenset({
  ET.PERMANENT,
  ET.WARNING,
})

ALERT_STATUS_NAMES: dict[int, str] = {
  v: k for k, v in log.SelfdriveState.AlertStatus.schema.enumerants.items()
}

_FIELD_MAX_LENGTHS: dict[str, int] = {
  "alert_text_1": 160,
  "alert_text_2": 160,
  "alert_type": 96,
  "event_type": 32,
  "alert_status": 32,
  "timestamp": 32,
  "route": 96,
}

COLLISION_ALERT_TYPES = frozenset({
  f"{EVENT_NAME[EventName.fcw]}/{ET.PERMANENT}",
  f"{EVENT_NAME[EventName.aeb]}/{ET.PERMANENT}",
  f"{EVENT_NAME[EventName.stockAeb]}/{ET.PERMANENT}",
})
PROCESS_CRASH_ALERT_TYPES = frozenset({
  f"{EVENT_NAME[EventName.processNotRunning]}/{ET.IMMEDIATE_DISABLE}",
})


def _alert_tie_breaker(alert: Alert) -> int:
  if alert.alert_type in COLLISION_ALERT_TYPES:
    return 2
  if alert.alert_type in PROCESS_CRASH_ALERT_TYPES:
    return 1
  return 0


def _truncate_str(value: Any, max_len: int) -> str:
  if value is None:
    return ""
  text = str(value).strip()
  if len(text) <= max_len:
    return text
  if max_len <= 3:
    return text[:max_len]
  return text[:max_len - 3] + "..."


def _format_alert_status(alert_status: Any) -> str:
  if isinstance(alert_status, str):
    cleaned = alert_status.strip()
    if cleaned.isdigit():
      return ALERT_STATUS_NAMES.get(int(cleaned), "normal")
    return cleaned or "normal"
  try:
    raw = int(alert_status.raw) if hasattr(alert_status, "raw") else int(alert_status)
  except (TypeError, ValueError):
    return "normal"
  return ALERT_STATUS_NAMES.get(raw, "normal")


def should_persist_alert(alert: Alert) -> bool:
  if not alert.alert_type or (not alert.alert_text_1 and not alert.alert_text_2):
    return False
  if alert.event_type in ALWAYS_PERSIST_EVENT_TYPES:
    return True
  if alert.event_type in PRIORITY_PERSIST_EVENT_TYPES and alert.priority >= Priority.MID:
    return True
  return False


def _sanitize_history_record(record: dict[str, Any], default_route: str = "") -> dict[str, str]:
  route = record.get("route")
  if not isinstance(route, str) or not route.strip():
    route = default_route
  return {
    "alert_text_1": _truncate_str(record.get("alert_text_1", ""), _FIELD_MAX_LENGTHS["alert_text_1"]),
    "alert_text_2": _truncate_str(record.get("alert_text_2", ""), _FIELD_MAX_LENGTHS["alert_text_2"]),
    "alert_type": _truncate_str(record.get("alert_type", ""), _FIELD_MAX_LENGTHS["alert_type"]),
    "event_type": _truncate_str(record.get("event_type", ""), _FIELD_MAX_LENGTHS["event_type"]),
    "alert_status": _truncate_str(_format_alert_status(record.get("alert_status", "normal")), _FIELD_MAX_LENGTHS["alert_status"]),
    "timestamp": _truncate_str(record.get("timestamp", ""), _FIELD_MAX_LENGTHS["timestamp"]),
    "route": _truncate_str(route, _FIELD_MAX_LENGTHS["route"]),
  }


def append_recent_driving_alerts(
  params: Any,
  new_records: list[dict[str, Any]],
  current_route: str | None = None,
  *,
  max_entries: int = MAX_RECENT_DRIVING_ALERTS,
  max_bytes: int = MAX_RECENT_DRIVING_ALERTS_BYTES,
) -> list[dict[str, str]]:
  if not new_records:
    return []

  try:
    existing_raw = params.get(RECENT_DRIVING_ALERTS_KEY)
  except Exception:
    existing_raw = None

  entries: list[dict[str, str]] = []
  if isinstance(existing_raw, list):
    for item in existing_raw:
      if isinstance(item, dict):
        entries.append(_sanitize_history_record(item))

  route_str = current_route.strip() if isinstance(current_route, str) else ""
  for record in new_records:
    if isinstance(record, dict):
      entries.append(_sanitize_history_record(record, default_route=route_str))

  if len(entries) > max_entries:
    entries = entries[-max_entries:]

  while len(entries) > 1 and len(json.dumps(entries, separators=(",", ":")).encode("utf-8")) > max_bytes:
    entries.pop(0)

  params.put(RECENT_DRIVING_ALERTS_KEY, entries, block=True)
  return entries


with open(os.path.join(BASEDIR, "openpilot/selfdrive/selfdrived/alerts_offroad.json")) as f:
  OFFROAD_ALERTS = json.load(f)

OFFROAD_ALERT_ACTIONS = load_offroad_alert_actions(OFFROAD_ALERTS)


def set_offroad_alert(alert: str, show_alert: bool, extra_text: str | None = None) -> None:
  if show_alert:
    a = copy.copy(OFFROAD_ALERTS[alert])
    a['extra'] = extra_text or ''
    Params().put(alert, a, block=True)
  else:
    Params().remove(alert)


@dataclass
class AlertEntry:
  alert: Alert | None = None
  start_frame: int = -1
  end_frame: int = -1
  added_frame: int = -1

  def active(self, frame: int) -> bool:
    return frame <= self.end_frame

  def just_added(self, frame: int) -> bool:
    return self.active(frame) and frame == (self.added_frame + 1)

class AlertManager:
  def __init__(self):
    self.alerts: dict[str, AlertEntry] = defaultdict(AlertEntry)
    self.current_alert = EmptyAlert
    self._last_recorded_frame: dict[str, int] = {}
    self._pending_history: list[dict[str, str]] = []
    self._history_lock = threading.Lock()

  def _record_history_if_needed(self, frame: int, alert: Alert) -> None:
    if not should_persist_alert(alert):
      return

    last_frame = self._last_recorded_frame.get(alert.alert_type)
    if last_frame is not None and 0 <= (frame - last_frame) < ALERT_HISTORY_DEDUP_FRAMES:
      return

    self._last_recorded_frame[alert.alert_type] = frame
    record = _sanitize_history_record({
      "alert_text_1": alert.alert_text_1,
      "alert_text_2": alert.alert_text_2,
      "alert_type": alert.alert_type,
      "event_type": alert.event_type or "",
      "alert_status": alert.alert_status,
      "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
      "route": "",
    })
    with self._history_lock:
      self._pending_history.append(record)
      if len(self._pending_history) > MAX_RECENT_DRIVING_ALERTS:
        self._pending_history = self._pending_history[-MAX_RECENT_DRIVING_ALERTS:]

  def drain_history_queue(self) -> list[dict[str, str]]:
    with self._history_lock:
      if not self._pending_history:
        return []
      drained = self._pending_history
      self._pending_history = []
      return drained

  def add_many(self, frame: int, alerts: list[Alert]) -> None:
    for alert in alerts:
      entry = self.alerts[alert.alert_type]
      entry.alert = alert
      if not entry.just_added(frame):
        entry.start_frame = frame
      min_end_frame = entry.start_frame + alert.duration
      entry.end_frame = max(frame + 1, min_end_frame)
      entry.added_frame = frame
      self._record_history_if_needed(frame, alert)

  def process_alerts(self, frame: int, clear_event_types: set):
    ae = AlertEntry()
    for v in self.alerts.values():
      if not v.alert:
        continue

      if v.alert.event_type in clear_event_types:
        v.end_frame = -1

      # sort by priority first, then tie-breaker rank, then start_frame
      greater = ae.alert is None or (
        (v.alert.priority, _alert_tie_breaker(v.alert), v.start_frame)
        > (ae.alert.priority, _alert_tie_breaker(ae.alert), ae.start_frame)
      )
      if v.active(frame) and greater:
        ae = v

    self.current_alert = ae.alert if ae.alert is not None else EmptyAlert
