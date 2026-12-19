import unittest
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.selfdrive.ui.layouts.settings.device import DeviceLayout
from openpilot.selfdrive.ui.lib.pairing import (
  PairingController,
  PairingReadiness,
  PairingReadinessError,
  PairingState,
  check_pairing_readiness,
)
from openpilot.selfdrive.ui.lib.prime_state import PrimeState
from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import PairBigButton
from openpilot.selfdrive.ui.mici.layouts.settings.device.prime import PrimeScroller
from openpilot.selfdrive.ui.mici.widgets.qr import QR
from openpilot.selfdrive.ui.widgets.pairing_dialog import PairingDialog
from openpilot.selfdrive.ui.widgets.setup import SetupWidget
from openpilot.system.athena.registration import UNREGISTERED_DONGLE_ID
from openpilot.system.ui.lib.application import MousePos


def _mock_params(dongle_id: str | None = "1234567890abcdef") -> MagicMock:
  params = MagicMock()
  params.get.side_effect = lambda key: dongle_id if key == "DongleId" else None
  return params


class TestPairingReadiness(unittest.TestCase):
  def test_ready_when_all_prerequisites_met(self):
    readiness = check_pairing_readiness(
      _mock_params("1234567890abcdef"),
      time_valid=lambda: True,
      key_pair_provider=lambda: ("RS256", "private-key", "public-key"),
    )
    assert readiness.ready
    assert readiness.error == PairingReadinessError.NONE
    assert readiness.message == ""

  def test_blocked_when_system_time_invalid(self):
    readiness = check_pairing_readiness(
      _mock_params("1234567890abcdef"),
      time_valid=lambda: False,
      key_pair_provider=lambda: ("RS256", "private-key", "public-key"),
    )
    assert not readiness.ready
    assert readiness.error == PairingReadinessError.TIME_INVALID
    assert "Wi-Fi" in readiness.message

  def test_blocked_when_unregistered_or_missing_dongle_id(self):
    for dongle_id in (None, "", UNREGISTERED_DONGLE_ID):
      readiness = check_pairing_readiness(
        _mock_params(dongle_id),
        time_valid=lambda: True,
        key_pair_provider=lambda: ("RS256", "private-key", "public-key"),
      )
      assert not readiness.ready
      assert readiness.error == PairingReadinessError.UNREGISTERED
      assert "registered" in readiness.message

  def test_blocked_when_signing_key_missing(self):
    readiness = check_pairing_readiness(
      _mock_params("1234567890abcdef"),
      time_valid=lambda: True,
      key_pair_provider=lambda: (None, None, None),
    )
    assert not readiness.ready
    assert readiness.error == PairingReadinessError.NO_SIGNING_KEY
    assert "signing key" in readiness.message.lower()


class TestPrimeStatePairingUrl(unittest.TestCase):
  def _build_prime_state(self, dongle_id: str | None) -> PrimeState:
    state = object.__new__(PrimeState)
    state._params = _mock_params(dongle_id)
    state._thread = None
    state._running = False
    return state

  def test_get_pairing_url_returns_signed_url(self):
    state = self._build_prime_state("1234567890abcdef")
    fake_api = MagicMock()
    fake_api.get_token.return_value = "signed-jwt-token"
    with patch("openpilot.selfdrive.ui.lib.prime_state.Api", return_value=fake_api) as mock_api:
      url = state.get_pairing_url()
    mock_api.assert_called_once_with("1234567890abcdef")
    fake_api.get_token.assert_called_once_with({"pair": True})
    assert url == "https://connect.comma.ai/?pair=signed-jwt-token"

  def test_get_pairing_url_returns_none_on_signing_error(self):
    state = self._build_prime_state("1234567890abcdef")
    fake_api = MagicMock()
    fake_api.get_token.side_effect = RuntimeError("private key is not configured")
    with patch("openpilot.selfdrive.ui.lib.prime_state.Api", return_value=fake_api):
      url = state.get_pairing_url()
    assert url is None
    assert url != "https://connect.comma.ai/?pair="

  def test_get_pairing_url_returns_none_when_unregistered(self):
    for dongle_id in (None, "", UNREGISTERED_DONGLE_ID):
      state = self._build_prime_state(dongle_id)
      with patch("openpilot.selfdrive.ui.lib.prime_state.Api") as mock_api:
        url = state.get_pairing_url()
      assert url is None
      mock_api.assert_not_called()


