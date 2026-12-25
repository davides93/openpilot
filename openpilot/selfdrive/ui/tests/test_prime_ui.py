import unittest
import weakref
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.selfdrive.ui.layouts.settings.device import DeviceLayout
from openpilot.selfdrive.ui.mici.layouts.settings.device.prime import (
  PairingInfoLayout,
  PrimeManagementScroller,
  PrimeScroller,
)
from openpilot.selfdrive.ui.mici.tests.test_widget_leaks import get_child_widgets
from openpilot.selfdrive.ui.widgets.pairing_dialog import PairingDialog
from openpilot.selfdrive.ui.widgets.prime import PrimeWidget
from openpilot.selfdrive.ui.widgets.prime_dialog import PrimeDialog


def _make_prime_state(
  *,
  paired: bool = True,
  prime: bool = False,
  full_prime: bool = False,
  can_claim_trial: bool = False,
  commacare: bool = False,
  provider: str | None = "google",
  account: str = "user@example.com",
) -> MagicMock:
  state = MagicMock()
  state.is_paired.return_value = paired
  state.is_prime.return_value = prime
  state.is_full_prime.return_value = full_prime
  state.can_claim_prime_trial.return_value = can_claim_trial
  state.has_commacare.return_value = commacare
  state.get_pairing_provider.return_value = provider
  state.get_pairing_account.return_value = account
  return state


class TestPrimeDialog(unittest.TestCase):
  def _build_dialog(self, dongle_id: str | None = "abc123def456") -> PrimeDialog:
    params = MagicMock()
    params.get.side_effect = lambda key: dongle_id if key == "DongleId" else None
    with (
      patch("openpilot.selfdrive.ui.widgets.prime_dialog.Params", return_value=params),
      patch("openpilot.selfdrive.ui.widgets.qr_code_dialog.gui_app.texture", return_value=MagicMock()),
    ):
      return PrimeDialog()

  def test_prime_url_with_dongle_id(self):
    dialog = self._build_dialog("1234567890abcdef")
    url = dialog._get_prime_url()
    assert url == "https://connect.comma.ai/1234567890abcdef/prime"
    assert "pair=" not in url

  def test_prime_url_fallback_when_dongle_id_missing(self):
    dialog = self._build_dialog(None)
    assert dialog._get_prime_url() == "https://connect.comma.ai"

    dialog_empty = self._build_dialog("")
    assert dialog_empty._get_prime_url() == "https://connect.comma.ai"

  def test_dialog_copy_states(self):
    dialog = self._build_dialog()

    with patch("openpilot.selfdrive.ui.widgets.prime_dialog.ui_state") as mock_ui_state:
      mock_ui_state.prime_state = _make_prime_state(prime=True, full_prime=True)
      title, instructions = dialog._get_dialog_copy()
      assert "Manage" in title
      assert len(instructions) == 3

      mock_ui_state.prime_state = _make_prime_state(prime=False, can_claim_trial=True)
      title, instructions = dialog._get_dialog_copy()
      assert "30 days" in title
      assert any("30-day" in line for line in instructions)

      mock_ui_state.prime_state = _make_prime_state(prime=False, can_claim_trial=False)
      title, instructions = dialog._get_dialog_copy()
      assert "Upgrade" in title
      assert not any("30-day" in line for line in instructions)

  def test_auto_dismiss_when_unpaired(self):
    dialog = self._build_dialog()
    with (
      patch("openpilot.selfdrive.ui.widgets.prime_dialog.ui_state") as mock_ui_state,
      patch("openpilot.selfdrive.ui.widgets.prime_dialog.gui_app.pop_widget") as mock_pop,
    ):
      mock_ui_state.prime_state = _make_prime_state(paired=True)
      dialog._update_state()
      mock_pop.assert_not_called()

      mock_ui_state.prime_state = _make_prime_state(paired=False)
      dialog._update_state()
      mock_pop.assert_called_once()

  def test_qr_generation_error_falls_back_gracefully(self):
    dialog = self._build_dialog("1234567890abcdef")
    with patch("openpilot.selfdrive.ui.widgets.qr_code_dialog.make_texture", side_effect=RuntimeError("boom")):
      dialog._generate_qr_code()
    assert dialog.qr_texture is None

  def test_texture_unloaded_on_teardown(self):
    dialog = self._build_dialog()
    fake_texture = MagicMock()
    fake_texture.id = 42
    dialog.qr_texture = fake_texture
    with patch("openpilot.selfdrive.ui.widgets.qr_code_dialog.rl.unload_texture") as mock_unload:
      dialog.__del__()
      mock_unload.assert_called_once_with(fake_texture)
    dialog.qr_texture = None

  def test_no_child_widget_reference_leaks(self):
    dialog = self._build_dialog()
    refs = [weakref.ref(w) for w in get_child_widgets(dialog) + [dialog]]
    del dialog
    assert all(ref() is None for ref in refs)


