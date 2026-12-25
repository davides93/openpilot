import atexit
import queue
import secrets
import threading
import time
import uuid
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import IntEnum
from typing import TYPE_CHECKING, Any

from jeepney import DBusAddress, new_method_call
from jeepney.bus_messages import MatchRule, message_bus
from jeepney.io.blocking import DBusConnection, open_dbus_connection as open_dbus_connection_blocking
from jeepney.io.threading import DBusRouter, open_dbus_connection as open_dbus_connection_threading
from jeepney.low_level import MessageType
from jeepney.wrappers import Properties

from openpilot.common.swaglog import cloudlog
from openpilot.system.ui.lib.networkmanager import (NM, NM_WIRELESS_IFACE, NM_802_11_AP_SEC_PAIR_WEP40,
                                                    NM_802_11_AP_SEC_PAIR_WEP104, NM_802_11_AP_SEC_GROUP_WEP40,
                                                    NM_802_11_AP_SEC_GROUP_WEP104, NM_802_11_AP_SEC_KEY_MGMT_PSK,
                                                    NM_802_11_AP_SEC_KEY_MGMT_802_1X, NM_802_11_AP_FLAGS_NONE,
                                                    NM_802_11_AP_FLAGS_PRIVACY, NM_802_11_AP_FLAGS_WPS,
                                                    NM_PATH, NM_IFACE, NM_OBJECT_MANAGER_PATH, NM_OBJECT_MANAGER_IFACE,
                                                    NM_ACCESS_POINT_IFACE, NM_SETTINGS_PATH,
                                                    NM_SETTINGS_IFACE, NM_CONNECTION_IFACE, NM_DEVICE_IFACE,
                                                    NM_DEVICE_TYPE_WIFI, NM_ACTIVE_CONNECTION_IFACE,
                                                    NM_IP4_CONFIG_IFACE, NM_PROPERTIES_IFACE, NMDeviceState, NMDeviceStateReason)

if TYPE_CHECKING:
  from openpilot.common.params import Params
else:
  try:
    from openpilot.common.params import Params
  except (ImportError, OSError):
    Params = None

TETHERING_IP_ADDRESS = "192.168.43.1"
TETHERING_PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789"
TETHERING_PASSWORD_LENGTH = 12
_LEGACY_TETHERING_PASSWORD = "swagswagcomma"
SIGNAL_QUEUE_SIZE = 10
SCAN_PERIOD_SECONDS = 5

DEBUG = False
_dbus_call_idx = 0


def generate_tethering_password(length: int = TETHERING_PASSWORD_LENGTH) -> str:
  return "".join(secrets.choice(TETHERING_PASSWORD_ALPHABET) for _ in range(length))


def normalize_ssid(ssid: str) -> str:
  return ssid.replace("’", "'")  # for iPhone hotspots


def _wrap_router(router):
  def _wrap(orig):
    def wrapper(msg, **kw):
      global _dbus_call_idx
      _dbus_call_idx += 1
      if DEBUG:
        h = msg.header.fields
        print(f"[DBUS #{_dbus_call_idx}] {h.get(6, '?')} {h.get(3, '?')} {msg.body}")
      return orig(msg, **kw)
    return wrapper
  router.send_and_get_reply = _wrap(router.send_and_get_reply)
  router.send = _wrap(router.send)


class SecurityType(IntEnum):
  OPEN = 0
  WPA = 1
  WPA2 = 2
  WPA3 = 3
  UNSUPPORTED = 4


class MeteredType(IntEnum):
  UNKNOWN = 0
  YES = 1
  NO = 2


def get_security_type(flags: int, wpa_flags: int, rsn_flags: int) -> SecurityType:
  wpa_props = wpa_flags | rsn_flags

  # obtained by looking at flags of networks in the office as reported by an Android phone
  supports_wpa = (NM_802_11_AP_SEC_PAIR_WEP40 | NM_802_11_AP_SEC_PAIR_WEP104 | NM_802_11_AP_SEC_GROUP_WEP40 |
                  NM_802_11_AP_SEC_GROUP_WEP104 | NM_802_11_AP_SEC_KEY_MGMT_PSK)

  if (flags == NM_802_11_AP_FLAGS_NONE) or ((flags & NM_802_11_AP_FLAGS_WPS) and not (wpa_props & supports_wpa)):
    return SecurityType.OPEN
  elif (flags & NM_802_11_AP_FLAGS_PRIVACY) and (wpa_props & supports_wpa) and not (wpa_props & NM_802_11_AP_SEC_KEY_MGMT_802_1X):
    return SecurityType.WPA
  else:
    cloudlog.warning(f"Unsupported network! flags: {flags}, wpa_flags: {wpa_flags}, rsn_flags: {rsn_flags}")
    return SecurityType.UNSUPPORTED


@dataclass(frozen=True)
class Network:
  ssid: str
  strength: int
  security_type: SecurityType
  is_tethering: bool
  is_hidden: bool = False

  @classmethod
  def from_dbus(cls, ssid: str, aps: list["AccessPoint"], is_tethering: bool) -> "Network":
    # we only want to show the strongest AP for each Network/SSID
    strongest_ap = max(aps, key=lambda ap: ap.strength)
    security_type = get_security_type(strongest_ap.flags, strongest_ap.wpa_flags, strongest_ap.rsn_flags)

    return cls(
      ssid=ssid,
      strength=100 if is_tethering else strongest_ap.strength,
      security_type=security_type,
      is_tethering=is_tethering,
    )


@dataclass(frozen=True)
class AccessPoint:
  ssid: str
  bssid: str
  strength: int
  flags: int
  wpa_flags: int
  rsn_flags: int
  ap_path: str

  @classmethod
  def from_dbus(cls, ap_props: dict[str, tuple[str, Any]], ap_path: str) -> "AccessPoint":
    ssid = bytes(ap_props['Ssid'][1]).decode("utf-8", "replace")
    bssid = str(ap_props['HwAddress'][1])
    strength = int(ap_props['Strength'][1])
    flags = int(ap_props['Flags'][1])
    wpa_flags = int(ap_props['WpaFlags'][1])
    rsn_flags = int(ap_props['RsnFlags'][1])

    return cls(
      ssid=ssid,
      bssid=bssid,
      strength=strength,
      flags=flags,
      wpa_flags=wpa_flags,
      rsn_flags=rsn_flags,
      ap_path=ap_path,
    )


class ConnectStatus(IntEnum):
  DISCONNECTED = 0
  CONNECTING = 1
  CONNECTED = 2