class TestPairingController(unittest.TestCase):
  def test_ready_state_and_300s_refresh_timer(self):
    now = [100.0]
    urls = iter(["https://connect.comma.ai/?pair=tok1", "https://connect.comma.ai/?pair=tok2"])
    controller = PairingController(lambda: next(urls), clock=lambda: now[0])

    assert controller.update(is_paired=False) is True
    assert controller.state == PairingState.READY
    assert controller.pairing_url == "https://connect.comma.ai/?pair=tok1"

    # Should not refresh before 300 seconds
    now[0] += 299.0
    assert controller.update(is_paired=False) is False
    assert controller.pairing_url == "https://connect.comma.ai/?pair=tok1"

    # Refreshes at 300 seconds
    now[0] += 1.0
    assert controller.update(is_paired=False) is True
    assert controller.pairing_url == "https://connect.comma.ai/?pair=tok2"

  def test_error_backoff_is_short_not_300s(self):
    now = [10.0]
    results = iter([None, "https://connect.comma.ai/?pair=recovered"])
    controller = PairingController(lambda: next(results), clock=lambda: now[0])

    assert controller.update(is_paired=False) is False
    assert controller.state == PairingState.ERROR
    assert controller.pairing_url is None
    assert controller.error_message

    # Before retry interval (5s) -> still ERROR, no call yet
    now[0] += 4.0
    assert controller.update(is_paired=False) is False
    assert controller.state == PairingState.ERROR

    # At 5s -> retries automatically (well before 300s)
    now[0] += 1.0
    assert controller.update(is_paired=False) is True
    assert controller.state == PairingState.READY
    assert controller.pairing_url == "https://connect.comma.ai/?pair=recovered"
    assert controller.error_message is None

  def test_manual_retry_recovers_immediately(self):
    now = [50.0]
    results = iter([None, "https://connect.comma.ai/?pair=manual"])
    controller = PairingController(lambda: next(results), clock=lambda: now[0])

    assert controller.update(is_paired=False) is False
    assert controller.state == PairingState.ERROR

    # Immediate manual retry without advancing clock
    assert controller.retry() is True
    assert controller.state == PairingState.READY
    assert controller.pairing_url == "https://connect.comma.ai/?pair=manual"

  def test_mark_qr_error_uses_short_retry_backoff(self):
    now = [0.0]
    calls = 0

    def provider():
      nonlocal calls
      calls += 1
      return f"https://connect.comma.ai/?pair=tok{calls}"

    controller = PairingController(provider, clock=lambda: now[0])
    assert controller.update(is_paired=False) is True
    assert controller.state == PairingState.READY

    controller.mark_qr_error()
    assert controller.state == PairingState.ERROR
    assert controller.pairing_url is None

    now[0] += controller.error_retry_interval
    assert controller.update(is_paired=False) is True
    assert controller.state == PairingState.READY
    assert calls == 2

  def test_paired_confirmation_before_dismiss(self):
    now = [20.0]
    controller = PairingController(lambda: "https://connect.comma.ai/?pair=tok1", clock=lambda: now[0])

    assert controller.update(is_paired=False) is True
    assert controller.state == PairingState.READY

    # Transition to paired shows confirmation first, does not dismiss immediately
    assert controller.update(is_paired=True) is False
    assert controller.state == PairingState.PAIRED
    assert not controller.should_dismiss

    now[0] += controller.paired_confirm_duration - 0.1
    assert controller.update(is_paired=True) is False
    assert not controller.should_dismiss

    now[0] += 0.1
    assert controller.update(is_paired=True) is False
    assert controller.should_dismiss