class TestPairingDialog(unittest.TestCase):
  def _build_dialog(self, prime_state: MagicMock | None = None) -> PairingDialog:
    mock_font = MagicMock()
    with (
      patch("openpilot.selfdrive.ui.widgets.pairing_dialog.ui_state") as mock_ui_state,
      patch("openpilot.selfdrive.ui.widgets.qr_code_dialog.gui_app.texture", return_value=MagicMock()),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(80, 40)),
      patch("openpilot.system.ui.widgets.label.wrap_text", return_value=["Retry"]),
    ):
      if prime_state is not None:
        mock_ui_state.prime_state = prime_state
      return PairingDialog()

  def test_dialog_copy(self):
    dialog = self._build_dialog()
    title, instructions = dialog._get_dialog_copy()
    assert "Pair your device" in title
    assert len(instructions) == 3

  def test_qr_refresh_interval(self):
    now = [100.0]
    prime_state = _make_prime_state(paired=False)
    prime_state.get_pairing_url.return_value = "https://connect.comma.ai/?pair=token"
    dialog = self._build_dialog(prime_state)
    dialog._controller._clock = lambda: now[0]
    tex1 = MagicMock(id=11)
    tex2 = MagicMock(id=22)

    with (
      patch("openpilot.selfdrive.ui.widgets.pairing_dialog.ui_state") as mock_ui_state,
      patch("openpilot.selfdrive.ui.widgets.qr_code_dialog.make_texture", side_effect=[tex1, tex2]) as mock_make,
      patch("openpilot.selfdrive.ui.widgets.qr_code_dialog.rl.unload_texture") as mock_unload,
    ):
      mock_ui_state.prime_state = prime_state

      # First update generates QR code
      dialog._update_state()
      assert dialog.qr_texture is tex1
      assert mock_make.call_count == 1
      mock_make.assert_called_with("https://connect.comma.ai/?pair=token")
      mock_unload.assert_not_called()

      # Within 300s interval, does not regenerate
      now[0] = 250.0
      dialog._update_state()
      assert dialog.qr_texture is tex1
      assert mock_make.call_count == 1

      # At 300s elapsed, unloads previous texture and regenerates
      now[0] = 400.0
      dialog._update_state()
      assert dialog.qr_texture is tex2
      assert mock_make.call_count == 2
      mock_unload.assert_called_once_with(tex1)

    dialog.qr_texture = None

  def test_auto_dismiss_when_paired(self):
    now = [10.0]
    prime_state = _make_prime_state(paired=False)
    prime_state.get_pairing_url.return_value = "https://connect.comma.ai/?pair=token"
    dialog = self._build_dialog(prime_state)
    dialog._controller._clock = lambda: now[0]
    with (
      patch("openpilot.selfdrive.ui.widgets.pairing_dialog.ui_state") as mock_ui_state,
      patch("openpilot.selfdrive.ui.widgets.qr_code_dialog.make_texture", return_value=MagicMock(id=1)),
      patch("openpilot.selfdrive.ui.widgets.qr_code_dialog.rl.unload_texture"),
      patch("openpilot.selfdrive.ui.widgets.pairing_dialog.gui_app.pop_widget") as mock_pop,
    ):
      mock_ui_state.prime_state = prime_state
      dialog._update_state()
      mock_pop.assert_not_called()

      prime_state.is_paired.return_value = True
      dialog._update_state()
      mock_pop.assert_not_called()

      now[0] += dialog._controller.paired_confirm_duration
      dialog._update_state()
      mock_pop.assert_called_once()
    dialog.qr_texture = None

  def test_qr_generation_error_falls_back_gracefully(self):
    prime_state = _make_prime_state(paired=False)
    prime_state.get_pairing_url.return_value = "https://connect.comma.ai/?pair=token"
    dialog = self._build_dialog(prime_state)
    with (
      patch("openpilot.selfdrive.ui.widgets.pairing_dialog.ui_state") as mock_ui_state,
      patch("openpilot.selfdrive.ui.widgets.qr_code_dialog.make_texture", side_effect=RuntimeError("boom")),
    ):
      mock_ui_state.prime_state = prime_state
      dialog._update_state()
    assert dialog.qr_texture is None

  def test_texture_unloaded_on_teardown(self):
    dialog = self._build_dialog()
    fake_texture = MagicMock()
    fake_texture.id = 99
    dialog.qr_texture = fake_texture
    with patch("openpilot.selfdrive.ui.widgets.qr_code_dialog.rl.unload_texture") as mock_unload:
      dialog.__del__()
      mock_unload.assert_called_once_with(fake_texture)
    dialog.qr_texture = None

  def test_no_child_widget_reference_leaks(self):
    dialog = self._build_dialog()
    refs = [weakref.ref(w) for w in get_child_widgets(dialog) + [dialog]]
    del dialog
    assert all(ref() is None for ref in refs)


