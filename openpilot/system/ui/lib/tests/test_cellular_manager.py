"""Unit tests for CellularManager typed states, structured eSIM error classification, and eSIM UI logic."""
import queue
import threading
import unittest
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

import requests

from openpilot.common.esim.base import LPABase, LPAError, LPAProfileNotFoundError, Profile
from openpilot.common.esim.lpa import BPP_ERROR_MESSAGES, ES9P_ERROR_MESSAGES
from openpilot.common.serial import SerialException
from openpilot.system.ui.lib.cellular_manager import (
  CellularManager,
  EsimError,
  OperationKind,
  PollState,
  classify_esim_error,
)

RAW_FORBIDDEN_TOKENS = ("AT+", "+CGLA", "+CME", "APDU", "ISD-R", "RuntimeError", "TimeoutError", "SerialException")


class FakeLPA(LPABase):
  def __init__(self, profiles: list[Profile] | None = None, euicc: bool = True):
    self.profiles: list[Profile] = list(profiles or [])
    self.euicc = euicc
    self.list_calls = 0
    self.poll_error: Exception | None = None
    self.op_error: Exception | None = None
    self.actions: list[tuple] = []

  def is_euicc(self) -> bool:
    if self.poll_error is not None:
      raise self.poll_error
    return self.euicc

  def list_profiles(self) -> list[Profile]:
    self.list_calls += 1
    if self.poll_error is not None:
      raise self.poll_error
    return list(self.profiles)

  def get_active_profile(self) -> Profile | None:
    return next((p for p in self.profiles if p.enabled), None)

  def switch_profile(self, iccid: str) -> None:
    self.actions.append(("switch", iccid))
    if self.op_error is not None:
      raise self.op_error

  def delete_profile(self, iccid: str) -> None:
    self.actions.append(("delete", iccid))
    if self.op_error is not None:
      raise self.op_error
    self.profiles = [p for p in self.profiles if p.iccid != iccid]

  def download_profile(self, qr: str, nickname: str | None = None) -> None:
    self.actions.append(("download", qr, nickname))
    if self.op_error is not None:
      raise self.op_error
    self.profiles.append(Profile(iccid="8901000000000000999", nickname=nickname or "", enabled=False, provider="Carrier"))

  def nickname_profile(self, iccid: str, nickname: str) -> None:
    self.actions.append(("nickname", iccid, nickname))
    if self.op_error is not None:
      raise self.op_error
    for p in self.profiles:
      if p.iccid == iccid:
        p.nickname = nickname


def _make_cm(lpa: FakeLPA, modem_state: dict | None = None) -> CellularManager:
  """Create a CellularManager without spawning its background daemon thread."""
  cm = CellularManager.__new__(CellularManager)
  cm._lpa = lpa
  cm._profiles = []
  cm._busy = False
  cm._poll_state = PollState.INITIALIZING
  cm._active_operation = None
  cm._active_operation_iccid = None
  cm._is_euicc = None
  cm._modem_state = dict(modem_state or {})
  cm._lock = threading.Lock()
  cm._callback_lock = threading.Lock()
  cm._callback_queue = []
  cm.on_profiles_updated = None
  cm.on_operation_finished = None
  cm.on_operation_error = None
  cm._last_profile_poll = 0.0
  cm._polling = False
  cm._requests = queue.Queue()
  return cm


def _drain(cm: CellularManager) -> None:
  while not cm._requests.empty():
    cm._requests.get_nowait()()
  with cm._callback_lock:
    cbs, cm._callback_queue = cm._callback_queue, []
  for cb in cbs:
    cb()


