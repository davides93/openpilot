from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
import time
from typing import Protocol

from openpilot.common.hardware.hw import Paths
from openpilot.common.hardware.usb import chestnut_on_primary_usb, usb_host_connected
from openpilot.system.hardware.usb_export import (
  DashcamSegment,
  ExportSummary,
  ParamsLike,
  scan_dashcam_segments,
  summarize_segments,
)


class UIStateLike(Protocol):
  @property
  def ignition(self) -> bool: ...

  @property
  def chestnut_present(self) -> bool: ...

  @property
  def params(self) -> ParamsLike: ...

  def is_offroad(self) -> bool: ...


class DeviceLike(Protocol):
  def set_override_interactive_timeout(self, timeout: int | None) -> None: ...


class UsbExportBlockReason(Enum):
  NOT_OFFROAD = "not_offroad"
  CHESTNUT_PRESENT = "chestnut_present"


@dataclass(frozen=True)
class UsbExportUpdateResult:
  should_dismiss: bool = False
  state_changed: bool = False


class UsbExportSession:
  """Shared UI session controller for offroad read-only USB dashcam export."""

  HOST_POLL_INTERVAL = 0.25
  INTERACTIVE_TIMEOUT = 300

  def __init__(
    self,
    *,
    ui_state: UIStateLike | None = None,
    device: DeviceLike | None = None,
    chestnut_on_primary_usb: Callable[[], bool] = chestnut_on_primary_usb,
    usb_host_connected: Callable[[], bool] = usb_host_connected,
    scan_dashcam_segments: Callable[[Path | str], list[DashcamSegment]] = scan_dashcam_segments,
    log_root_provider: Callable[[], Path | str] = Paths.log_root,
    clock: Callable[[], float] = time.monotonic,
    host_poll_interval: float = HOST_POLL_INTERVAL,
  ):
    if ui_state is None or device is None:
      from openpilot.selfdrive.ui.ui_state import device as default_device, ui_state as default_ui_state

      if ui_state is None:
        ui_state = default_ui_state
      if device is None:
        device = default_device

    self._ui_state: UIStateLike = ui_state
    self._device: DeviceLike = device
    self._chestnut_on_primary_usb = chestnut_on_primary_usb
    self._usb_host_connected = usb_host_connected
    self._scan_dashcam_segments = scan_dashcam_segments
    self._log_root_provider = log_root_provider
    self._clock = clock
    self.host_poll_interval = host_poll_interval

    self._active = False
    self._blocked_reason: UsbExportBlockReason | None = None
    self._host_connected = False
    self._last_host_poll = 0.0
    self._summary = ExportSummary(0, 0, 0, 0)
    self._adb_was_enabled = False

  @property
  def active(self) -> bool:
    return self._active

  @property
  def host_connected(self) -> bool:
    return self._host_connected

  @property
  def blocked_reason(self) -> UsbExportBlockReason | None:
    return self._blocked_reason

  @property
  def summary(self) -> ExportSummary:
    return self._summary

  @property
  def adb_was_enabled(self) -> bool:
    return self._adb_was_enabled

  def _disable_export(self) -> None:
    if self._active or self._ui_state.params.get_bool("UsbExportMode"):
      self._ui_state.params.put_bool("UsbExportMode", False, block=True)
    self._active = False

  def start(self) -> bool:
    self._device.set_override_interactive_timeout(self.INTERACTIVE_TIMEOUT)
    if not self._ui_state.is_offroad() or self._ui_state.ignition:
      self._blocked_reason = UsbExportBlockReason.NOT_OFFROAD
      return False
    if self._ui_state.chestnut_present or self._chestnut_on_primary_usb():
      self._blocked_reason = UsbExportBlockReason.CHESTNUT_PRESENT
      return False

    self._blocked_reason = None
    self._adb_was_enabled = self._ui_state.params.get_bool("AdbEnabled")
    segments = self._scan_dashcam_segments(self._log_root_provider())
    self._summary = summarize_segments(segments)
    self._ui_state.params.put_bool("UsbExportMode", True, block=True)
    self._active = True
    self._host_connected = self._usb_host_connected()
    self._last_host_poll = self._clock()
    return True

  def stop(self) -> None:
    self._disable_export()
    self._device.set_override_interactive_timeout(None)

  def update(self) -> UsbExportUpdateResult:
    if self._ui_state.ignition or not self._ui_state.is_offroad():
      was_active = self._active
      self._disable_export()
      return UsbExportUpdateResult(should_dismiss=True, state_changed=was_active)

    if not self._active:
      return UsbExportUpdateResult()

    if self._ui_state.chestnut_present or self._chestnut_on_primary_usb():
      self._disable_export()
      self._blocked_reason = UsbExportBlockReason.CHESTNUT_PRESENT
      return UsbExportUpdateResult(should_dismiss=False, state_changed=True)

    now = self._clock()
    if now - self._last_host_poll >= self.host_poll_interval:
      connected = self._usb_host_connected()
      self._last_host_poll = now
      state_changed = connected != self._host_connected
      self._host_connected = connected
      if connected:
        self._device.set_override_interactive_timeout(self.INTERACTIVE_TIMEOUT)
      return UsbExportUpdateResult(should_dismiss=False, state_changed=state_changed)

    return UsbExportUpdateResult()
