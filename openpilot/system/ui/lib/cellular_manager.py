import queue
import time
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum

import requests

from openpilot.common.hardware import HARDWARE
from openpilot.common.serial import SerialException
from openpilot.common.swaglog import cloudlog
from openpilot.common.esim.base import LPABase, LPAError, LPAProfileNotFoundError, Profile
from openpilot.common.esim.esim import execute_and_process_notifications
from openpilot.common.esim.lpa import BPP_ERROR_MESSAGES, ES9P_ERROR_MESSAGES


class PollState(Enum):
  INITIALIZING = "initializing"
  READY = "ready"
  POLL_ERROR = "poll_error"


class OperationKind(Enum):
  DOWNLOAD = "download"
  SWITCH = "switch"
  DELETE = "delete"
  NICKNAME = "nickname"


@dataclass(frozen=True)
class EsimError:
  user_message: str
  recovery_hint: str
  retryable: bool
  technical_detail: str


_BPP_RECOVERY_HINTS: dict[str, tuple[str, bool]] = {
  BPP_ERROR_MESSAGES[9]: ("Select the existing profile from the list or use a new QR code.", False),
  BPP_ERROR_MESSAGES[10]: ("Delete an unused eSIM profile and try again.", False),
  BPP_ERROR_MESSAGES[12]: ("Request a new QR code from your carrier.", False),
}

_ES9P_RETRYABLE_MESSAGES: set[str] = {
  ES9P_ERROR_MESSAGES[('1.2', '8.1')],
}

_ES9P_USER_MESSAGES: set[str] = set(ES9P_ERROR_MESSAGES.values())

_OPERATION_FALLBACK_MESSAGES: dict[OperationKind | None, str] = {
  OperationKind.DOWNLOAD: "Could not install the eSIM profile.",
  OperationKind.SWITCH: "Could not switch the eSIM profile.",
  OperationKind.DELETE: "Could not delete the eSIM profile.",
  OperationKind.NICKNAME: "Could not rename the eSIM profile.",
  None: "eSIM operation failed.",
}


