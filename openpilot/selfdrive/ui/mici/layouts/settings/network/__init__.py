import raylib_nb as rl

from openpilot.cereal import log
from openpilot.selfdrive.ui.mici.layouts.settings.network.wifi_ui import WifiIcon, WIFI_ERROR_LABELS
from openpilot.selfdrive.ui.mici.widgets.button import BigButton
from openpilot.common.hardware import HARDWARE
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.cellular_manager import CellularManager, OperationKind, PollState
from openpilot.system.ui.lib.wifi_manager import WifiManager, ConnectStatus, ScanState, SecurityType, WifiError, normalize_ssid

NetworkStrength = log.DeviceState.NetworkStrength
NetworkType = log.DeviceState.NetworkType
_CONNECTING_MODEM_STATES = {"connecting", "searching", "initializing", "enabling", "registering"}


class EsimNetworkButton(BigButton):
  def __init__(self, cellular_manager: CellularManager, *, description: str = ""):
    self._cellular_manager = cellular_manager
    self._cell_icons = {
      NetworkStrength.unknown: gui_app.texture("icons_mici/settings/network/cell_strength_none.png", 64, 47),
      NetworkStrength.poor: gui_app.texture("icons_mici/settings/network/cell_strength_low.png", 64, 47),
      NetworkStrength.moderate: gui_app.texture("icons_mici/settings/network/cell_strength_medium.png", 64, 47),
      NetworkStrength.good: gui_app.texture("icons_mici/settings/network/cell_strength_high.png", 64, 47),
      NetworkStrength.great: gui_app.texture("icons_mici/settings/network/cell_strength_full.png", 64, 47),
    }
    super().__init__(tr("esim"), tr("loading..."), self._cell_icons[NetworkStrength.unknown], scroll=True, description=description)

  def _update_state(self):
    super()._update_state()
    self.set_enabled(self._cellular_manager.is_euicc is not False)
    text, value, icon = self._compute_state()
    self.set_text(text)
    self.set_value(value)
    self.set_icon(icon)

  def _connection_status(self) -> str:
    cm = self._cellular_manager
    ip = cm.modem_state.get("ip_address")
    if ip:
      return ip
    state = str(cm.modem_state.get("state") or "").strip().lower()
    if state in _CONNECTING_MODEM_STATES or cm.modem_state.get("connected") or cm.active_operation == OperationKind.SWITCH:
      return tr("connecting...")
    return tr("not connected")

  def _compute_state(self):
    cm = self._cellular_manager
    none_icon = self._cell_icons[NetworkStrength.unknown]
    status = self._connection_status()
    if cm.is_euicc is False:
      iccid = cm.modem_state.get("iccid") or ""
      if not iccid:
        return tr("sim"), tr("no sim"), none_icon
      return f"{tr('sim')} (...{iccid[-4:]})", status, self._cell_icon()

    if cm.poll_state == PollState.POLL_ERROR:
      return tr("esim"), "unavailable", none_icon

    active = cm.active_profile
    if active is None:
      if cm.poll_state == PollState.INITIALIZING:
        return tr("esim"), tr("loading..."), none_icon
      return tr("esim"), "no active profile", none_icon
    return active.display_name, status, self._cell_icon()

  def _cell_icon(self):
    # read directly from HARDWARE so it reflects modem state even when wifi is the active connection
    strength = HARDWARE.get_network_strength(NetworkType.cell4G)
    return self._cell_icons.get(strength, self._cell_icons[NetworkStrength.unknown])


class WifiNetworkButton(BigButton):
  def __init__(self, wifi_manager: WifiManager, *, description: str = ""):
    self._wifi_manager = wifi_manager
    self._lock_txt = gui_app.texture("icons_mici/settings/network/new/lock.png", 28, 36)
    self._draw_lock = False

    self._wifi_slash_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_slash.png", 64, 56)
    self._wifi_low_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_low.png", 64, 47)
    self._wifi_medium_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_medium.png", 64, 47)
    self._wifi_full_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_full.png", 64, 47)

    super().__init__(tr("wi-fi"), tr("not connected"), self._wifi_slash_txt, scroll=True, description=description)

  def _update_state(self):
    super()._update_state()

    # Update wi-fi button with ssid and ip address (including hidden SSIDs)
    wifi_state = self._wifi_manager.wifi_state
    display_network = next((n for n in self._wifi_manager.networks if n.ssid == wifi_state.ssid), None)
    if wifi_state.status == ConnectStatus.CONNECTING:
      self.set_text(normalize_ssid(wifi_state.ssid or tr("wi-fi")))
      self.set_value(tr("starting") if self._wifi_manager.is_tethering_active() else tr("connecting..."))
    elif wifi_state.status == ConnectStatus.CONNECTED:
      self.set_text(normalize_ssid(wifi_state.ssid or tr("wi-fi")))
      self.set_value(self._wifi_manager.ipv4_address or tr("obtaining IP..."))
    elif wifi_state.error != WifiError.NONE and wifi_state.error_ssid:
      display_network = None
      self.set_text(normalize_ssid(wifi_state.error_ssid))
      self.set_value(WIFI_ERROR_LABELS.get(wifi_state.error, "connection failed"))
    elif self._wifi_manager.scan_state == ScanState.UNAVAILABLE:
      display_network = None
      self.set_text("wi-fi")
      self.set_value("unavailable")
    else:
      display_network = None
      self.set_text(tr("wi-fi"))
      self.set_value(tr("not connected"))

    if display_network is not None:
      strength = WifiIcon.get_strength_icon_idx(display_network.strength)
      self.set_icon(self._wifi_full_txt if strength == 2 else self._wifi_medium_txt if strength == 1 else self._wifi_low_txt)
      self._draw_lock = display_network.security_type not in (SecurityType.OPEN, SecurityType.UNSUPPORTED)
    elif self._wifi_manager.is_tethering_active() or wifi_state.status in (ConnectStatus.CONNECTING, ConnectStatus.CONNECTED):
      # takes a while to get Network or connecting to a hidden SSID
      self.set_icon(self._wifi_full_txt)
      self._draw_lock = self._wifi_manager.is_tethering_active()
    else:
      self.set_icon(self._wifi_slash_txt)
      self._draw_lock = False

  def _draw_content(self, btn_y: float):
    super()._draw_content(btn_y)
    # Render lock icon at lower right of wifi icon if secured
    if self._draw_lock and self._txt_icon is not None:
      icon_x = self._rect.x + self._rect.width - 30 - self._txt_icon.width
      icon_y = btn_y + 30
      lock_x = icon_x + self._txt_icon.width - self._lock_txt.width + 7
      lock_y = icon_y + self._txt_icon.height - self._lock_txt.height + 8
      rl.draw_texture_ex(self._lock_txt, rl.Vector2(lock_x, lock_y), 0.0, 1.0, rl.WHITE)