class WifiError(IntEnum):
  NONE = 0
  WRONG_PASSWORD = 1
  SSID_NOT_FOUND = 2
  IP_CONFIG_UNAVAILABLE = 3
  TIMEOUT = 4
  CONNECTION_FAILED = 5
  UNAVAILABLE = 6


class ScanState(IntEnum):
  INITIALIZING = 0
  SCANNING = 1
  READY = 2
  UNAVAILABLE = 3


def _map_failed_reason(change_reason: int) -> WifiError:
  if change_reason == NMDeviceStateReason.NO_SECRETS:
    return WifiError.WRONG_PASSWORD
  elif change_reason == NMDeviceStateReason.SSID_NOT_FOUND:
    return WifiError.SSID_NOT_FOUND
  elif change_reason == NMDeviceStateReason.IP_CONFIG_UNAVAILABLE:
    return WifiError.IP_CONFIG_UNAVAILABLE
  elif change_reason == NMDeviceStateReason.SUPPLICANT_TIMEOUT:
    return WifiError.TIMEOUT
  return WifiError.CONNECTION_FAILED


@dataclass(frozen=True)
class WifiState:
  ssid: str | None = None
  status: ConnectStatus = ConnectStatus.DISCONNECTED
  error: WifiError = WifiError.NONE
  error_ssid: str | None = None
  hidden: bool = False