class TestPrimeWidget(unittest.TestCase):
  def test_tap_unpaired_ready_opens_pairing_dialog(self):
    widget = PrimeWidget()
    fake_pairing = MagicMock(spec=PairingDialog)
    from openpilot.selfdrive.ui.lib.pairing import PairingReadiness
    with (
      patch("openpilot.selfdrive.ui.widgets.prime.ui_state") as mock_ui_state,
      patch("openpilot.selfdrive.ui.widgets.prime.check_pairing_readiness", return_value=PairingReadiness(ready=True)) as mock_readiness,
      patch("openpilot.selfdrive.ui.widgets.prime.PairingDialog", return_value=fake_pairing) as mock_cls,
      patch("openpilot.selfdrive.ui.widgets.prime.gui_app.push_widget") as mock_push,
    ):
      mock_ui_state.prime_state = _make_prime_state(paired=False)
      widget._on_click()
      mock_readiness.assert_called_once_with(mock_ui_state.params)
      mock_cls.assert_called_once()
      mock_push.assert_called_once_with(fake_pairing)

  def test_tap_unpaired_not_ready_shows_readiness_alert(self):
    from openpilot.selfdrive.ui.lib.pairing import PairingReadiness, PairingReadinessError
    cases = [
      PairingReadiness(
        ready=False,
        error=PairingReadinessError.TIME_INVALID,
        message="Please connect to Wi-Fi to complete initial pairing",
      ),
      PairingReadiness(
        ready=False,
        error=PairingReadinessError.UNREGISTERED,
        message="Device must be registered with the comma.ai backend to pair.",
      ),
      PairingReadiness(
        ready=False,
        error=PairingReadinessError.NO_SIGNING_KEY,
        message="Device signing key is unavailable. Please reboot or complete setup to pair.",
      ),
    ]
    for readiness in cases:
      widget = PrimeWidget()
      fake_alert = MagicMock()
      with (
        patch("openpilot.selfdrive.ui.widgets.prime.ui_state") as mock_ui_state,
        patch("openpilot.selfdrive.ui.widgets.prime.check_pairing_readiness", return_value=readiness),
        patch("openpilot.selfdrive.ui.widgets.prime.alert_dialog", return_value=fake_alert) as mock_alert,
        patch("openpilot.selfdrive.ui.widgets.prime.gui_app.push_widget") as mock_push,
      ):
        mock_ui_state.prime_state = _make_prime_state(paired=False)
        widget._on_click()
        mock_alert.assert_called_once_with(readiness.message)
        mock_push.assert_called_once_with(fake_alert)

  def test_tap_paired_opens_prime_dialog(self):
    widget = PrimeWidget()
    fake_prime_dialog = MagicMock(spec=PrimeDialog)
    with (
      patch("openpilot.selfdrive.ui.widgets.prime.ui_state") as mock_ui_state,
      patch("openpilot.selfdrive.ui.widgets.prime.PrimeDialog", return_value=fake_prime_dialog) as mock_cls,
      patch("openpilot.selfdrive.ui.widgets.prime.gui_app.push_widget") as mock_push,
    ):
      mock_ui_state.prime_state = _make_prime_state(paired=True, prime=False)
      widget._on_click()
      mock_cls.assert_called_once()
      mock_push.assert_called_once_with(fake_prime_dialog)

  def test_copy_for_trial_and_prime_tiers(self):
    widget = PrimeWidget()
    with patch("openpilot.selfdrive.ui.widgets.prime.ui_state") as mock_ui_state:
      mock_ui_state.prime_state = _make_prime_state(paired=True, prime=False, can_claim_trial=True)
      title, desc, cta = widget._get_non_prime_copy()
      assert "Try comma prime" in title
      assert "30-day" in desc
      assert "30-day" in cta

      mock_ui_state.prime_state = _make_prime_state(paired=True, prime=False, can_claim_trial=False)
      title, _, cta = widget._get_non_prime_copy()
      assert title == "Upgrade Now"
      assert "30-day" not in cta

      mock_ui_state.prime_state = _make_prime_state(paired=True, prime=True, full_prime=True)
      assert widget._get_prime_plan_title() == "comma prime"

      mock_ui_state.prime_state = _make_prime_state(paired=True, prime=True, full_prime=False)
      assert widget._get_prime_plan_title() == "comma prime lite"

  def test_hit_rect_tracks_card_rect(self):
    widget = PrimeWidget()
    widget.set_rect(rl.Rectangle(0, 0, 1000, 900))
    widget._card_rect = rl.Rectangle(0, 0, 1000, 275)
    assert widget._hit_rect.height == 275