class TestClassifyEsimError(unittest.TestCase):
  def _assert_no_raw_jargon(self, err: EsimError) -> None:
    combined = f"{err.user_message} {err.recovery_hint}"
    for token in RAW_FORBIDDEN_TOKENS:
      assert token not in combined, f"Raw token {token!r} leaked into user-facing error: {combined!r}"

  def test_modem_and_lpa_low_level_errors_are_plain_and_retryable(self):
    cases = [
      TimeoutError("AT command timed out"),
      RuntimeError("Missing +CGLA response"),
      RuntimeError("Failed to open ISD-R after retries"),
      RuntimeError("Failed to open ISD-R application"),
      RuntimeError("AT command failed: +CME ERROR: 10"),
      RuntimeError("APDU failed with SW=6A82"),
      SerialException("device disconnected"),
    ]
    for exc in cases:
      err = classify_esim_error(exc, OperationKind.SWITCH)
      assert isinstance(err, EsimError)
      assert err.retryable is True
      assert err.user_message
      assert err.recovery_hint
      assert type(exc).__name__ in err.technical_detail
      self._assert_no_raw_jargon(err)

  def test_requests_exceptions_are_retryable(self):
    for exc in (
      requests.exceptions.Timeout("read timed out"),
      requests.exceptions.ConnectionError("dns failure"),
      requests.exceptions.HTTPError("503 Server Error"),
      requests.RequestException("generic network error"),
    ):
      err = classify_esim_error(exc, OperationKind.DOWNLOAD)
      assert err.retryable is True
      assert err.user_message
      assert err.recovery_hint
      self._assert_no_raw_jargon(err)

  def test_bpp_and_es9p_user_messages_preserved(self):
    for msg in BPP_ERROR_MESSAGES.values():
      err = classify_esim_error(RuntimeError(msg), OperationKind.DOWNLOAD)
      assert err.user_message == msg
      assert err.retryable is False
      assert err.recovery_hint

    for key, msg in ES9P_ERROR_MESSAGES.items():
      err = classify_esim_error(RuntimeError(msg), OperationKind.DOWNLOAD)
      assert err.user_message == msg
      assert err.retryable is (key == ('1.2', '8.1'))
      assert err.recovery_hint

  def test_lpa_errors_and_value_errors(self):
    err_not_found = classify_esim_error(LPAProfileNotFoundError("profile not found: 123"), OperationKind.DELETE)
    assert err_not_found.retryable is False
    self._assert_no_raw_jargon(err_not_found)

    err_comma = classify_esim_error(LPAError("refusing to delete a comma profile"), OperationKind.DELETE)
    assert err_comma.retryable is False
    assert "comma prime" in err_comma.user_message.lower()

    err_busy = classify_esim_error(LPAError("EnableProfile failed: catBusy (0x05)"), OperationKind.SWITCH)
    assert err_busy.retryable is True
    self._assert_no_raw_jargon(err_busy)

    err_qr = classify_esim_error(ValueError("Invalid activation code format"), OperationKind.DOWNLOAD)
    assert err_qr.retryable is False
    assert "QR" in err_qr.user_message

  def test_unknown_runtime_error_uses_clean_fallback(self):
    err = classify_esim_error(RuntimeError("AT+CGLA=1,4 failed SW=6985"), OperationKind.NICKNAME)
    assert err.retryable is True
    assert "rename" in err.user_message.lower()
    assert "SW=6985" in err.technical_detail
    self._assert_no_raw_jargon(err)


