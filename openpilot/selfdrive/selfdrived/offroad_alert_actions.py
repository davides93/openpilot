from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class OffroadAlertActionId(StrEnum):
  SNOOZE_UPDATE = "snooze_update"
  OPEN_NETWORK = "open_network"
  OPEN_DEVICE = "open_device"
  OPEN_DRIVER_VIEW = "open_driver_view"
  OPEN_SOFTWARE = "open_software"
  SHOW_DONGLE_ID = "show_dongle_id"
  CONFIRM_UNINSTALL = "confirm_uninstall"
  ACKNOWLEDGE_EXCESSIVE_ACTUATION = "acknowledge_excessive_actuation"
  OPEN_PAIRING = "open_pairing"


@dataclass(frozen=True)
class OffroadAlertAction:
  id: OffroadAlertActionId
  label: str


def parse_offroad_alert_actions(alert_config: Mapping[str, Any]) -> tuple[OffroadAlertAction, ...]:
  raw_actions = alert_config.get("actions")
  if not raw_actions:
    return ()

  if not isinstance(raw_actions, list):
    raise ValueError(f"Expected 'actions' to be a list, got {type(raw_actions).__name__}")

  parsed: list[OffroadAlertAction] = []
  for entry in raw_actions:
    if not isinstance(entry, Mapping):
      raise ValueError(f"Expected action entry to be a mapping, got {type(entry).__name__}")
    raw_id = entry.get("id")
    label = entry.get("label")
    if not isinstance(raw_id, str):
      raise ValueError(f"Action entry missing string 'id': {entry!r}")
    if not isinstance(label, str) or not label.strip():
      raise ValueError(f"Action entry missing non-empty string 'label': {entry!r}")
    parsed.append(OffroadAlertAction(id=OffroadAlertActionId(raw_id), label=label))

  return tuple(parsed)


def load_offroad_alert_actions(alerts: Mapping[str, Mapping[str, Any]]) -> dict[str, tuple[OffroadAlertAction, ...]]:
  return {key: parse_offroad_alert_actions(config) for key, config in alerts.items()}