class TestDeviceLayoutPrimeRow(unittest.TestCase):
  def _build_layout(self, prime_state: MagicMock):
    params = MagicMock()
    params.get.return_value = "test-id"
    mock_ui_state = MagicMock()
    mock_ui_state.prime_state = prime_state
    mock_ui_state.is_offroad.return_value = True
    mock_font = MagicMock()

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.device.Params", return_value=params),
      patch("openpilot.selfdrive.ui.layouts.settings.device.ui_state", mock_ui_state),
      patch("openpilot.system.ui.widgets.list_view.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.list_view.measure_text_cached", return_value=rl.Vector2(100, 50)),
      patch("openpilot.system.ui.widgets.button.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.html_render.gui_app.font", return_value=mock_font),
    ):
      layout = DeviceLayout()
    return layout, mock_ui_state

  def test_visibility_swaps_with_pair_button(self):
    prime_state = _make_prime_state(paired=True, prime=True, full_prime=True, commacare=True)
    layout, mock_ui_state = self._build_layout(prime_state)

    with patch("openpilot.selfdrive.ui.layouts.settings.device.ui_state", mock_ui_state):
      assert not layout._pair_device_btn.is_visible
      assert layout._prime_account_btn.is_visible

      prime_state.is_paired.return_value = False
      assert layout._pair_device_btn.is_visible
      assert not layout._prime_account_btn.is_visible

  def test_account_summary_and_description(self):
    prime_state = _make_prime_state(
      paired=True,
      prime=True,
      full_prime=False,
      commacare=True,
      provider="google",
      account="driver@example.com",
    )
    layout, mock_ui_state = self._build_layout(prime_state)

    with patch("openpilot.selfdrive.ui.layouts.settings.device.ui_state", mock_ui_state):
      assert layout._prime_account_btn.action_item.value == "driver@example.com • prime lite"
      assert layout._prime_account_btn.action_item.text == "MANAGE"
      desc = layout._prime_account_btn.description
      assert "driver@example.com" in desc
      assert "Google" in desc
      assert "prime lite" in desc
      assert "Active" in desc

      prime_state.is_prime.return_value = False
      prime_state.can_claim_prime_trial.return_value = True
      prime_state.has_commacare.return_value = False
      prime_state.get_pairing_provider.return_value = "github"
      prime_state.get_pairing_account.return_value = "github account"
      assert layout._prime_account_btn.action_item.value == "github account • not subscribed"
      assert layout._prime_account_btn.action_item.text == "TRIAL"
      desc = layout._prime_account_btn.description
      assert "github account" in desc
      assert "GitHub" in desc
      assert "not subscribed" in desc
      assert "Not active" in desc

  def test_prime_row_callback_opens_prime_dialog(self):
    prime_state = _make_prime_state(paired=True)
    layout, mock_ui_state = self._build_layout(prime_state)
    fake_dialog = MagicMock(spec=PrimeDialog)

    with (
      patch("openpilot.selfdrive.ui.layouts.settings.device.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.layouts.settings.device.PrimeDialog", return_value=fake_dialog) as mock_cls,
      patch("openpilot.selfdrive.ui.layouts.settings.device.gui_app.push_widget") as mock_push,
    ):
      assert layout._prime_account_btn.callback is not None
      layout._prime_account_btn.callback()
      mock_cls.assert_called_once()
      mock_push.assert_called_once_with(fake_dialog)

  def test_show_event_starts_onroad_fetch_window(self):
    prime_state = _make_prime_state(paired=True)
    layout, mock_ui_state = self._build_layout(prime_state)

    with patch("openpilot.selfdrive.ui.layouts.settings.device.ui_state", mock_ui_state):
      layout.show_event()
      prime_state.start_onroad_fetch_window.assert_called_once()


