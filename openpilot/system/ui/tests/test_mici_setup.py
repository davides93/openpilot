import unittest
from unittest.mock import MagicMock, patch

from openpilot.system.ui.lib.wifi_manager import ConnectStatus, WifiState
from openpilot.system.ui.mici_setup import NetworkConnectivityMonitor, NetworkSetupPageBase


def _make_page():
  page = NetworkSetupPageBase.__new__(NetworkSetupPageBase)
  wifi_manager = MagicMock()
  wifi_manager.wifi_state = WifiState(status=ConnectStatus.DISCONNECTED)
  continue_button = MagicMock()
  waiting_button = MagicMock()
  page._wifi_manager = wifi_manager
  page._network_monitor = NetworkConnectivityMonitor()
  page._wifi_ui = MagicMock()
  page._wifi_ui.any_network_forgetting = False
  page._continue_button = continue_button
  page._waiting_button = waiting_button
  page._prev_has_internet = False
  page._prev_wifi_connected = False
  page._pending_has_internet_scroll = None
  page._pending_continue_grow_animation = False
  return page, wifi_manager, continue_button, waiting_button


class TestNetworkSetupPageNavStackTick(unittest.TestCase):
  def _setup_nav_stack(self, stack: list):
    patcher = patch("openpilot.system.ui.mici_setup.gui_app")
    gui_app = patcher.start()
    self.addCleanup(patcher.stop)
    gui_app.get_active_widget.side_effect = lambda: stack[-1] if stack else None
    gui_app.widget_in_stack.side_effect = lambda w: w in stack
    return gui_app

  def _patch_get_time(self, value: float):
    patcher = patch("openpilot.system.ui.mici_setup.rl.get_time", return_value=value)
    get_time = patcher.start()
    self.addCleanup(patcher.stop)
    return get_time

  def test_cellular_connect_on_setup_page_scrolls_immediately(self):
    page, _, continue_button, waiting_button = _make_page()
    gui_app = self._setup_nav_stack([page])
    get_time = self._patch_get_time(1.0)

    page._network_monitor.network_connected.set()
    page._nav_stack_tick()

    get_time.assert_called()
    continue_button.set_visible.assert_called_with(True)
    waiting_button.set_visible.assert_called_with(False)
    assert page._pending_has_internet_scroll is None
    gui_app.pop_widgets_to.assert_called_once_with(page, page._scroll_to_end_and_grow)

  def test_cellular_connect_on_wifi_ui_does_not_pop(self):
    page, _, continue_button, waiting_button = _make_page()
    gui_app = self._setup_nav_stack([page, page._wifi_ui])
    get_time = self._patch_get_time(1.0)

    page._network_monitor.network_connected.set()
    page._nav_stack_tick()

    get_time.return_value = 2.0
    page._nav_stack_tick()

    continue_button.set_visible.assert_called_with(True)
    waiting_button.set_visible.assert_called_with(False)
    assert page._pending_has_internet_scroll is None
    gui_app.pop_widgets_to.assert_not_called()

  def test_cellular_connect_during_password_dialog_does_not_pop(self):
    page, _, continue_button, waiting_button = _make_page()
    password_dialog = MagicMock()
    gui_app = self._setup_nav_stack([page, page._wifi_ui, password_dialog])
    get_time = self._patch_get_time(1.0)

    page._network_monitor.network_connected.set()
    page._nav_stack_tick()

    get_time.return_value = 2.0
    page._nav_stack_tick()

    continue_button.set_visible.assert_called_with(True)
    waiting_button.set_visible.assert_called_with(False)
    assert page._pending_has_internet_scroll is None
    gui_app.pop_widgets_to.assert_not_called()

  def test_background_wifi_connect_during_password_dialog_does_not_pop(self):
    page, wifi_manager, _, _ = _make_page()
    password_dialog = MagicMock()
    gui_app = self._setup_nav_stack([page, page._wifi_ui, password_dialog])
    get_time = self._patch_get_time(1.0)

    wifi_manager.wifi_state = WifiState(ssid="SavedNet", status=ConnectStatus.CONNECTED)
    page._network_monitor.network_connected.set()
    page._nav_stack_tick()

    get_time.return_value = 2.0
    page._nav_stack_tick()

    assert page._pending_has_internet_scroll is None
    gui_app.pop_widgets_to.assert_not_called()

  def test_wifi_connect_on_wifi_ui_pops_after_delay(self):
    page, wifi_manager, _, _ = _make_page()
    gui_app = self._setup_nav_stack([page, page._wifi_ui])
    get_time = self._patch_get_time(1.0)

    wifi_manager.wifi_state = WifiState(ssid="HomeWifi", status=ConnectStatus.CONNECTED)
    page._nav_stack_tick()
    assert page._pending_has_internet_scroll == 1.0
    gui_app.pop_widgets_to.assert_not_called()

    get_time.return_value = 1.5
    page._nav_stack_tick()
    gui_app.pop_widgets_to.assert_not_called()

    get_time.return_value = 1.8
    page._nav_stack_tick()
    assert page._pending_has_internet_scroll is None
    gui_app.pop_widgets_to.assert_called_once_with(page, page._scroll_to_end_and_grow)

  def test_password_dialog_pushed_during_pending_pop_cancels_pop(self):
    page, wifi_manager, _, _ = _make_page()
    password_dialog = MagicMock()
    stack = [page, page._wifi_ui]
    gui_app = self._setup_nav_stack(stack)
    get_time = self._patch_get_time(1.0)

    wifi_manager.wifi_state = WifiState(ssid="HomeWifi", status=ConnectStatus.CONNECTED)
    page._nav_stack_tick()
    assert page._pending_has_internet_scroll == 1.0

    # User opens password dialog for another network during the 0.7s window
    stack.append(password_dialog)
    get_time.return_value = 1.3
    page._nav_stack_tick()
    assert page._pending_has_internet_scroll is None
    gui_app.pop_widgets_to.assert_not_called()

    # Even after the delay passes and dialog closes, the canceled pop does not fire
    get_time.return_value = 2.0
    page._nav_stack_tick()
    stack.pop()
    page._nav_stack_tick()
    gui_app.pop_widgets_to.assert_not_called()

  def test_wifi_connect_after_cellular_on_wifi_ui_still_pops(self):
    page, wifi_manager, _, _ = _make_page()
    gui_app = self._setup_nav_stack([page, page._wifi_ui])
    get_time = self._patch_get_time(1.0)

    # Cellular connects first while user is in Wi-Fi UI
    page._network_monitor.network_connected.set()
    page._nav_stack_tick()
    assert page._pending_has_internet_scroll is None
    gui_app.pop_widgets_to.assert_not_called()

    # User then connects to Wi-Fi
    get_time.return_value = 2.0
    wifi_manager.wifi_state = WifiState(ssid="HomeWifi", status=ConnectStatus.CONNECTED)
    page._nav_stack_tick()
    assert page._pending_has_internet_scroll == 2.0

    get_time.return_value = 2.8
    page._nav_stack_tick()
    gui_app.pop_widgets_to.assert_called_once_with(page, page._scroll_to_end_and_grow)