class WifiManager:
  def __init__(self):
    self._networks: list[Network] = []  # an unsorted list of available Networks. a Network can be comprised of multiple APs
    self._active = True  # used to not run when not in settings
    self._exit = False

    # DBus connections
    self._scan_state: ScanState = ScanState.INITIALIZING
    self._last_scan: int = 0
    try:
      self._router_main = DBusRouter(open_dbus_connection_threading(bus="SYSTEM"))  # used by scanner / general method calls
      _wrap_router(self._router_main)
      self._conn_monitor = open_dbus_connection_blocking(bus="SYSTEM")  # used by state monitor thread
      self._nm = DBusAddress(NM_PATH, bus_name=NM, interface=NM_IFACE)
    except Exception:
      # missing, or too slow to answer: AGNOS runs D-Bus in the background, which can be starved or out of memory
      cloudlog.exception("Failed to connect to system D-Bus")
      self._scan_state = ScanState.UNAVAILABLE
      self._exit = True

    # Store wifi device path
    self._wifi_device: str | None = None

    # State
    self._connections: dict[str, str] = {}  # ssid -> connection path, updated via NM signals
    self._hidden_ssids: dict[str, SecurityType] = {}  # hidden ssid -> security type
    self._wifi_state: WifiState = WifiState()
    self._user_epoch: int = 0
    self._ipv4_address: str = ""
    self._current_network_metered: MeteredType = MeteredType.UNKNOWN
    self._tethering_password: str = ""
    self._ipv4_forward = False

    self._last_network_scan: float = 0.0
    self._callback_queue: list[Callable] = []

    self._tethering_ssid = "weedle"
    if Params is not None:
      dongle_id = Params().get("DongleId")
      if dongle_id:
        self._tethering_ssid += "-" + dongle_id[:4]

    # Callbacks
    self._need_auth: list[Callable[[str], None]] = []
    self._activated: list[Callable[[], None]] = []
    self._forgotten: list[Callable[[str | None], None]] = []
    self._networks_updated: list[Callable[[list[Network]], None]] = []
    self._disconnected: list[Callable[[], None]] = []
    self._settings_updated: list[Callable[[], None]] = []
    self._settings_error: list[Callable[[str], None]] = []

    self._scan_lock = threading.Lock()
    self._scan_pending = False
    self._scan_thread = threading.Thread(target=self._network_scanner, daemon=True)
    self._state_thread = threading.Thread(target=self._monitor_state, daemon=True)

    # one thread does the requests: starting one waits for it to run, which can take the UI a frame
    self._requests: queue.Queue[Callable[[], None]] = queue.Queue()
    threading.Thread(target=self._handle_requests, daemon=True).start()
    if not self._exit:
      self._initialize()
    atexit.register(self.stop)

  def _initialize(self):
    def worker():
      self._wait_for_wifi_device()

      # TODO: wait for state thread to start before adding tethering connection, tiny race currently
      self._scan_thread.start()
      self._state_thread.start()

      self._init_connections()
      if Params is not None and self._tethering_ssid not in self._connections:
        self._add_tethering_connection()

      self._init_wifi_state()

      self._init_tethering_password()
      cloudlog.debug("WifiManager initialized")

    threading.Thread(target=worker, daemon=True).start()

  def _handle_requests(self):
    while True:
      request = self._requests.get()
      try:
        request()
      except Exception:
        cloudlog.exception("WifiManager request failed")

  def _init_wifi_state(self, block: bool = True):
    def worker():
      if self._wifi_device is None:
        cloudlog.warning("No WiFi device found")
        return

      epoch = self._user_epoch

      dev_addr = DBusAddress(self._wifi_device, bus_name=NM, interface=NM_DEVICE_IFACE)
      state_reply = self._router_main.send_and_get_reply(Properties(dev_addr).get('State'))
      if state_reply.header.message_type == MessageType.error:
        cloudlog.warning(f"Failed to get WiFi device state: {state_reply}")
        return
      dev_state = state_reply.body[0][1]

      ssid: str | None = None
      status = ConnectStatus.DISCONNECTED
      if NMDeviceState.PREPARE <= dev_state <= NMDeviceState.SECONDARIES and dev_state != NMDeviceState.NEED_AUTH:
        status = ConnectStatus.CONNECTING
      elif dev_state == NMDeviceState.ACTIVATED:
        status = ConnectStatus.CONNECTED

      conn_path, _ = self._get_active_wifi_connection()
      if conn_path:
        ssid = next((s for s, p in self._connections.items() if p == conn_path), None)

      # Discard if user acted during DBus calls
      if self._user_epoch != epoch:
        return

      prev_error = self._wifi_state.error
      prev_error_ssid = self._wifi_state.error_ssid
      if ssid is not None and ssid == prev_error_ssid:
        prev_error = WifiError.NONE
        prev_error_ssid = None

      self._wifi_state = WifiState(
        ssid=ssid,
        status=status,
        error=prev_error,
        error_ssid=prev_error_ssid,
        hidden=bool(ssid and ssid in self._hidden_ssids),
      )

    if block:
      worker()
    else:
      self._requests.put(worker)

  def add_callbacks(self, need_auth: Callable[[str], None] | None = None,
                    activated: Callable[[], None] | None = None,
                    forgotten: Callable[[str | None], None] | None = None,
                    networks_updated: Callable[[list[Network]], None] | None = None,
                    disconnected: Callable[[], None] | None = None,
                    settings_updated: Callable[[], None] | None = None,
                    settings_error: Callable[[str], None] | None = None):
    if need_auth is not None:
      self._need_auth.append(need_auth)
    if activated is not None:
      self._activated.append(activated)
    if forgotten is not None:
      self._forgotten.append(forgotten)
    if networks_updated is not None:
      self._networks_updated.append(networks_updated)
    if disconnected is not None:
      self._disconnected.append(disconnected)
    if settings_updated is not None:
      self._settings_updated.append(settings_updated)
    if settings_error is not None:
      self._settings_error.append(settings_error)

  @property
  def networks(self) -> list[Network]:
    networks = list(self._networks)
    seen_ssids = {n.ssid for n in networks}

    extra_hidden_ssids: list[str] = []
    for ssid in (self._wifi_state.ssid, self._wifi_state.error_ssid):
      if ssid and ssid not in seen_ssids and (ssid in self._hidden_ssids or (ssid == self._wifi_state.ssid and self._wifi_state.hidden)):
        extra_hidden_ssids.append(ssid)
        seen_ssids.add(ssid)

    for ssid in self._hidden_ssids:
      if ssid not in seen_ssids and ssid in self._connections:
        extra_hidden_ssids.append(ssid)
        seen_ssids.add(ssid)

    for ssid in extra_hidden_ssids:
      networks.append(Network(
        ssid=ssid,
        strength=100,
        security_type=self._hidden_ssids.get(ssid, SecurityType.WPA),
        is_tethering=False,
        is_hidden=True,
      ))

    # Sort by connected/connecting, then known, then strength, then alphabetically. This is a pure UI ordering and should not affect underlying state.
    return sorted(networks, key=lambda n: (n.ssid != self._wifi_state.ssid, not self.is_connection_saved(n.ssid), -n.strength, n.ssid.lower()))

  @property
  def wifi_state(self) -> WifiState:
    return self._wifi_state

  @property
  def scan_state(self) -> ScanState:
    return self._scan_state

  def get_error_for_ssid(self, ssid: str) -> WifiError:
    wifi_state = self._wifi_state
    return wifi_state.error if wifi_state.error_ssid == ssid else WifiError.NONE

  def clear_error(self, ssid: str | None = None):
    wifi_state = self._wifi_state
    if wifi_state.error != WifiError.NONE and (ssid is None or wifi_state.error_ssid == ssid):
      self._wifi_state = replace(wifi_state, error=WifiError.NONE, error_ssid=None)

  @property
  def ipv4_address(self) -> str:
    return self._ipv4_address

  @property
  def current_network_metered(self) -> MeteredType:
    return self._current_network_metered

  @property
  def connecting_to_ssid(self) -> str | None:
    wifi_state = self._wifi_state
    return wifi_state.ssid if wifi_state.status == ConnectStatus.CONNECTING else None

  @property
  def connected_ssid(self) -> str | None:
    wifi_state = self._wifi_state
    return wifi_state.ssid if wifi_state.status == ConnectStatus.CONNECTED else None

  @property
  def tethering_ssid(self) -> str:
    return self._tethering_ssid

  @property
  def tethering_password(self) -> str:
    return self._tethering_password

  def _set_connecting(self, ssid: str | None, hidden: bool = False):
    # Called by user action, or sequentially from state change handler
    self._user_epoch += 1
    self._wifi_state = WifiState(
      ssid=ssid,
      status=ConnectStatus.DISCONNECTED if ssid is None else ConnectStatus.CONNECTING,
      hidden=bool(ssid and (hidden or ssid in self._hidden_ssids)),
    )

  def _set_failed(self, failed_ssid: str | None, error: WifiError):
    self._user_epoch += 1
    self._wifi_state = WifiState(
      ssid=None,
      status=ConnectStatus.DISCONNECTED,
      error=error,
      error_ssid=failed_ssid,
    )
    self._enqueue_callbacks(self._disconnected)

  def _enqueue_callbacks(self, cbs: list[Callable], *args):
    for cb in cbs:
      self._callback_queue.append(lambda _cb=cb: _cb(*args))

  def process_callbacks(self):
    # Call from UI thread to run any pending callbacks
    to_run, self._callback_queue = self._callback_queue, []
    for cb in to_run:
      cb()

  def set_active(self, active: bool):
    self._active = active

    # Update networks and WiFi state (to self-heal) immediately when activating for UI
    if active:
      self._init_wifi_state(block=False)
      self._update_networks(block=False)

  def _monitor_state(self):
    # Filter for signals
    rules = (
      MatchRule(
        type="signal",
        interface=NM_DEVICE_IFACE,
        member="StateChanged",
        path=self._wifi_device,
      ),
      MatchRule(
        type="signal",
        interface=NM_SETTINGS_IFACE,
        member="NewConnection",
        path=NM_SETTINGS_PATH,
      ),
      MatchRule(
        type="signal",
        interface=NM_SETTINGS_IFACE,
        member="ConnectionRemoved",
        path=NM_SETTINGS_PATH,
      ),
      MatchRule(
        type="signal",
        interface=NM_PROPERTIES_IFACE,
        member="PropertiesChanged",
        path=self._wifi_device,
      ),
    )

    for rule in rules:
      self._conn_monitor.send_and_get_reply(message_bus.AddMatch(rule))

    with (self._conn_monitor.filter(rules[0], bufsize=SIGNAL_QUEUE_SIZE) as state_q,
          self._conn_monitor.filter(rules[1], bufsize=SIGNAL_QUEUE_SIZE) as new_conn_q,
          self._conn_monitor.filter(rules[2], bufsize=SIGNAL_QUEUE_SIZE) as removed_conn_q,
          self._conn_monitor.filter(rules[3], bufsize=SIGNAL_QUEUE_SIZE) as props_q):
      while not self._exit:
        try:
          self._conn_monitor.recv_messages(timeout=1)
        except TimeoutError:
          continue

        # Connection added/removed
        while len(removed_conn_q):
          conn_path = removed_conn_q.popleft().body[0]
          self._connection_removed(conn_path)
        while len(new_conn_q):
          conn_path = new_conn_q.popleft().body[0]
          self._new_connection(conn_path)

        # PropertiesChanged on wifi device (LastScan = scan complete)
        while len(props_q):
          iface, changed, _ = props_q.popleft().body
          if iface == NM_WIRELESS_IFACE and 'LastScan' in changed:
            self._update_networks(block=False)

        # Device state changes
        while len(state_q):
          new_state, previous_state, change_reason = state_q.popleft().body

          self._handle_state_change(new_state, previous_state, change_reason)

  def _handle_state_change(self, new_state: int, prev_state: int, change_reason: int):
    # Thread safety: _wifi_state is read/written by both the monitor thread (this handler)
    # and the main thread (_set_connecting via connect/activate). PREPARE/CONFIG and ACTIVATED
    # have a read-then-write pattern with a slow DBus call in between — if _set_connecting
    # runs mid-call, the handler would overwrite the user's newer state with stale data.
    #
    # The _user_epoch counter solves this without locks. _set_connecting increments the epoch
    # on every user action. Handlers snapshot the epoch before their DBus call and compare
    # after: if it changed, a user action occurred during the call and the stale result is
    # discarded. Combined with deterministic fixes (skip DBus lookup when ssid already set,
    # DEACTIVATING clears CONNECTED on CONNECTION_REMOVED, CONNECTION_REMOVED guard),
    # all known race windows are closed.

    if new_state == NMDeviceState.DISCONNECTED:
      if change_reason == NMDeviceStateReason.NEW_ACTIVATION:
        return

      # Guard: forget A while connecting to B fires CONNECTION_REMOVED. Don't clear B's state
      # if B is still a known connection. If B hasn't arrived in _connections yet (late
      # NewConnection), state clears here but PREPARE recovers via DBus lookup.
      if (change_reason == NMDeviceStateReason.CONNECTION_REMOVED and self._wifi_state.ssid and
        self._wifi_state.ssid in self._connections):
        return

      # NM always follows FAILED with DISCONNECTED(NONE). Preserve the typed failure state
      # and avoid emitting a duplicate disconnected callback.
      if (prev_state == NMDeviceState.FAILED and self._wifi_state.status == ConnectStatus.DISCONNECTED and
          self._wifi_state.error != WifiError.NONE):
        return

      was_active = self._wifi_state.status != ConnectStatus.DISCONNECTED
      self._set_connecting(None)
      if was_active:
        self._enqueue_callbacks(self._disconnected)

    elif new_state in (NMDeviceState.PREPARE, NMDeviceState.CONFIG):
      epoch = self._user_epoch

      if self._wifi_state.ssid is not None:
        if self._wifi_state.ssid == self._wifi_state.error_ssid:
          self._wifi_state = replace(self._wifi_state, status=ConnectStatus.CONNECTING, error=WifiError.NONE, error_ssid=None)
        else:
          self._wifi_state = replace(self._wifi_state, status=ConnectStatus.CONNECTING)
        return

      # Auto-connection when NetworkManager connects to known networks on its own (ssid=None): look up ssid from NM
      wifi_state = replace(self._wifi_state, status=ConnectStatus.CONNECTING)

      conn_path, _ = self._get_active_wifi_connection(self._conn_monitor)

      # Discard if user acted during DBus call
      if self._user_epoch != epoch:
        return

      if conn_path is None:
        cloudlog.warning("Failed to get active wifi connection during PREPARE/CONFIG state")
      else:
        ssid = next((s for s, p in self._connections.items() if p == conn_path), None)
        wifi_state = replace(wifi_state, ssid=ssid, hidden=bool(ssid and ssid in self._hidden_ssids))
        if ssid is not None and ssid == wifi_state.error_ssid:
          wifi_state = replace(wifi_state, error=WifiError.NONE, error_ssid=None)

      self._wifi_state = wifi_state

    # BAD PASSWORD
    # - strong network rejects with NEED_AUTH+SUPPLICANT_DISCONNECT
    # - weak/gone network fails with FAILED+NO_SECRETS
    # TODO: sometimes on PC it's observed no future signals are fired if mouse is held down blocking wrong password dialog
    elif ((new_state == NMDeviceState.NEED_AUTH and change_reason == NMDeviceStateReason.SUPPLICANT_DISCONNECT
           and prev_state == NMDeviceState.CONFIG) or
          (new_state == NMDeviceState.FAILED and change_reason == NMDeviceStateReason.NO_SECRETS)):

      # prev_state guard: real auth failures come from CONFIG (supplicant handshake).
      # Stale NEED_AUTH from a prior connection during network switching arrives with
      # prev_state=DISCONNECTED and must be ignored to avoid a false wrong-password callback.
      if self._wifi_state.ssid:
        failed_ssid = self._wifi_state.ssid
        self._enqueue_callbacks(self._need_auth, failed_ssid)
        self._set_failed(failed_ssid, WifiError.WRONG_PASSWORD)

    elif new_state == NMDeviceState.FAILED:
      error = _map_failed_reason(change_reason)
      if self._wifi_state.ssid is not None:
        self._set_failed(self._wifi_state.ssid, error)
      elif self._wifi_state.status != ConnectStatus.DISCONNECTED:
        self._set_failed(None, error)

    elif new_state in (NMDeviceState.NEED_AUTH, NMDeviceState.IP_CONFIG, NMDeviceState.IP_CHECK,
                       NMDeviceState.SECONDARIES):
      pass

    elif new_state == NMDeviceState.ACTIVATED:
      # Note that IP address from Ip4Config may not be propagated immediately and could take until the next scan results
      epoch = self._user_epoch
      wifi_state = replace(self._wifi_state, status=ConnectStatus.CONNECTED)

      conn_path, _ = self._get_active_wifi_connection(self._conn_monitor)

      # Discard if user acted during DBus call
      if self._user_epoch != epoch:
        return

      if conn_path is None:
        cloudlog.warning("Failed to get active wifi connection during ACTIVATED state")
      else:
        ssid = next((s for s, p in self._connections.items() if p == conn_path), None)
        wifi_state = replace(wifi_state, ssid=ssid, hidden=bool(ssid and ssid in self._hidden_ssids))

      if wifi_state.ssid is not None and wifi_state.ssid == wifi_state.error_ssid:
        wifi_state = replace(wifi_state, error=WifiError.NONE, error_ssid=None)

      self._wifi_state = wifi_state
      self._update_active_connection_info()
      self._enqueue_callbacks(self._activated)

      # Persist volatile connections (created by AddAndActivateConnection2) to disk
      if conn_path is not None:
        conn_addr = DBusAddress(conn_path, bus_name=NM, interface=NM_CONNECTION_IFACE)
        save_reply = self._conn_monitor.send_and_get_reply(new_method_call(conn_addr, 'Save'))
        if save_reply.header.message_type == MessageType.error:
          cloudlog.warning(f"Failed to persist connection to disk: {save_reply}")

    elif new_state == NMDeviceState.DEACTIVATING:
      # Must clear state when forgetting the currently connected network so the UI
      # doesn't flash "connected" after the eager "forgetting..." state resets
      # (the forgotten callback fires between DEACTIVATING and DISCONNECTED).
      # Only clear CONNECTED — CONNECTING must be preserved for forget-A-connect-B.
      if change_reason == NMDeviceStateReason.CONNECTION_REMOVED and self._wifi_state.status == ConnectStatus.CONNECTED:
        self._set_connecting(None)
        self._enqueue_callbacks(self._disconnected)

  def _network_scanner(self):
    while not self._exit:
      if self._active:
        if time.monotonic() - self._last_network_scan > SCAN_PERIOD_SECONDS:
          self._request_scan()
          self._last_network_scan = time.monotonic()
      time.sleep(1 / 2.)

  def _wait_for_wifi_device(self):
    while not self._exit:
      device_path = self._get_adapter(NM_DEVICE_TYPE_WIFI)
      if device_path is not None:
        self._wifi_device = device_path
        self._scan_state = ScanState.SCANNING
        break
      self._scan_state = ScanState.UNAVAILABLE
      time.sleep(1)

  def _get_adapter(self, adapter_type: int) -> str | None:
    # Return the first NetworkManager device path matching adapter_type
    try:
      reply = self._router_main.send_and_get_reply(new_method_call(self._nm, 'GetDevices'))
      if reply.header.message_type == MessageType.error:
        # NetworkManager is not available, body holds an error string instead of device paths
        return None
      for device_path in reply.body[0]:
        dev_addr = DBusAddress(device_path, bus_name=NM, interface=NM_DEVICE_IFACE)
        dev_type = self._router_main.send_and_get_reply(Properties(dev_addr).get('DeviceType')).body[0][1]
        if dev_type == adapter_type:
          return str(device_path)
    except Exception as e:
      cloudlog.exception(f"Error getting adapter type {adapter_type}: {e}")
    return None

  def _init_connections(self) -> None:
    settings_addr = DBusAddress(NM_SETTINGS_PATH, bus_name=NM, interface=NM_SETTINGS_IFACE)
    known_connections = self._router_main.send_and_get_reply(new_method_call(settings_addr, 'ListConnections')).body[0]

    conns: dict[str, str] = {}
    for conn_path in known_connections:
      settings = self._get_connection_settings(conn_path)

      if len(settings) == 0:
        cloudlog.warning(f'Failed to get connection settings for {conn_path}')
        continue

      if "802-11-wireless" in settings:
        wireless = settings['802-11-wireless']
        ssid = wireless['ssid'][1].decode("utf-8", "replace")
        if ssid != "":
          conns[ssid] = conn_path
          if bool(wireless.get('hidden', ('b', False))[1]):
            self._hidden_ssids[ssid] = SecurityType.WPA if '802-11-wireless-security' in settings else SecurityType.OPEN
    self._connections = conns

  def _new_connection(self, conn_path: str):
    settings = self._get_connection_settings(conn_path)

    if "802-11-wireless" in settings:
      wireless = settings['802-11-wireless']
      ssid = wireless['ssid'][1].decode("utf-8", "replace")
      if ssid != "":
        self._connections[ssid] = conn_path
        if bool(wireless.get('hidden', ('b', False))[1]):
          self._hidden_ssids[ssid] = SecurityType.WPA if '802-11-wireless-security' in settings else SecurityType.OPEN

  def _connection_removed(self, conn_path: str):
    self._connections = {ssid: path for ssid, path in self._connections.items() if path != conn_path}

  def _get_active_connections(self, router: DBusConnection | DBusRouter | None = None):
    # Returns list of ActiveConnection
    if router is None:
      router = self._router_main

    return router.send_and_get_reply(Properties(self._nm).get('ActiveConnections')).body[0][1]

  def _get_active_wifi_connection(self, router: DBusConnection | DBusRouter | None = None) -> tuple[str | None, dict | None]:
    # Returns first Connection settings path and ActiveConnection props from ActiveConnections with Type 802-11-wireless
    if router is None:
      router = self._router_main

    for active_conn in self._get_active_connections(router):
      conn_addr = DBusAddress(active_conn, bus_name=NM, interface=NM_ACTIVE_CONNECTION_IFACE)
      reply = router.send_and_get_reply(Properties(conn_addr).get_all())

      if reply.header.message_type == MessageType.error:
        cloudlog.warning(f"Failed to get active connection properties for {active_conn}: {reply}")
        continue

      props = reply.body[0]

      conn_path = props.get('Connection', ('o', '/'))[1]
      if props.get('Type', ('s', ''))[1] == '802-11-wireless' and conn_path != '/':
        return conn_path, props

    return None, None

  def _get_connection_settings(self, conn_path: str) -> dict:
    conn_addr = DBusAddress(conn_path, bus_name=NM, interface=NM_CONNECTION_IFACE)
    reply = self._router_main.send_and_get_reply(new_method_call(conn_addr, 'GetSettings'))
    if reply.header.message_type == MessageType.error:
      cloudlog.warning(f'Failed to get connection settings: {reply}')
      return {}
    return dict(reply.body[0])

  def _add_tethering_connection(self):
    password = generate_tethering_password()
    connection = {
      'connection': {
        'type': ('s', '802-11-wireless'),
        'uuid': ('s', str(uuid.uuid4())),
        'id': ('s', 'Hotspot'),
        'autoconnect-retries': ('i', 0),
        'interface-name': ('s', 'wlan0'),
        'autoconnect': ('b', False),
      },
      '802-11-wireless': {
        'band': ('s', 'bg'),
        'mode': ('s', 'ap'),
        'ssid': ('ay', self._tethering_ssid.encode("utf-8")),
      },
      '802-11-wireless-security': {
        'group': ('as', ['ccmp']),
        'key-mgmt': ('s', 'wpa-psk'),
        'pairwise': ('as', ['ccmp']),
        'proto': ('as', ['rsn']),
        'psk': ('s', password),
      },
      'ipv4': {
        'method': ('s', 'shared'),
        'address-data': ('aa{sv}', [[
          ('address', ('s', TETHERING_IP_ADDRESS)),
          ('prefix', ('u', 24)),
        ]]),
        'gateway': ('s', TETHERING_IP_ADDRESS),
        'never-default': ('b', True),
      },
      'ipv6': {'method': ('s', 'ignore')},
    }

    settings_addr = DBusAddress(NM_SETTINGS_PATH, bus_name=NM, interface=NM_SETTINGS_IFACE)
    reply = self._router_main.send_and_get_reply(new_method_call(settings_addr, 'AddConnection', 'a{sa{sv}}', (connection,)))
    if reply is not None and reply.header.message_type == MessageType.error:
      cloudlog.warning(f"Failed to add tethering connection: {reply}")
      return

    self._tethering_password = password
    if reply is not None and getattr(reply, 'body', None) and hasattr(self, '_connections'):
      self._connections[self._tethering_ssid] = str(reply.body[0])

  def _recover_worker_error(self, ssid: str, epoch: int, error: WifiError):
    if self._wifi_device is not None:
      self._init_wifi_state()
    if self._user_epoch != epoch:
      return
    wifi_state = self._wifi_state
    if wifi_state.status == ConnectStatus.CONNECTING and wifi_state.ssid == ssid:
      wifi_state = WifiState(ssid=None, status=ConnectStatus.DISCONNECTED)
    self._wifi_state = replace(wifi_state, error=error, error_ssid=ssid)
    self._enqueue_callbacks(self._disconnected)

  def connect_to_network(self, ssid: str, password: str, hidden: bool = False):
    is_hidden = hidden or ssid in self._hidden_ssids
    if is_hidden:
      self._hidden_ssids[ssid] = SecurityType.WPA if password else SecurityType.OPEN
    self._set_connecting(ssid, hidden=is_hidden)
    epoch = self._user_epoch
    if is_hidden:
      self._enqueue_callbacks(self._networks_updated, self.networks)

    def worker():
      # Clear all connections that may already exist to the network we are connecting to
      self.forget_connection(ssid, block=True, keep_hidden=is_hidden)

      connection = {
        'connection': {
          'type': ('s', '802-11-wireless'),
          'uuid': ('s', str(uuid.uuid4())),
          'id': ('s', f'openpilot connection {ssid}'),
          'autoconnect-retries': ('i', 0),
        },
        '802-11-wireless': {
          'ssid': ('ay', ssid.encode("utf-8")),
          'hidden': ('b', is_hidden),
          'mode': ('s', 'infrastructure'),
        },
        'ipv4': {
          'method': ('s', 'auto'),
          'dns-priority': ('i', 600),
        },
        'ipv6': {'method': ('s', 'ignore')},
      }

      if password:
        connection['802-11-wireless-security'] = {
          'key-mgmt': ('s', 'wpa-psk'),
          'auth-alg': ('s', 'open'),
          'psk': ('s', password),
        }

      # Volatile connection auto-deletes on disconnect (wrong password, user switches networks)
      # Persisted to disk on ACTIVATED via Save()
      if self._wifi_device is None:
        cloudlog.warning("No WiFi device found")
        self._recover_worker_error(ssid, epoch, WifiError.UNAVAILABLE)
        return

      try:
        reply = self._router_main.send_and_get_reply(new_method_call(self._nm, 'AddAndActivateConnection2', 'a{sa{sv}}ooa{sv}',
                                                                     (connection, self._wifi_device, "/", {'persist': ('s', 'volatile')})))
      except Exception:
        cloudlog.exception(f"D-Bus error adding and activating connection for {ssid}")
        self._recover_worker_error(ssid, epoch, WifiError.CONNECTION_FAILED)
        return

      if reply.header.message_type == MessageType.error:
        cloudlog.warning(f"Failed to add and activate connection for {ssid}: {reply}")
        self._recover_worker_error(ssid, epoch, WifiError.CONNECTION_FAILED)

    self._requests.put(worker)

  def forget_connection(self, ssid: str, block: bool = False, keep_hidden: bool = False):
    def worker():
      conn_path = self._connections.get(ssid, None)
      if conn_path is None:
        cloudlog.warning(f"Trying to forget unknown connection: {ssid}")
      else:
        conn_addr = DBusAddress(conn_path, bus_name=NM, interface=NM_CONNECTION_IFACE)
        self._router_main.send_and_get_reply(new_method_call(conn_addr, 'Delete'))

      was_hidden = ssid in self._hidden_ssids
      if not keep_hidden and was_hidden:
        self._hidden_ssids.pop(ssid, None)
        self.clear_error(ssid)
        self._enqueue_callbacks(self._networks_updated, self.networks)

      self._enqueue_callbacks(self._forgotten, ssid)

    if block:
      worker()
    else:
      self._requests.put(worker)

  def activate_connection(self, ssid: str, block: bool = False):
    self._set_connecting(ssid, hidden=ssid in self._hidden_ssids)
    epoch = self._user_epoch

    def worker():
      conn_path = self._connections.get(ssid, None)
      if self._wifi_device is None:
        cloudlog.warning(f"Failed to activate connection for {ssid}: wifi_device=None")
        self._recover_worker_error(ssid, epoch, WifiError.UNAVAILABLE)
        return
      if conn_path is None:
        cloudlog.warning(f"Failed to activate connection for {ssid}: conn_path=None")
        self._recover_worker_error(ssid, epoch, WifiError.CONNECTION_FAILED)
        return

      try:
        reply = self._router_main.send_and_get_reply(new_method_call(self._nm, 'ActivateConnection', 'ooo',
                                                                     (conn_path, self._wifi_device, "/")))
      except Exception:
        cloudlog.exception(f"D-Bus error activating connection for {ssid}")
        self._recover_worker_error(ssid, epoch, WifiError.CONNECTION_FAILED)
        return

      if reply.header.message_type == MessageType.error:
        cloudlog.warning(f"Failed to activate connection for {ssid}: {reply}")
        self._recover_worker_error(ssid, epoch, WifiError.CONNECTION_FAILED)

    if block:
      worker()
    else:
      self._requests.put(worker)

  def _deactivate_connection(self, ssid: str) -> bool:
    for active_conn in self._get_active_connections():
      conn_addr = DBusAddress(active_conn, bus_name=NM, interface=NM_ACTIVE_CONNECTION_IFACE)
      reply = self._router_main.send_and_get_reply(Properties(conn_addr).get('SpecificObject'))
      if reply.header.message_type == MessageType.error:
        continue  # object gone (e.g. rapid connect/disconnect)

      specific_obj_path = reply.body[0][1]

      if specific_obj_path != "/":
        ap_addr = DBusAddress(specific_obj_path, bus_name=NM, interface=NM_ACCESS_POINT_IFACE)
        ap_reply = self._router_main.send_and_get_reply(Properties(ap_addr).get('Ssid'))
        if ap_reply.header.message_type == MessageType.error:
          continue  # AP gone (e.g. mode switch)

        ap_ssid = bytes(ap_reply.body[0][1]).decode("utf-8", "replace")

        if ap_ssid == ssid:
          deact_reply = self._router_main.send_and_get_reply(new_method_call(self._nm, 'DeactivateConnection', 'o', (active_conn,)))
          if deact_reply.header.message_type == MessageType.error:
            cloudlog.warning(f"Failed to deactivate connection for {ssid}: {deact_reply}")
            return False
          return True
    return True

  def is_tethering_active(self) -> bool:
    # Check ssid, not connected_ssid, to also catch connecting state
    return self._wifi_state.ssid == self._tethering_ssid

  def is_connection_saved(self, ssid: str) -> bool:
    return ssid in self._connections

  def _init_tethering_password(self):
    password = self._get_tethering_password()
    if password == _LEGACY_TETHERING_PASSWORD:
      self.set_tethering_password(generate_tethering_password(), block=True)
    elif password:
      self._tethering_password = password

  def set_tethering_password(self, password: str, block: bool = False):
    def worker():
      error: str | None = None
      try:
        conn_path = self._connections.get(self._tethering_ssid, None)
        if conn_path is None:
          cloudlog.warning('No tethering connection found')
          error = 'tethering_password'
          return

        settings = self._get_connection_settings(conn_path)
        if len(settings) == 0:
          cloudlog.warning(f'Failed to get tethering settings for {conn_path}')
          error = 'tethering_password'
          return

        settings.setdefault('802-11-wireless-security', {})['psk'] = ('s', password)

        conn_addr = DBusAddress(conn_path, bus_name=NM, interface=NM_CONNECTION_IFACE)
        reply = self._router_main.send_and_get_reply(new_method_call(conn_addr, 'Update', 'a{sa{sv}}', (settings,)))
        if reply.header.message_type == MessageType.error:
          cloudlog.warning(f'Failed to update tethering settings: {reply}')
          error = 'tethering_password'
          return

        self._tethering_password = password
        if self.is_tethering_active():
          self.activate_connection(self._tethering_ssid, block=True)
          if not self.is_tethering_active():
            error = 'tethering_password'
      except Exception as e:
        cloudlog.warning(f'Error updating tethering password: {e}')
        error = 'tethering_password'
      finally:
        if error is not None:
          self._enqueue_callbacks(self._settings_error, error)
        self._enqueue_callbacks(self._settings_updated)

    if block:
      worker()
    else:
      self._requests.put(worker)

  def _get_tethering_password(self) -> str:
    conn_path = self._connections.get(self._tethering_ssid, None)
    if conn_path is None:
      cloudlog.warning('No tethering connection found')
      return ''

    reply = self._router_main.send_and_get_reply(new_method_call(
      DBusAddress(conn_path, bus_name=NM, interface=NM_CONNECTION_IFACE),
      'GetSecrets', 's', ('802-11-wireless-security',)
    ))

    if reply.header.message_type == MessageType.error:
      cloudlog.warning(f'Failed to get tethering password: {reply}')
      return ''

    conn_secrets = reply.body[0]
    if '802-11-wireless-security' not in conn_secrets:
      return ''

    return str(conn_secrets['802-11-wireless-security'].get('psk', ('s', ''))[1])

  def set_ipv4_forward(self, enabled: bool):
    self._ipv4_forward = enabled

  def set_tethering_active(self, active: bool):
    def worker():
      error: str | None = None
      try:
        if active:
          self.activate_connection(self._tethering_ssid, block=True)

          if not self.is_tethering_active():
            error = 'tethering_active'
          elif not self._ipv4_forward:
            def disable_forward():
              cloudlog.warning("net.ipv4.ip_forward = 0")
              subprocess.run(["sudo", "sysctl", "net.ipv4.ip_forward=0"], check=False)
            threading.Timer(5, disable_forward).start()
        else:
          if not self._deactivate_connection(self._tethering_ssid):
            error = 'tethering_active'
      except Exception as e:
        cloudlog.warning(f'Error toggling tethering: {e}')
        error = 'tethering_active'
      finally:
        if error is not None:
          self._enqueue_callbacks(self._settings_error, error)
        self._enqueue_callbacks(self._settings_updated)

    self._requests.put(worker)

  def set_current_network_metered(self, metered: MeteredType):
    def worker():
      error: str | None = None
      try:
        if self.is_tethering_active():
          return

        conn_path, _ = self._get_active_wifi_connection()
        if conn_path is None:
          cloudlog.warning('No active WiFi connection found')
          error = 'network_metered'
          return

        settings = self._get_connection_settings(conn_path)

        if len(settings) == 0:
          cloudlog.warning(f'Failed to get connection settings for {conn_path}')
          error = 'network_metered'
          return

        settings['connection']['metered'] = ('i', int(metered))

        conn_addr = DBusAddress(conn_path, bus_name=NM, interface=NM_CONNECTION_IFACE)
        reply = self._router_main.send_and_get_reply(new_method_call(conn_addr, 'Update', 'a{sa{sv}}', (settings,)))
        if reply.header.message_type == MessageType.error:
          cloudlog.warning(f'Failed to update metered settings: {reply}')
          error = 'network_metered'
          return

        self._current_network_metered = metered
      except Exception as e:
        cloudlog.warning(f'Error updating metered settings: {e}')
        error = 'network_metered'
      finally:
        if error is not None:
          self._enqueue_callbacks(self._settings_error, error)
        self._enqueue_callbacks(self._settings_updated)

    self._requests.put(worker)

  def _request_scan(self):
    if self._wifi_device is None:
      cloudlog.warning("No WiFi device found")
      return

    if self._scan_state == ScanState.INITIALIZING:
      self._scan_state = ScanState.SCANNING

    wifi_addr = DBusAddress(self._wifi_device, bus_name=NM, interface=NM_WIRELESS_IFACE)
    reply = self._router_main.send_and_get_reply(new_method_call(wifi_addr, 'RequestScan', 'a{sv}', ({},)))

    if reply.header.message_type == MessageType.error:
      cloudlog.warning(f"Failed to request scan: {reply}")

  def _update_networks(self, block: bool = True):
    if not self._active:
      return

    def worker():
      if self._wifi_device is None:
        cloudlog.warning("No WiFi device found")
        return

      result = self._fetch_networks_and_connection_info()
      if result is None:
        with self._scan_lock:
          if not self._networks:
            self._scan_state = ScanState.UNAVAILABLE
        return

      networks, ipv4_address, metered = result

      with self._scan_lock:
        self._networks = networks
        self._ipv4_address = ipv4_address
        self._current_network_metered = metered
        if len(networks) > 0 or self._last_scan != -1:
          self._scan_state = ScanState.READY
        else:
          self._scan_state = ScanState.SCANNING

      self._enqueue_callbacks(self._networks_updated, self.networks)  # sorted

    if block:
      worker()
    else:
      with self._scan_lock:
        if self._scan_pending:
          return
        self._scan_pending = True

      def async_worker():
        with self._scan_lock:
          self._scan_pending = False
        if not self._active:
          return
        worker()

      self._requests.put(async_worker)

  def _parse_ap_props(self, aps: dict[str, list[AccessPoint]], ap_props: dict[str, tuple[str, Any]], ap_path: str) -> None:
    try:
      ap = AccessPoint.from_dbus(ap_props, ap_path)
      if ap.ssid == "":
        return

      if ap.ssid not in aps:
        aps[ap.ssid] = []

      aps[ap.ssid].append(ap)
    except Exception:
      # catch all for parsing errors
      cloudlog.exception(f"Failed to parse AP properties for {ap_path}")

  def _fetch_networks_and_connection_info(self) -> tuple[list[Network], str, MeteredType] | None:
    om_addr = DBusAddress(NM_OBJECT_MANAGER_PATH, bus_name=NM, interface=NM_OBJECT_MANAGER_IFACE)
    om_reply = self._router_main.send_and_get_reply(new_method_call(om_addr, 'GetManagedObjects'))
    if om_reply.header.message_type == MessageType.error:
      cloudlog.warning(f"Failed to get managed objects, falling back to per-object queries: {om_reply}")
      return self._fetch_networks_legacy()

    managed_objects = om_reply.body[0]
    wifi_props = managed_objects.get(self._wifi_device, {}).get(NM_WIRELESS_IFACE)
    if wifi_props is None:
      cloudlog.warning(f"WiFi device {self._wifi_device} not found in managed objects, falling back to per-object queries")
      return self._fetch_networks_legacy()

    self._last_scan = wifi_props.get('LastScan', ('x', 0))[1]
    ap_paths = wifi_props.get('AccessPoints', ('ao', []))[1]
    aps: dict[str, list[AccessPoint]] = {}

    for ap_path in ap_paths:
      ap_props = managed_objects.get(ap_path, {}).get(NM_ACCESS_POINT_IFACE)
      if ap_props is None:
        cloudlog.warning(f"Failed to get AP properties for {ap_path}")
        continue
      self._parse_ap_props(aps, ap_props, ap_path)

    networks = [Network.from_dbus(ssid, ap_list, ssid == self._tethering_ssid) for ssid, ap_list in aps.items()]
    ipv4_address, metered = self._fetch_active_connection_info(managed_objects)
    return networks, ipv4_address, metered

  def _fetch_networks_legacy(self) -> tuple[list[Network], str, MeteredType] | None:
    assert self._wifi_device is not None
    # NOTE: AccessPoints property may exclude hidden APs (use GetAllAccessPoints method if needed)
    wifi_addr = DBusAddress(self._wifi_device, NM, interface=NM_WIRELESS_IFACE)
    wifi_props_reply = self._router_main.send_and_get_reply(Properties(wifi_addr).get_all())
    if wifi_props_reply.header.message_type == MessageType.error:
      cloudlog.warning(f"Failed to get WiFi properties: {wifi_props_reply}")
      return None

    self._last_scan = wifi_props_reply.body[0].get('LastScan', ('x', 0))[1]
    ap_paths = wifi_props_reply.body[0].get('AccessPoints', ('ao', []))[1]
    aps: dict[str, list[AccessPoint]] = {}

    for ap_path in ap_paths:
      ap_addr = DBusAddress(ap_path, NM, interface=NM_ACCESS_POINT_IFACE)
      ap_props = self._router_main.send_and_get_reply(Properties(ap_addr).get_all())

      # some APs have been seen dropping off during iteration
      if ap_props.header.message_type == MessageType.error:
        cloudlog.warning(f"Failed to get AP properties for {ap_path}")
        continue

      self._parse_ap_props(aps, ap_props.body[0], ap_path)

    networks = [Network.from_dbus(ssid, ap_list, ssid == self._tethering_ssid) for ssid, ap_list in aps.items()]
    ipv4_address, metered = self._fetch_active_connection_info()
    return networks, ipv4_address, metered

  def _get_active_wifi_connection_from_managed(self, managed_objects: dict[str, Any]) -> tuple[str | None, dict | None]:
    nm_props = managed_objects.get(NM_PATH, {}).get(NM_IFACE, {})
    for active_conn in nm_props.get('ActiveConnections', ('ao', []))[1]:
      props = managed_objects.get(active_conn, {}).get(NM_ACTIVE_CONNECTION_IFACE)
      if props is None:
        continue

      conn_path = props.get('Connection', ('o', '/'))[1]
      if props.get('Type', ('s', ''))[1] == '802-11-wireless' and conn_path != '/':
        return conn_path, props

    return None, None

  def _fetch_active_connection_info(self, managed_objects: dict[str, Any] | None = None) -> tuple[str, MeteredType]:
    ipv4_address = ""
    metered = MeteredType.UNKNOWN

    if managed_objects is not None:
      conn_path, props = self._get_active_wifi_connection_from_managed(managed_objects)
    else:
      conn_path, props = self._get_active_wifi_connection()

    if conn_path is not None and props is not None:
      # IPv4 address
      ip4config_path = props.get('Ip4Config', ('o', '/'))[1]

      if ip4config_path != "/":
        address_data: list[dict[str, Any]] = []
        if managed_objects is not None:
          ip4_props = managed_objects.get(ip4config_path, {}).get(NM_IP4_CONFIG_IFACE, {})
          address_data = ip4_props.get('AddressData', ('aa{sv}', []))[1]
        else:
          ip4config_addr = DBusAddress(ip4config_path, bus_name=NM, interface=NM_IP4_CONFIG_IFACE)
          ip4_reply = self._router_main.send_and_get_reply(Properties(ip4config_addr).get('AddressData'))
          if ip4_reply.header.message_type != MessageType.error:
            address_data = ip4_reply.body[0][1]

        for entry in address_data:
          if 'address' in entry:
            ipv4_address = entry['address'][1]
            break

      # Metered status
      settings = self._get_connection_settings(conn_path)

      if len(settings) > 0:
        metered_prop = settings.get('connection', {}).get('metered', ('i', 0))[1]

        if metered_prop == MeteredType.YES:
          metered = MeteredType.YES
        elif metered_prop == MeteredType.NO:
          metered = MeteredType.NO

    return ipv4_address, metered

  def _update_active_connection_info(self):
    ipv4_address, metered = self._fetch_active_connection_info()
    with self._scan_lock:
      self._ipv4_address = ipv4_address
      self._current_network_metered = metered

  def __del__(self):
    self.stop()

  def stop(self):
    if not self._exit:
      self._exit = True
      if self._scan_thread.is_alive():
        self._scan_thread.join()
      if self._state_thread.is_alive():
        self._state_thread.join()

      if self._router_main is not None:
        self._router_main.close()
        self._router_main.conn.close()
      if self._conn_monitor is not None:
        self._conn_monitor.close()
