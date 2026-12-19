from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
import time

from openpilot.common.api import get_key_pair
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.common.time_helpers import system_time_valid
from openpilot.system.athena.registration import UNREGISTERED_DONGLE_ID
from openpilot.system.ui.lib.multilang import tr


class PairingReadinessError(Enum):
  NONE = "none"
  TIME_INVALID = "time_invalid"
  UNREGISTERED = "unregistered"
  NO_SIGNING_KEY = "no_signing_key"


@dataclass(frozen=True)
class PairingReadiness:
  ready: bool
  error: PairingReadinessError = PairingReadinessError.NONE
  message: str = ""


class PairingState(Enum):
  READY = "ready"
  ERROR = "error"
  PAIRED = "paired"


def check_pairing_readiness(
  params: Params | None = None,
  *,
  time_valid: Callable[[], bool] = system_time_valid,
  key_pair_provider: Callable[[], tuple[str | None, str | None, str | None]] = get_key_pair,
) -> PairingReadiness:
  if not time_valid():
    return PairingReadiness(
      ready=False,
      error=PairingReadinessError.TIME_INVALID,
      message=tr("Please connect to Wi-Fi to complete initial pairing"),
    )

  params_obj = params if params is not None else Params()
  dongle_id = params_obj.get("DongleId")
  if not dongle_id or dongle_id == UNREGISTERED_DONGLE_ID:
    return PairingReadiness(
      ready=False,
      error=PairingReadinessError.UNREGISTERED,
      message=tr("Device must be registered with the comma.ai backend to pair."),
    )

  _, private_key, _ = key_pair_provider()
  if not private_key:
    return PairingReadiness(
      ready=False,
      error=PairingReadinessError.NO_SIGNING_KEY,
      message=tr("Device signing key is unavailable. Please reboot or complete setup to pair."),
    )

  return PairingReadiness(ready=True)


class PairingController:
  """Shared state controller for device pairing QR generation, retries, and confirmation."""

  QR_REFRESH_INTERVAL = 300.0  # 5 minutes for valid QR codes
  ERROR_RETRY_INTERVAL = 5.0  # short retry backoff on failure
  PAIRED_CONFIRM_DURATION = 2.0  # seconds to show pairing confirmation before closing

  def __init__(
    self,
    url_provider: Callable[[], str | None],
    *,
    clock: Callable[[], float] = time.monotonic,
    qr_refresh_interval: float = QR_REFRESH_INTERVAL,
    error_retry_interval: float = ERROR_RETRY_INTERVAL,
    paired_confirm_duration: float = PAIRED_CONFIRM_DURATION,
  ):
    self._url_provider = url_provider
    self._clock = clock
    self.qr_refresh_interval = qr_refresh_interval
    self.error_retry_interval = error_retry_interval
    self.paired_confirm_duration = paired_confirm_duration

    self.state: PairingState = PairingState.READY
    self.pairing_url: str | None = None
    self.error_message: str | None = None
    self.paired_at: float | None = None
    self.should_dismiss: bool = False
    self._last_attempt: float = float("-inf")

  def refresh(self, now: float | None = None) -> bool:
    current_time = self._clock() if now is None else now
    self._last_attempt = current_time
    try:
      url = self._url_provider()
    except Exception:
      cloudlog.exception("Failed to generate pairing URL")
      url = None

    if not url:
      self.state = PairingState.ERROR
      self.pairing_url = None
      self.error_message = tr("Unable to generate pairing code. Tap Retry to try again.")
      return False

    self.state = PairingState.READY
    self.pairing_url = url
    self.error_message = None
    return True

  def retry(self, now: float | None = None) -> bool:
    if self.state == PairingState.PAIRED:
      return False
    return self.refresh(now=now)

  def mark_qr_error(self, message: str | None = None, now: float | None = None) -> None:
    if self.state == PairingState.PAIRED:
      return
    current_time = self._clock() if now is None else now
    self.state = PairingState.ERROR
    self.pairing_url = None
    self.error_message = message or tr("Unable to render pairing QR code. Tap Retry to try again.")
    self._last_attempt = current_time

  def update(self, is_paired: bool, now: float | None = None) -> bool:
    current_time = self._clock() if now is None else now

    if is_paired:
      if self.state != PairingState.PAIRED:
        self.state = PairingState.PAIRED
        self.paired_at = current_time
        self.error_message = None
      if self.paired_at is not None and current_time - self.paired_at >= self.paired_confirm_duration:
        self.should_dismiss = True
      return False

    if self.state == PairingState.PAIRED:
      # Reset if device became unpaired while still open
      self.state = PairingState.READY
      self.paired_at = None
      self.should_dismiss = False
      self._last_attempt = float("-inf")

    interval = self.error_retry_interval if self.state == PairingState.ERROR else self.qr_refresh_interval
    if current_time - self._last_attempt >= interval:
      return self.refresh(now=current_time)

    return False