def classify_esim_error(exc: Exception, operation: OperationKind | None = None) -> EsimError:
  raw_message = str(exc).strip()
  technical_detail = f"{type(exc).__name__}: {raw_message}" if raw_message else type(exc).__name__

  if isinstance(exc, TimeoutError):
    return EsimError(
      user_message="The cellular modem did not respond in time.",
      recovery_hint="Wait a moment and try again.",
      retryable=True,
      technical_detail=technical_detail,
    )

  if isinstance(exc, SerialException):
    return EsimError(
      user_message="Could not communicate with the cellular modem.",
      recovery_hint="Wait a moment and try again. If this continues, reboot the device.",
      retryable=True,
      technical_detail=technical_detail,
    )

  if isinstance(exc, requests.RequestException):
    if isinstance(exc, requests.exceptions.Timeout):
      return EsimError(
        user_message="The carrier server did not respond in time.",
        recovery_hint="Check your internet connection and try again.",
        retryable=True,
        technical_detail=technical_detail,
      )
    if isinstance(exc, requests.exceptions.ConnectionError):
      return EsimError(
        user_message="Could not reach the carrier server.",
        recovery_hint="Check your internet connection and try again.",
        retryable=True,
        technical_detail=technical_detail,
      )
    if isinstance(exc, requests.exceptions.HTTPError):
      return EsimError(
        user_message="The carrier server returned an error.",
        recovery_hint="Wait a moment and try again, or contact your carrier.",
        retryable=True,
        technical_detail=technical_detail,
      )
    return EsimError(
      user_message="Network error while contacting the carrier server.",
      recovery_hint="Check your internet connection and try again.",
      retryable=True,
      technical_detail=technical_detail,
    )

  if isinstance(exc, LPAProfileNotFoundError):
    return EsimError(
      user_message="This eSIM profile was not found on the device.",
      recovery_hint="Refresh your profile list and try again.",
      retryable=False,
      technical_detail=technical_detail,
    )

  if isinstance(exc, LPAError):
    lower = raw_message.lower()
    if "refusing to delete a comma profile" in lower:
      return EsimError(
        user_message="The comma prime profile cannot be deleted.",
        recovery_hint="Switch to another profile instead.",
        retryable=False,
        technical_detail=technical_detail,
      )
    if "not found" in lower:
      return EsimError(
        user_message="This eSIM profile was not found on the device.",
        recovery_hint="Refresh your profile list and try again.",
        retryable=False,
        technical_detail=technical_detail,
      )
    if "catbusy" in lower:
      return EsimError(
        user_message="The eSIM chip is busy.",
        recovery_hint="Wait a moment and try again.",
        retryable=True,
        technical_detail=technical_detail,
      )
    if "disallowedbypolicy" in lower:
      return EsimError(
        user_message="This change is not allowed by your carrier's profile policy.",
        recovery_hint="Contact your carrier for help.",
        retryable=False,
        technical_detail=technical_detail,
      )
    if "profilenotindisabledstate" in lower:
      return EsimError(
        user_message="Switch to another profile before making this change.",
        recovery_hint="Activate a different profile first, then try again.",
        retryable=False,
        technical_detail=technical_detail,
      )
    return EsimError(
      user_message="The eSIM chip could not complete this request.",
      recovery_hint="Wait a moment and try again.",
      retryable=True,
      technical_detail=technical_detail,
    )

  if isinstance(exc, ValueError):
    if "nickname" in raw_message.lower():
      return EsimError(
        user_message="Profile nickname is too long.",
        recovery_hint="Use a shorter nickname and try again.",
        retryable=False,
        technical_detail=technical_detail,
      )
    if "activation code" in raw_message.lower():
      return EsimError(
        user_message="Invalid eSIM QR code.",
        recovery_hint="Check the QR code from your carrier and scan again.",
        retryable=False,
        technical_detail=technical_detail,
      )

  if isinstance(exc, RuntimeError):
    if raw_message in _BPP_RECOVERY_HINTS:
      hint, retryable = _BPP_RECOVERY_HINTS[raw_message]
      return EsimError(
        user_message=raw_message,
        recovery_hint=hint,
        retryable=retryable,
        technical_detail=technical_detail,
      )
    if raw_message in _ES9P_USER_MESSAGES:
      retryable = raw_message in _ES9P_RETRYABLE_MESSAGES
      hint = "Wait a moment and try again." if retryable else "Contact your carrier or use a new QR code."
      return EsimError(
        user_message=raw_message,
        recovery_hint=hint,
        retryable=retryable,
        technical_detail=technical_detail,
      )
    if "System time is not set" in raw_message:
      return EsimError(
        user_message="Device clock is not synced.",
        recovery_hint="Connect to the internet so the clock can sync, then try again.",
        retryable=True,
        technical_detail=technical_detail,
      )
    if "Confirmation code required" in raw_message:
      return EsimError(
        user_message="This eSIM profile requires a confirmation code.",
        recovery_hint="Use a QR code that does not require a confirmation code, or contact your carrier.",
        retryable=False,
        technical_detail=technical_detail,
      )
    if "Failed to open ISD-R" in raw_message:
      return EsimError(
        user_message="Could not connect to the eSIM chip.",
        recovery_hint="Wait a moment and try again. If this continues, reboot the device.",
        retryable=True,
        technical_detail=technical_detail,
      )
    if (
      "Missing +CGLA response" in raw_message
      or "AT command failed" in raw_message
      or "APDU failed" in raw_message
      or "send_apdu failed" in raw_message
    ):
      return EsimError(
        user_message="Communication with the eSIM chip was interrupted.",
        recovery_hint="Wait a moment and try again.",
        retryable=True,
        technical_detail=technical_detail,
      )
    if "AuthenticateServer rejected" in raw_message:
      if "insufficientMemory" in raw_message:
        return EsimError(
          user_message="Not enough memory on the eSIM chip.",
          recovery_hint="Delete an unused eSIM profile and try again.",
          retryable=False,
          technical_detail=technical_detail,
        )
      return EsimError(
        user_message="The carrier server could not be verified.",
        recovery_hint="Check the QR code or try again later.",
        retryable=True,
        technical_detail=technical_detail,
      )

  return EsimError(
    user_message=_OPERATION_FALLBACK_MESSAGES.get(operation, _OPERATION_FALLBACK_MESSAGES[None]),
    recovery_hint="Wait a moment and try again.",
    retryable=True,
    technical_detail=technical_detail,
  )