class TestPairingEntryPoints(unittest.TestCase):
  def test_setup_widget_blocks_when_not_ready(self):
    fake_alert = MagicMock()
    blocked = PairingReadiness(ready=False, error=PairingReadinessError.UNREGISTERED, message="Device must be registered")
    with (
      patch("openpilot.selfdrive.ui.widgets.setup.check_pairing_readiness", return_value=blocked),
      patch("openpilot.selfdrive.ui.widgets.setup.alert_dialog", return_value=fake_alert) as mock_alert,
      patch("openpilot.selfdrive.ui.widgets.setup.gui_app.push_widget") as mock_push,
    ):
      SetupWidget._show_pairing()
    mock_alert.assert_called_once_with("Device must be registered")
    mock_push.assert_called_once_with(fake_alert)

  def test_device_layout_blocks_when_not_ready_and_opens_when_ready(self):
    layout = object.__new__(DeviceLayout)
    layout._params = _mock_params(UNREGISTERED_DONGLE_ID)
    fake_alert = MagicMock()
    fake_dialog = MagicMock(spec=PairingDialog)

    blocked = PairingReadiness(ready=False, error=PairingReadinessError.UNREGISTERED, message="Unregistered")
    with (
      patch("openpilot.selfdrive.ui.layouts.settings.device.check_pairing_readiness", return_value=blocked) as mock_check,
      patch("openpilot.selfdrive.ui.layouts.settings.device.alert_dialog", return_value=fake_alert) as mock_alert,
      patch("openpilot.selfdrive.ui.layouts.settings.device.gui_app.push_widget") as mock_push,
    ):
      layout._show_pairing()
    mock_check.assert_called_once_with(layout._params)
    mock_alert.assert_called_once_with("Unregistered")
    mock_push.assert_called_once_with(fake_alert)

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.device.check_pairing_readiness", return_value=PairingReadiness(ready=True)),
      patch("openpilot.selfdrive.ui.layouts.settings.device.PairingDialog", return_value=fake_dialog) as mock_cls,
      patch("openpilot.selfdrive.ui.layouts.settings.device.gui_app.push_widget") as mock_push,
    ):
      layout._show_pairing()
    mock_cls.assert_called_once()
    mock_push.assert_called_once_with(fake_dialog)

  def test_mici_pair_button_uses_shared_readiness_check(self):
    btn = object.__new__(PairBigButton)
    btn._click_callback = None
    btn._click_delay = None
    fake_dialog = MagicMock()
    fake_scroller = MagicMock()

    blocked = PairingReadiness(ready=False, error=PairingReadinessError.NO_SIGNING_KEY, message="No signing key")
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.check_pairing_readiness", return_value=blocked),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.BigDialog", return_value=fake_dialog) as mock_big_dialog,
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.gui_app.push_widget") as mock_push,
    ):
      btn._handle_mouse_release(MousePos(0, 0))
    mock_big_dialog.assert_called_once_with("", "No signing key")
    mock_push.assert_called_once_with(fake_dialog)

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.check_pairing_readiness", return_value=PairingReadiness(ready=True)),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.PrimeScroller", return_value=fake_scroller) as mock_scroller,
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout.gui_app.push_widget") as mock_push,
    ):
      btn._handle_mouse_release(MousePos(0, 0))
    mock_scroller.assert_called_once()
    mock_push.assert_called_once_with(fake_scroller)


class TestTiciPairingDialog(unittest.TestCase):
  def _build_dialog(self, prime_state: MagicMock) -> PairingDialog:
    mock_font = MagicMock()
    with (
      patch("openpilot.selfdrive.ui.widgets.pairing_dialog.ui_state") as mock_ui_state,
      patch("openpilot.selfdrive.ui.widgets.qr_code_dialog.gui_app.texture", return_value=MagicMock()),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(80, 40)),
      patch("openpilot.system.ui.widgets.label.wrap_text", return_value=["Retry"]),
    ):
      mock_ui_state.prime_state = prime_state
      return PairingDialog()

  def test_token_failure_skips_qr_texture_and_retry_recovers(self):
    prime_state = MagicMock()
    prime_state.is_paired.return_value = False
    prime_state.get_pairing_url.side_effect = [None, "https://connect.comma.ai/?pair=good"]
    dialog = self._build_dialog(prime_state)
    fake_texture = MagicMock()
    fake_texture.id = 7

    with (
      patch("openpilot.selfdrive.ui.widgets.pairing_dialog.ui_state") as mock_ui_state,
      patch("openpilot.selfdrive.ui.widgets.qr_code_dialog.make_texture", return_value=fake_texture) as mock_make,
    ):
      mock_ui_state.prime_state = prime_state
      dialog._update_state()
      assert dialog._controller.state == PairingState.ERROR
      assert dialog.qr_texture is None
      mock_make.assert_not_called()

      dialog._retry_qr()
      assert dialog._controller.state == PairingState.READY
      assert dialog.qr_texture is fake_texture
      mock_make.assert_called_once_with("https://connect.comma.ai/?pair=good")

    dialog.qr_texture = None

  def test_paired_transition_shows_confirmation_before_pop(self):
    now = [10.0]
    prime_state = MagicMock()
    prime_state.is_paired.return_value = False
    prime_state.get_pairing_url.return_value = "https://connect.comma.ai/?pair=good"
    dialog = self._build_dialog(prime_state)
    dialog._controller._clock = lambda: now[0]
    fake_texture = MagicMock()
    fake_texture.id = 8

    with (
      patch("openpilot.selfdrive.ui.widgets.pairing_dialog.ui_state") as mock_ui_state,
      patch("openpilot.selfdrive.ui.widgets.qr_code_dialog.make_texture", return_value=fake_texture),
      patch("openpilot.selfdrive.ui.widgets.qr_code_dialog.rl.unload_texture"),
      patch("openpilot.selfdrive.ui.widgets.pairing_dialog.gui_app.pop_widget") as mock_pop,
    ):
      mock_ui_state.prime_state = prime_state
      dialog._update_state()
      assert dialog._controller.state == PairingState.READY

      prime_state.is_paired.return_value = True
      dialog._update_state()
      assert dialog._controller.state == PairingState.PAIRED
      mock_pop.assert_not_called()

      now[0] += dialog._controller.paired_confirm_duration
      dialog._update_state()
      mock_pop.assert_called_once()

    dialog.qr_texture = None