class TestCellularManagerStateAndOperations(unittest.TestCase):
  def test_poll_state_transitions(self):
    p1 = Profile(iccid="8901000000000000111", nickname="Work", enabled=True, provider="Carrier")
    lpa = FakeLPA(profiles=[p1], euicc=True)
    cm = _make_cm(lpa)

    assert cm.poll_state == PollState.INITIALIZING

    # Poll failure -> POLL_ERROR
    lpa.poll_error = TimeoutError("AT command timed out")
    with patch("openpilot.system.ui.lib.cellular_manager.cloudlog.exception") as log_exc:
      cm._poll_profiles()
      _drain(cm)
      assert log_exc.call_count == 1
    assert cm.poll_state == PollState.POLL_ERROR
    assert cm.active_profile is None

    # Poll recovery -> READY
    lpa.poll_error = None
    cm._poll_profiles()
    _drain(cm)
    assert cm.poll_state == PollState.READY
    assert cm.is_euicc is True
    assert cm.active_profile == p1

  def test_switch_profile_relist_false_emits_on_operation_finished(self):
    p1 = Profile(iccid="8901000000000000111", nickname="A", enabled=True, provider="Carrier")
    p2 = Profile(iccid="8901000000000000222", nickname="B", enabled=False, provider="Carrier")
    lpa = FakeLPA(profiles=[p1, p2])
    cm = _make_cm(lpa)
    cm._profiles = [p1, p2]
    cm._poll_state = PollState.READY

    finished: list[OperationKind] = []
    errors: list[EsimError] = []
    cm.on_operation_finished = finished.append
    cm.on_operation_error = errors.append

    with patch("openpilot.system.ui.lib.cellular_manager.execute_and_process_notifications", side_effect=lambda _lpa, fn: fn()):
      cm.switch_profile(p2.iccid)
      assert cm.busy is True
      assert cm.active_operation == OperationKind.SWITCH
      assert cm.active_operation_iccid == p2.iccid
      assert cm.active_profile is not None and cm.active_profile.iccid == p2.iccid

      _drain(cm)

    assert cm.busy is False
    assert cm.active_operation is None
    assert cm.active_operation_iccid is None
    assert lpa.list_calls == 0  # relist=False
    assert finished == [OperationKind.SWITCH]
    assert errors == []

  def test_download_delete_nickname_emit_finished_and_clear_state(self):
    p1 = Profile(iccid="8901000000000000111", nickname="A", enabled=False, provider="Carrier")
    lpa = FakeLPA(profiles=[p1])
    cm = _make_cm(lpa)
    cm._profiles = [p1]

    finished: list[OperationKind] = []
    cm.on_operation_finished = finished.append

    with patch("openpilot.system.ui.lib.cellular_manager.execute_and_process_notifications", side_effect=lambda _lpa, fn: fn()):
      cm.download_profile("LPA:1$smdp.example.com$MATCH", "Travel")
      assert cm.active_operation == OperationKind.DOWNLOAD
      assert cm.active_operation_iccid is None
      _drain(cm)

      cm.nickname_profile(p1.iccid, "Renamed")
      assert cm.active_operation == OperationKind.NICKNAME
      assert cm.active_operation_iccid == p1.iccid
      _drain(cm)

      cm.delete_profile(p1.iccid)
      assert cm.active_operation == OperationKind.DELETE
      assert cm.active_operation_iccid == p1.iccid
      _drain(cm)

    assert finished == [OperationKind.DOWNLOAD, OperationKind.NICKNAME, OperationKind.DELETE]
    assert cm.busy is False
    assert cm.active_operation is None
    assert cm.poll_state == PollState.READY

  def test_operation_errors_log_technical_detail_and_emit_structured_error(self):
    p1 = Profile(iccid="8901000000000000111", nickname="A", enabled=False, provider="Carrier")
    for exc in (
      TimeoutError("AT command timed out"),
      RuntimeError("Missing +CGLA response"),
      RuntimeError("Failed to open ISD-R after retries"),
    ):
      lpa = FakeLPA(profiles=[p1])
      lpa.op_error = exc
      cm = _make_cm(lpa)
      cm._profiles = [p1]

      finished: list[OperationKind] = []
      errors: list[EsimError] = []
      cm.on_operation_finished = finished.append
      cm.on_operation_error = errors.append

      with (
        patch("openpilot.system.ui.lib.cellular_manager.execute_and_process_notifications", side_effect=lambda _lpa, fn: fn()),
        patch("openpilot.system.ui.lib.cellular_manager.cloudlog.exception") as log_exc,
      ):
        cm.switch_profile(p1.iccid)
        _drain(cm)
        assert log_exc.call_count == 1
        assert str(exc) in log_exc.call_args[0][0]

      assert finished == []
      assert len(errors) == 1
      err = errors[0]
      assert isinstance(err, EsimError)
      assert err.retryable is True
      assert str(exc) in err.technical_detail
      for token in RAW_FORBIDDEN_TOKENS:
        assert token not in err.user_message
        assert token not in err.recovery_hint


