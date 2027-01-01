import time

from openpilot.selfdrive.ui.mici.layouts.settings.network import EsimNetworkButton, WifiNetworkButton
from openpilot.selfdrive.ui.mici.layouts.settings.network.esim_ui import EsimUI
from openpilot.selfdrive.ui.mici.layouts.settings.network.wifi_ui import WifiUIMici
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigMultiToggle, BigParamControl, BigToggle
from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialog, BigInputDialog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.lib.cellular_manager import CellularManager
from openpilot.system.ui.lib.wifi_manager import WifiManager, Network, MeteredType
from openpilot.system.ui.widgets.scroller import NavScroller

SETTINGS_TIMEOUT = 20.0  # seconds. WifiManager reports that networkd is gone or stuck before this

SETTINGS_ERROR_MESSAGES = {
  "tethering_active": tr_noop("Failed to update tethering."),
  "tethering_password": tr_noop("Failed to update tethering password."),
  "network_metered": tr_noop("Failed to update network usage."),
}


class NetworkLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()

    self._wifi_manager = WifiManager()
    self._wifi_manager.set_active(False)
    self._wifi_ui = WifiUIMici(self._wifi_manager)

    self._pending_since: float | None = None
    self._pending_action: str | None = None

    self._wifi_manager.add_callbacks(
      networks_updated=self._on_network_updated,
      activated=self._on_connection_changed,
      disconnected=self._on_connection_changed,
      settings_updated=self._on_settings_updated,
      settings_error=self._on_settings_error,
    )

    # ******** Tethering ********
    def tethering_toggle_callback(checked: bool):
      self._tethering_toggle_btn.set_enabled(False)
      self._tethering_password_btn.set_enabled(False)
      self._network_metered_btn.set_enabled(False)
      self._tethering_toggle_btn.set_value(tr("loading..."))
      self._pending_since = time.monotonic()
      self._pending_action = "tethering_active"
      self._wifi_manager.set_tethering_active(checked)

    self._tethering_toggle_btn = BigToggle(tr("enable tethering"), "", toggle_callback=tethering_toggle_callback,
                                           description=tr("Share the device's internet connection through a Wi-Fi hotspot."))

    def tethering_password_callback(password: str):
      if password:
        self._tethering_toggle_btn.set_enabled(False)
        self._tethering_password_btn.set_enabled(False)
        self._tethering_password_btn.set_value(tr("loading..."))
        self._pending_since = time.monotonic()
        self._pending_action = "tethering_password"
        self._wifi_manager.set_tethering_password(password)

    def tethering_password_clicked():
      tethering_password = self._wifi_manager.tethering_password
      # WPA2 passphrases are 8 to 63 bytes, networkd rejects anything else
      dlg = BigInputDialog(tr("enter password..."), tethering_password, minimum_length=8, max_length=63,
                           confirm_callback=tethering_password_callback, text_validator=lambda text: len(text.encode()) <= 63)
      gui_app.push_widget(dlg)

    txt_tethering = gui_app.texture("icons_mici/settings/network/tethering.png", 64, 54)
    self._tethering_password_btn = BigButton(tr("tethering password"), "", txt_tethering)
    self._tethering_password_btn.set_click_callback(tethering_password_clicked)

    # ******** Network Metered ********
    def network_metered_callback(value: str):
      self._network_metered_btn.set_enabled(False)
      metered = {
        tr("default"): MeteredType.UNKNOWN,
        tr("metered"): MeteredType.YES,
        tr("unmetered"): MeteredType.NO,
      }.get(value, MeteredType.UNKNOWN)
      self._network_metered_btn.set_value(tr("loading..."))
      self._pending_since = time.monotonic()
      self._pending_action = "network_metered"
      self._wifi_manager.set_current_network_metered(metered)

    self._network_metered_btn = BigMultiToggle(tr("network usage"), [tr("default"), tr("metered"), tr("unmetered")],
                                               select_callback=network_metered_callback,
                                               description=tr("Metered prevents large uploads on this Wi-Fi connection. Default uses the network's detected setting."))  # noqa: E501
    self._network_metered_btn.set_enabled(False)

    self._wifi_button = WifiNetworkButton(self._wifi_manager)
    self._wifi_button.set_click_callback(lambda: gui_app.push_widget(self._wifi_ui))

    self._hidden_network_btn = BigButton("hidden network", "connect",
                                         description="Connect to a Wi-Fi network that does not broadcast its name.")
    self._hidden_network_btn.set_click_callback(self._connect_to_hidden_network)

    # ******** eSIM ********
    self._cellular_manager = CellularManager()
    self._esim_ui = EsimUI(
      self._cellular_manager,
      lambda: not ui_state.prime_state.is_full_prime(),
      lock_reason=lambda: (
        "Full comma prime manages your cellular connection. "
        + "Switch to comma prime lite or cancel prime at connect.comma.ai to use third-party eSIM profiles."
      ) if ui_state.prime_state.is_full_prime() else None,
    )
    self._esim_button = EsimNetworkButton(self._cellular_manager)
    self._esim_button.set_click_callback(lambda: gui_app.push_widget(self._esim_ui))

    # ******** Advanced settings ********
    # ******** Roaming toggle ********
    self._roaming_btn = BigParamControl(tr("enable roaming"), "GsmRoaming", description=tr("Allow cellular data roaming."))

    # ******** APN settings ********
    self._apn_btn = BigButton(tr("apn settings"), tr("edit"),
                              description=tr("Set the access point name required by your cellular carrier. Leave blank for automatic configuration."))
    self._apn_btn.set_click_callback(self._edit_apn)

    # ******** Cellular metered toggle ********
    self._cellular_metered_btn = BigParamControl(tr("cellular metered"), "GsmMetered",
                                                 description=tr("Prevent large uploads over the cellular connection."))

    # Main scroller ----------------------------------
    self._scroller.add_widgets([
      self._wifi_button,
      self._hidden_network_btn,
      self._esim_button,
      self._network_metered_btn,
      self._tethering_toggle_btn,
      self._tethering_password_btn,
      # /* Advanced settings
      self._roaming_btn,
      self._apn_btn,
      self._cellular_metered_btn,
      # */
    ])

  def _update_state(self):
    super()._update_state()

    if self._pending_since is not None:
      if time.monotonic() - self._pending_since > SETTINGS_TIMEOUT:
        self._pending_since = None
        self._pending_action = None
        self._sync_controls()
        gui_app.push_widget(BigDialog("", tr("Timed out updating network settings.")))
    else:
      tethering_ssid = self._wifi_manager.tethering_ssid if self._wifi_manager.is_tethering_active() else ""
      if self._tethering_toggle_btn.get_value() != tethering_ssid:
        self._tethering_toggle_btn.set_value(tethering_ssid)

      tethering_password = self._wifi_manager.tethering_password
      if self._tethering_password_btn.get_value() != tethering_password:
        self._tethering_password_btn.set_value(tethering_password)

    show_cell_settings = not ui_state.prime_state.is_full_prime()
    self._wifi_manager.set_ipv4_forward(show_cell_settings)
    self._roaming_btn.set_visible(show_cell_settings)
    self._apn_btn.set_visible(show_cell_settings)
    self._cellular_metered_btn.set_visible(show_cell_settings)

  def show_event(self):
    super().show_event()
    self._wifi_manager.set_active(True)

    # Process wifi and esim callbacks while at any point in the nav stack
    gui_app.add_nav_stack_tick(self._wifi_manager.process_callbacks)
    gui_app.add_nav_stack_tick(self._cellular_manager.process_callbacks)

  def hide_event(self):
    super().hide_event()
    self._wifi_manager.set_active(False)

    gui_app.remove_nav_stack_tick(self._wifi_manager.process_callbacks)
    gui_app.remove_nav_stack_tick(self._cellular_manager.process_callbacks)

  def _edit_apn(self):
    def update_apn(apn: str):
      apn = apn.strip()
      if apn == "":
        ui_state.params.remove("GsmApn")
      else:
        ui_state.params.put("GsmApn", apn)

    current_apn = ui_state.params.get("GsmApn") or ""
    dlg = BigInputDialog(tr("enter APN..."), current_apn, minimum_length=0, confirm_callback=update_apn)
    gui_app.push_widget(dlg)

  def _connect_to_hidden_network(self):
    def on_ssid_entered(ssid: str):
      ssid = ssid.strip()
      if not ssid:
        return

      def on_password_entered(password: str):
        self._wifi_manager.connect_to_network(ssid, password, hidden=True)
        gui_app.push_widget(self._wifi_ui)

      pwd_dlg = BigInputDialog("enter password...", "", minimum_length=0, max_length=63,
                               confirm_callback=on_password_entered,
                               text_validator=lambda text: len(text) == 0 or 8 <= len(text.encode()) <= 63)
      gui_app.push_widget(pwd_dlg)

    ssid_dlg = BigInputDialog("enter SSID...", "", minimum_length=1, confirm_callback=on_ssid_entered)
    gui_app.push_widget(ssid_dlg)

  def _on_network_updated(self, networks: list[Network]):
    if self._pending_since is None:
      self._sync_controls()

  def _on_connection_changed(self):
    if self._pending_since is None:
      self._sync_controls()

  def _on_settings_updated(self):
    self._pending_since = None
    self._pending_action = None
    self._sync_controls()

  def _on_settings_error(self, error: str):
    self._pending_since = None
    self._pending_action = None
    self._sync_controls()
    msg_key = SETTINGS_ERROR_MESSAGES.get(error)
    msg = tr(msg_key) if msg_key is not None else error
    gui_app.push_widget(BigDialog("", msg))

  def _sync_controls(self):
    # Update tethering state
    tethering_active = self._wifi_manager.is_tethering_active()
    self._tethering_toggle_btn.set_enabled(True)
    self._tethering_password_btn.set_enabled(True)
    self._network_metered_btn.set_enabled(lambda: not self._wifi_manager.is_tethering_active() and bool(self._wifi_manager.ipv4_address))
    self._tethering_toggle_btn.set_checked(tethering_active)
    self._tethering_toggle_btn.set_value(self._wifi_manager.tethering_ssid if tethering_active else "")
    self._tethering_password_btn.set_value(self._wifi_manager.tethering_password)

    # Update network metered
    self._network_metered_btn.set_value(
      {
        MeteredType.UNKNOWN: tr("default"),
        MeteredType.YES: tr("metered"),
        MeteredType.NO: tr("unmetered"),
      }.get(self._wifi_manager.current_network_metered, tr("default")))