class TestMiciPrimeManagementScroller(unittest.TestCase):
  def _build_scroller(self, prime_state: MagicMock, dongle_id: str | None = "abc123def456"):
    params = MagicMock()
    params.get.side_effect = lambda key: dongle_id if key == "DongleId" else None
    mock_ui_state = MagicMock()
    mock_ui_state.prime_state = prime_state
    fake_texture = MagicMock()
    fake_texture.id = 0
    fake_texture.width = 64
    fake_texture.height = 64
    mock_font = MagicMock()

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.Params", return_value=params),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.gui_app.texture", return_value=fake_texture),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", return_value=fake_texture),
      patch("openpilot.system.ui.widgets.scroller.gui_app.texture", return_value=fake_texture),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(100, 36)),
      patch("openpilot.selfdrive.ui.mici.widgets.qr.make_texture", return_value=fake_texture),
    ):
      scroller = PrimeManagementScroller()
    return scroller, mock_ui_state

  def test_switches_between_upgrade_and_management_and_resets_scroll(self):
    prime_state = _make_prime_state(paired=True, prime=False, can_claim_trial=True)
    scroller, mock_ui_state = self._build_scroller(prime_state)

    assert not any(w.is_visible for w in scroller._prime_management)
    assert all(w.is_visible for w in scroller._prime_adverts)
    assert scroller._prime_qr.is_visible

    scroller._scroller.scroll_panel.set_offset(-250.0)
    assert scroller._scroller.scroll_panel.get_offset() == -250.0

    # User subscribes on phone -> switches to management view and resets scroll offset
    prime_state.is_prime.return_value = True
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state):
      scroller._update_state()

    assert all(w.is_visible for w in scroller._prime_management)
    assert not any(w.is_visible for w in scroller._prime_adverts)
    assert scroller._prime_qr.is_visible
    assert scroller._scroller.scroll_panel.get_offset() == 0.0

    # Subscription lapses -> switches back to upgrade view and resets scroll offset
    scroller._scroller.scroll_panel.set_offset(-120.0)
    prime_state.is_prime.return_value = False
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state):
      scroller._update_state()

    assert not any(w.is_visible for w in scroller._prime_management)
    assert all(w.is_visible for w in scroller._prime_adverts)
    assert scroller._scroller.scroll_panel.get_offset() == 0.0

  def test_updates_upgrade_card_copy_when_trial_eligibility_changes(self):
    prime_state = _make_prime_state(paired=True, prime=False, can_claim_trial=False)
    scroller, mock_ui_state = self._build_scroller(prime_state)

    assert scroller._upgrade_card.text == "upgrade to prime"
    assert scroller._upgrade_card.value == "scan to manage\nprime status"

    prime_state.can_claim_prime_trial.return_value = True
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state):
      scroller._update_state()

    assert scroller._upgrade_card.text == "try prime for\n30 days"
    assert scroller._upgrade_card.value == "scan to claim trial"

    prime_state.can_claim_prime_trial.return_value = False
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state):
      scroller._update_state()

    assert scroller._upgrade_card.text == "upgrade to prime"
    assert scroller._upgrade_card.value == "scan to manage\nprime status"

  def test_dismisses_when_unpaired(self):
    prime_state = _make_prime_state(paired=True, prime=False)
    scroller, mock_ui_state = self._build_scroller(prime_state)

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state),
      patch.object(scroller, "dismiss") as mock_dismiss,
    ):
      scroller._update_state()
      mock_dismiss.assert_not_called()

      prime_state.is_paired.return_value = False
      scroller._update_state()
      mock_dismiss.assert_called_once()