class TestEsimNetworkButtonComputeState(unittest.TestCase):
  def _make_button(self, cm: CellularManager):
    from openpilot.selfdrive.ui.mici.layouts.settings.network import EsimNetworkButton, NetworkStrength
    btn = EsimNetworkButton.__new__(EsimNetworkButton)
    btn._cellular_manager = cm
    btn._cell_icons = cast(Any, {
      NetworkStrength.unknown: "icon_none",
      NetworkStrength.poor: "icon_low",
      NetworkStrength.moderate: "icon_med",
      NetworkStrength.good: "icon_high",
      NetworkStrength.great: "icon_full",
    })
    btn._cell_icon = cast(Any, lambda: "icon_full")
    return btn

  def test_initializing_shows_loading(self):
    cm = _make_cm(FakeLPA())
    btn = self._make_button(cm)
    assert btn._compute_state() == ("esim", "loading...", "icon_none")

  def test_poll_error_shows_unavailable(self):
    cm = _make_cm(FakeLPA())
    cm._poll_state = PollState.POLL_ERROR
    btn = self._make_button(cm)
    assert btn._compute_state() == ("esim", "unavailable", "icon_none")

  def test_ready_with_zero_enabled_profiles_shows_no_active_profile(self):
    p1 = Profile(iccid="8901000000000000111", nickname="Disabled", enabled=False, provider="Carrier")
    cm = _make_cm(FakeLPA(profiles=[p1]))
    cm._poll_state = PollState.READY
    cm._is_euicc = True
    cm._profiles = [p1]
    btn = self._make_button(cm)
    assert btn._compute_state() == ("esim", "no active profile", "icon_none")

  def test_active_profile_modem_states(self):
    p1 = Profile(iccid="8901000000000000111", nickname="Travel", enabled=True, provider="Carrier")
    cm = _make_cm(FakeLPA(profiles=[p1]))
    cm._poll_state = PollState.READY
    cm._is_euicc = True
    cm._profiles = [p1]
    btn = self._make_button(cm)

    # Empty modem_state -> not connected (not stuck on connecting...)
    cm._modem_state = {}
    assert btn._compute_state() == (p1.display_name, "not connected", "icon_full")

    # Disconnected state without IP -> not connected
    cm._modem_state = {"state": "DISCONNECTED", "ip_address": ""}
    assert btn._compute_state() == (p1.display_name, "not connected", "icon_full")

    # Connecting state without IP -> connecting...
    cm._modem_state = {"state": "CONNECTING", "ip_address": ""}
    assert btn._compute_state() == (p1.display_name, "connecting...", "icon_full")

    # Searching state without IP -> connecting...
    cm._modem_state = {"state": "SEARCHING", "ip_address": ""}
    assert btn._compute_state() == (p1.display_name, "connecting...", "icon_full")

    # Connected with IP -> IP address
    cm._modem_state = {"state": "CONNECTED", "ip_address": "10.12.34.56"}
    assert btn._compute_state() == (p1.display_name, "10.12.34.56", "icon_full")

  def test_physical_sim_states(self):
    cm = _make_cm(FakeLPA(euicc=False))
    cm._is_euicc = False
    cm._poll_state = PollState.READY
    btn = self._make_button(cm)

    cm._modem_state = {}
    assert btn._compute_state() == ("sim", "no sim", "icon_none")

    cm._modem_state = {"iccid": "8901000000000001234", "state": "DISCONNECTED"}
    assert btn._compute_state() == ("sim (...1234)", "not connected", "icon_full")

    cm._modem_state = {"iccid": "8901000000000001234", "ip_address": "10.0.0.5"}
    assert btn._compute_state() == ("sim (...1234)", "10.0.0.5", "icon_full")


