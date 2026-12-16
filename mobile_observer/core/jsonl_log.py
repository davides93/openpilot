"""Log JSONL del Mobile Observer (vedi docs/mobile_observer/LOG_FORMAT.md).

Una riga per evento: {"t": <secondi monotoni>, "type": <str>, "d": {...}}.
Il primo evento deve essere "meta".
"""
import json
from collections.abc import Iterator
from pathlib import Path

EVENT_TYPES = {"meta", "gps", "imu", "frame", "obd", "model", "cmd"}


class JsonlWriter:
  def __init__(self, path: str | Path):
    self._f = open(path, "w", encoding="utf-8")

  def write(self, t: float, type_: str, d: dict) -> None:
    if type_ not in EVENT_TYPES:
      raise ValueError(f"tipo evento sconosciuto: {type_}")
    self._f.write(json.dumps({"t": t, "type": type_, "d": d}, separators=(",", ":")) + "\n")

  def close(self) -> None:
    self._f.close()

  def __enter__(self):
    return self

  def __exit__(self, *a):
    self.close()


def read_events(path: str | Path) -> Iterator[dict]:
  with open(path, encoding="utf-8") as f:
    for i, line in enumerate(f):
      if not line.strip():
        continue
      ev = json.loads(line)
      if not {"t", "type", "d"} <= ev.keys():
        raise ValueError(f"riga {i + 1}: campi mancanti")
      if i == 0 and ev["type"] != "meta":
        raise ValueError("il primo evento deve essere 'meta'")
      yield ev