class TestMiciPrimeScroller(unittest.TestCase):
  def _build_scroller(self, prime_state: MagicMock):
    mock_ui_state = MagicMock()
    mock_ui_state.prime_state = prime_state
    prime_state.get_pairing_url.return_value = "https://connect.comma.ai/?pair=token1"
    fake_texture = MagicMock()
    fake_texture.id = 0
    fake_texture.width = 64
    fake_texture.height = 64
    mock_font = MagicMock()

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.gui_app.texture", return_value=fake_texture),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", return_value=fake_texture),
      patch("openpilot.system.ui.widgets.scroller.gui_app.texture", return_value=fake_texture),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=mock_font),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(100, 36)),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, _chars: (text, {})),
      patch("openpilot.selfdrive.ui.mici.widgets.qr.make_texture", return_value=fake_texture),
    ):
      scroller = PrimeScroller()
    return scroller, mock_ui_state

  def test_manage_prime_button_title_updates_dynamically(self):
    prime_state = _make_prime_state(paired=True, prime=False, can_claim_trial=False)
    scroller, mock_ui_state = self._build_scroller(prime_state)
    assert scroller._manage_prime.text == "upgrade\nto prime"

    with patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state):
      prime_state.can_claim_prime_trial.return_value = True
      scroller._update_state()
      assert scroller._manage_prime.text == "claim\nprime trial"

      prime_state.is_prime.return_value = True
      scroller._update_state()
      assert scroller._manage_prime.text == "manage prime"

      prime_state.is_prime.return_value = False
      prime_state.can_claim_prime_trial.return_value = False
      scroller._update_state()
      assert scroller._manage_prime.text == "upgrade\nto prime"

  def test_transitions_in_place_on_pairing_with_trial_handoff(self):
    prime_state = _make_prime_state(paired=False, prime=False, can_claim_trial=False, provider=None, account="unknown")
    scroller, mock_ui_state = self._build_scroller(prime_state)

    assert not scroller._is_paired
    assert not any(w.is_visible for w in scroller._paired_widgets)
    assert all(w.is_visible for w in scroller._pairing_widgets)
    assert scroller._scroller.scroll_indicator_start_after is scroller._qr

    scroller._scroller.scroll_panel.set_offset(-180.0)

    # Pairing completes before provider fetch finishes, with trial eligibility enabled
    prime_state.is_paired.return_value = True
    prime_state.can_claim_prime_trial.return_value = True
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.gui_app.get_active_widget", return_value=scroller),
      patch.object(scroller, "dismiss") as mock_dismiss,
    ):
      scroller._update_state()
      mock_dismiss.assert_not_called()

    assert scroller._is_paired
    assert all(w.is_visible for w in scroller._paired_widgets)
    assert not any(w.is_visible for w in scroller._pairing_widgets)
    assert scroller._scroller.scroll_indicator_start_after is None
    assert scroller._scroller.scroll_panel.get_offset() == 0.0
    assert scroller._manage_prime.text == "claim\nprime trial"

    # PairingInfoLayout handles transient state (provider=None) cleanly, then updates when provider arrives
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(100, 36)),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, _chars: (text, {})),
    ):
      scroller._pairing_info._update_state()
      scroller._pairing_info._layout()
      assert scroller._pairing_info.subtext1.text == "unknown"
      assert scroller._pairing_info.subtext2.text == "not subscribed"
      assert scroller._pairing_info._provider_icon is None

      prime_state.get_pairing_provider.return_value = "google"
      prime_state.get_pairing_account.return_value = "driver@example.com"
      scroller._pairing_info._update_state()
      scroller._pairing_info._layout()
      assert scroller._pairing_info.subtext1.text == "driver@example.com"
      assert scroller._pairing_info._provider_icon is not None

    # Tapping _manage_prime from post-pairing view opens PrimeManagementScroller
    fake_mgmt = MagicMock(spec=PrimeManagementScroller)
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.PrimeManagementScroller", return_value=fake_mgmt) as mock_mgmt_cls,
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.gui_app.push_widget") as mock_push,
    ):
      assert scroller._manage_prime._click_callback is not None
      scroller._manage_prime._click_callback()
      mock_mgmt_cls.assert_called_once()
      mock_push.assert_called_once_with(fake_mgmt)

  def test_qr_regeneration_stops_after_pairing(self):
    now = [0.0]
    prime_state = _make_prime_state(paired=False)
    scroller, mock_ui_state = self._build_scroller(prime_state)
    assert scroller._qr is not None
    assert scroller._controller is not None
    scroller._controller._clock = lambda: now[0]
    scroller._controller._last_attempt = 0.0

    # While unpaired, elapsed QR_REFRESH_INTERVAL regenerates QR
    now[0] = PrimeScroller.QR_REFRESH_INTERVAL + 1.0
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state),
      patch.object(scroller._qr, "_generate_qr_code", return_value=MagicMock(id=0)) as mock_gen,
    ):
      scroller._update_state()
      mock_gen.assert_called_once()

    # Transition to paired
    prime_state.is_paired.return_value = True
    with patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state):
      scroller._update_state()

    # After pairing, QR regeneration must not run even after another QR_REFRESH_INTERVAL
    now[0] = PrimeScroller.QR_REFRESH_INTERVAL * 3.0
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state),
      patch.object(scroller._qr, "_generate_qr_code") as mock_gen,
    ):
      scroller._update_state()
      mock_gen.assert_not_called()

  def test_dismisses_when_unpaired_from_paired_state(self):
    prime_state = _make_prime_state(paired=False)
    scroller, mock_ui_state = self._build_scroller(prime_state)

    # Pair in place first
    prime_state.is_paired.return_value = True
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.gui_app.get_active_widget", return_value=scroller),
    ):
      scroller._update_state()
    assert scroller._is_paired

    # Unpair while another widget is active -> does not dismiss yet
    prime_state.is_paired.return_value = False
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.gui_app.get_active_widget", return_value=MagicMock()),
      patch.object(scroller, "dismiss") as mock_dismiss,
    ):
      scroller._update_state()
      mock_dismiss.assert_not_called()

    # Once PrimeScroller is active again -> dismisses cleanly
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.gui_app.get_active_widget", return_value=scroller),
      patch.object(scroller, "dismiss") as mock_dismiss,
    ):
      scroller._update_state()
      mock_dismiss.assert_called_once()

  def test_pairing_info_layout_safe_before_first_update_state(self):
    fake_texture = MagicMock()
    fake_texture.width = 32
    fake_texture.height = 32
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.settings.device.prime.gui_app.texture", return_value=fake_texture),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=MagicMock()),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(100, 36)),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, _chars: (text, {})),
    ):
      info = PairingInfoLayout()
    info._layout()
    assert info._provider_icon is None
    assert info._show_commacare is False


if __name__ == "__main__":
  unittest.main()