class TestEsimUIWorkflows(unittest.TestCase):
  def test_esim_ui_progress_dialog_error_retry_and_prime_lock(self):
    from openpilot.selfdrive.ui.mici.layouts.settings.network import esim_ui

    p_comma = Profile(iccid="8985235000000000111", nickname="", enabled=True, provider="Webbing")
    p_other = Profile(iccid="8901000000000000222", nickname="Travel", enabled=False, provider="Carrier")
    lpa = FakeLPA(profiles=[p_comma, p_other])
    cm = _make_cm(lpa)
    cm._profiles = [p_comma, p_other]
    cm._poll_state = PollState.READY

    pushed: list = []
    dismissed: list = []

    class FakeProgressDialog:
      def __init__(self, title: str):
        self.title = title

      def dismiss(self, cb=None):
        dismissed.append(self.title)
        if cb is not None:
          cb()

    class FakeErrorDialog:
      def __init__(self, error: EsimError, on_retry=None):
        self.error = error
        self.on_retry = on_retry

    class FakeDescriptionDialog:
      def __init__(self, title: str, description: str, icon=None):
        self.title = title
        self.description = description

    full_prime = [False]
    lock_msg = "Full comma prime manages your cellular connection."

    with (
      patch.object(esim_ui, "EsimProgressDialog", FakeProgressDialog),
      patch.object(esim_ui, "EsimErrorDialog", FakeErrorDialog),
      patch.object(esim_ui, "SettingDescriptionDialog", FakeDescriptionDialog),
      patch.object(esim_ui.gui_app, "push_widget", side_effect=pushed.append),
      patch.object(esim_ui.gui_app, "texture", return_value=SimpleNamespace(width=64, height=64)),
      patch.object(esim_ui.gui_app, "font", return_value=MagicMock()),
    ):
      ui = esim_ui.EsimUI(
        cm,
        profiles_enabled=lambda: not full_prime[0],
        lock_reason=lambda: lock_msg if full_prime[0] else None,
      )

      # All 4 operations open a progress dialog and close it on completion
      with patch("openpilot.system.ui.lib.cellular_manager.execute_and_process_notifications", side_effect=lambda _lpa, fn: fn()):
        ui._download_profile("LPA:1$smdp.example.com$MATCH", "NewSIM")
        assert isinstance(pushed[-1], FakeProgressDialog)
        assert pushed[-1].title == "installing profile"
        _drain(cm)
        assert "installing profile" in dismissed

        # Download auto-triggers switch for the newly added single profile
        assert isinstance(pushed[-1], FakeProgressDialog)
        assert pushed[-1].title == "switching profile"
        _drain(cm)
        assert "switching profile" in dismissed

        ui._rename_profile(p_other, "Trip")
        assert pushed[-1].title == "renaming profile"
        _drain(cm)
        assert "renaming profile" in dismissed

        ui._delete_profile(p_other)
        assert pushed[-1].title == "deleting profile"
        _drain(cm)
        assert "deleting profile" in dismissed

      # Retryable error shows EsimErrorDialog with working on_retry
      lpa.op_error = TimeoutError("AT command timed out")
      with (
        patch("openpilot.system.ui.lib.cellular_manager.execute_and_process_notifications", side_effect=lambda _lpa, fn: fn()),
        patch("openpilot.system.ui.lib.cellular_manager.cloudlog.exception"),
      ):
        ui._on_profile_clicked(p_comma)
        _drain(cm)
      assert isinstance(pushed[-1], FakeErrorDialog)
      assert pushed[-1].error.retryable is True
      assert pushed[-1].on_retry is not None

      # Full comma prime lock shows lock info card and updates add profile subtitle
      full_prime[0] = True
      ui._update_state()
      assert ui._lock_info_btn.is_visible is True
      assert ui._add_profile_btn.value == "locked by prime"
      ui._on_lock_info_clicked()
      assert isinstance(pushed[-1], FakeDescriptionDialog)
      assert pushed[-1].description == lock_msg

      # Unlocking hides the lock info card and restores add profile subtitle
      full_prime[0] = False
      ui._update_state()
      assert ui._lock_info_btn.is_visible is False
      assert ui._add_profile_btn.value == "scan QR code"

  def test_qr_scanner_invalid_code_copy(self):
    from openpilot.selfdrive.ui.mici.layouts.settings.network import esim_ui
    import raylib_nb as rl

    scanner = esim_ui.QRScannerDialog.__new__(esim_ui.QRScannerDialog)
    scanner._camera_view = MagicMock()
    scanner._camera_view.frame = object()
    scanner._invalid_code_until = 10.0

    rendered_texts: list[str] = []
    with (
      patch.object(esim_ui.rl, "begin_scissor_mode"),
      patch.object(esim_ui.rl, "end_scissor_mode"),
      patch.object(esim_ui.rl, "get_time", return_value=5.0),
      patch.object(esim_ui, "gui_label", side_effect=lambda _r, text, **_kw: rendered_texts.append(text)),
    ):
      scanner._render(rl.Rectangle(0, 0, 536, 240))

    assert rendered_texts == ["invalid eSIM QR code"]


if __name__ == "__main__":
  unittest.main()