class TestMiciQRAndPrimeScroller(unittest.TestCase):
  def test_qr_skips_make_texture_when_url_none_and_calls_retry(self):
    retried = []
    with patch("openpilot.selfdrive.ui.mici.widgets.qr.make_texture") as mock_make:
      qr = QR(None, retry_callback=lambda: retried.append(True))
    mock_make.assert_not_called()
    assert qr._texture is None

    qr._handle_mouse_release(MousePos(10, 10))
    assert retried == [True]

  def test_prime_scroller_error_retry_and_paired_confirmation(self):
    now = [100.0]
    prime_state = MagicMock()
    prime_state.is_paired.return_value = False
    prime_state.is_prime.return_value = False
    prime_state.can_claim_prime_trial.return_value = False
    prime_state.get_pairing_url.side_effect = [None, "https://connect.comma.ai/?pair=mici-ok"]

    fake_texture = MagicMock()
    fake_texture.id = 9

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state") as mock_ui_state,
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.gui_app.texture", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", return_value=MagicMock()),
      patch("openpilot.system.ui.widgets.scroller.gui_app.texture", return_value=MagicMock()),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=MagicMock()),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(50, 20)),
      patch("openpilot.system.ui.widgets.label.wrap_text", return_value=["text"]),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, _chars: (text, {})),
      patch("openpilot.selfdrive.ui.mici.widgets.qr.make_texture", return_value=fake_texture) as mock_make,
    ):
      mock_ui_state.prime_state = prime_state
      scroller = PrimeScroller()
      assert scroller._controller is not None
      assert scroller._retry_btn is not None
      scroller._controller._clock = lambda: now[0]

      assert scroller._controller.state == PairingState.ERROR
      assert scroller._retry_btn.is_visible
      mock_make.assert_not_called()

      scroller._retry_qr()
      assert scroller._controller.state == PairingState.READY
      assert not scroller._retry_btn.is_visible
      mock_make.assert_called_once_with("https://connect.comma.ai/?pair=mici-ok", inverted=True)

      # Transition to paired transitions in place to paired view instead of dismissing
      prime_state.is_paired.return_value = True
      with (
        patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.gui_app.get_active_widget", return_value=scroller),
        patch.object(scroller, "dismiss") as mock_dismiss,
      ):
        scroller._update_state()
        assert scroller._controller.state == PairingState.PAIRED
        assert scroller._is_paired
        assert all(w.is_visible for w in scroller._paired_widgets)
        assert not any(w.is_visible for w in scroller._pairing_widgets)
        assert not scroller._retry_btn.is_visible
        mock_dismiss.assert_not_called()

        now[0] += scroller._controller.paired_confirm_duration
        scroller._update_state()
        mock_dismiss.assert_not_called()

    scroller._qr._texture = None


if __name__ == "__main__":
  unittest.main()