class CellularManager:
  PROFILE_POLL_INTERVAL_S = 5.0

  def __init__(self):
    self._lpa: LPABase | None = None
    self._profiles: list[Profile] = []
    self._busy: bool = False
    self._poll_state: PollState = PollState.INITIALIZING
    self._active_operation: OperationKind | None = None
    self._active_operation_iccid: str | None = None
    # re-probed every poll; SIM may be swapped at runtime on tray-accessible devices
    self._is_euicc: bool | None = None
    self._modem_state: dict = {}

    self._lock = threading.Lock()
    self._callback_lock = threading.Lock()
    self._callback_queue: list[Callable] = []

    self.on_profiles_updated: Callable[[], None] | None = None
    self.on_operation_finished: Callable[[OperationKind], None] | None = None
    self.on_operation_error: Callable[[EsimError], None] | None = None

    self._last_profile_poll: float = 0.0
    self._polling: bool = False

    # one thread does the work: starting one waits for it to run, which can take the UI a frame
    self._requests: queue.Queue[Callable[[], None]] = queue.Queue()
    threading.Thread(target=self._handle_requests, daemon=True).start()

  def _handle_requests(self):
    while True:
      self._requests.get()()

  @property
  def modem_state(self) -> dict:
    return self._modem_state

  def process_callbacks(self):
    with self._callback_lock:
      to_run, self._callback_queue = self._callback_queue, []
    for cb in to_run:
      cb()

    if not self._busy and not self._polling and time.monotonic() - self._last_profile_poll >= self.PROFILE_POLL_INTERVAL_S:
      self._last_profile_poll = time.monotonic()
      self._modem_state = HARDWARE.get_modem_state()
      self._poll_profiles()

  @property
  def profiles(self) -> list[Profile]:
    return self._profiles

  @property
  def active_profile(self) -> Profile | None:
    return next((p for p in self._profiles if p.enabled), None)

  @property
  def busy(self) -> bool:
    return self._busy

  @property
  def poll_state(self) -> PollState:
    return self._poll_state

  @property
  def active_operation(self) -> OperationKind | None:
    return self._active_operation

  @property
  def active_operation_iccid(self) -> str | None:
    return self._active_operation_iccid

  @property
  def is_euicc(self) -> bool | None:
    return self._is_euicc

  def _ensure_lpa(self) -> LPABase:
    if self._lpa is None:
      self._lpa = HARDWARE.get_sim_lpa()
    return self._lpa

  def _enqueue(self, cb: Callable):
    with self._callback_lock:
      self._callback_queue.append(cb)

  def _finish_poll_error(self):
    self._polling = False
    if not self._busy:
      self._poll_state = PollState.POLL_ERROR

  def _set_profiles(self, profiles: list[Profile]):
    self._profiles = profiles
    if self.on_profiles_updated:
      self.on_profiles_updated()

  def _finish(self, operation: OperationKind, profiles: list[Profile] | None = None, error: EsimError | None = None):
    self._busy = False
    self._active_operation = None
    self._active_operation_iccid = None
    # defer the next poll a full interval; the eUICC can briefly report stale state after an operation
    self._last_profile_poll = time.monotonic()
    if profiles is not None:
      self._poll_state = PollState.READY
      self._set_profiles(profiles)
    if error is not None:
      self.refresh_profiles()
      if self.on_operation_error:
        self.on_operation_error(error)
    elif self.on_operation_finished:
      self.on_operation_finished(operation)

  def _run_operation(
    self,
    operation: OperationKind,
    fn: Callable[[LPABase], None],
    error_msg: str,
    relist: bool = True,
    iccid: str | None = None,
  ):
    self._busy = True
    self._active_operation = operation
    self._active_operation_iccid = iccid

    def worker():
      try:
        with self._lock:
          lpa = self._ensure_lpa()
          fn(lpa)
          profiles = lpa.list_profiles() if relist else None
        self._enqueue(lambda: self._finish(operation=operation, profiles=profiles))
      except Exception as e:
        err = classify_esim_error(e, operation)
        cloudlog.exception(f"{error_msg}: {err.technical_detail}")
        self._enqueue(lambda: self._finish(operation=operation, error=err))

    self._requests.put(worker)

  def refresh_profiles(self):
    # next process_callbacks tick polls, respecting busy/polling guards
    self._last_profile_poll = 0.0

  def _poll_profiles(self):
    self._polling = True
    def worker():
      try:
        with self._lock:
          lpa = self._ensure_lpa()
          is_euicc = lpa.is_euicc()
          profiles = lpa.list_profiles() if is_euicc else []
        self._enqueue(lambda: self._finish_poll(is_euicc, profiles))
      except Exception:
        cloudlog.exception("Failed to poll eSIM profiles")
        self._enqueue(self._finish_poll_error)

    self._requests.put(worker)

  def _finish_poll(self, is_euicc: bool, profiles: list[Profile]):
    self._polling = False
    if self._busy:
      return
    if not is_euicc and self._is_euicc:
      # is_euicc() is False on any AT error (e.g. SIM busy during a profile refresh); confirm on the next poll
      self._is_euicc = None
      return
    self._is_euicc = is_euicc
    self._poll_state = PollState.READY
    self._set_profiles(profiles)

  def switch_profile(self, iccid: str):
    def switch(lpa: LPABase):
      execute_and_process_notifications(lpa, lambda: lpa.switch_profile(iccid))

    # optimistic: list_profiles() can briefly return stale enabled state after a switch
    self._set_profiles([replace(p, enabled=(p.iccid == iccid)) for p in self._profiles])
    self._run_operation(OperationKind.SWITCH, switch, "Failed to switch eSIM profile", relist=False, iccid=iccid)

  def delete_profile(self, iccid: str):
    def delete(lpa: LPABase):
      execute_and_process_notifications(lpa, lambda: lpa.delete_profile(iccid))

    self._run_operation(OperationKind.DELETE, delete, "Failed to delete eSIM profile", iccid=iccid)

  def download_profile(self, qr: str, nickname: str | None = None):
    self._run_operation(OperationKind.DOWNLOAD, lambda lpa: lpa.download_profile(qr, nickname), "Failed to download eSIM profile")

  def nickname_profile(self, iccid: str, nickname: str):
    self._run_operation(
      OperationKind.NICKNAME,
      lambda lpa: lpa.nickname_profile(iccid, nickname),
      "Failed to update eSIM profile nickname",
      iccid=iccid,
    )
