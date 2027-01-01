import json
import secrets
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from openpilot.common.hardware import PC

if TYPE_CHECKING:
  from openpilot.common.params import Params
else:
  try:
    from openpilot.common.params import Params
  except (ImportError, OSError):
    Params = None

SOCKET = Path("/run/networkd/socket")  # networkd is in AGNOS
SOCKET_TIMEOUT = 0. if PC else 10.  # it may still be starting
ANSWER_TIMEOUT = 15.  # it answers each request at once, or after wpa_supplicant's 5 s
SCAN_TIMEOUT = 15.  # networkd scans every 5 s
CONNECT_TIMEOUT = 25.  # networkd gives up after 30 s. If it does earlier, it's not because of that
OUTCOME_TIMEOUT = 60.  # it leaves a network that gives no address after 45 s. Later than this, it won't tell anymore how it went
FORGET_TIMEOUT = 30.  # a restarted networkd needs a few seconds to run wpa_supplicant and scan

TETHERING_PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789"
TETHERING_PASSWORD_LENGTH = 12
_LEGACY_TETHERING_PASSWORD = "swagswagcomma"  # public, and networkd's default

# what networkd sends
NO_STATE = {"ssid": None, "connected": False, "ip": "", "metered": 0, "networks": [], "saved": [], "wrong_password": None,
            "hotspot": False, "hotspot_password": "", "seen": 0}
NO_CONNECTION = {"ssid": None, "connected": False, "ip": "", "hotspot": False}


def generate_tethering_password(length: int = TETHERING_PASSWORD_LENGTH) -> str:
  return "".join(secrets.choice(TETHERING_PASSWORD_ALPHABET) for _ in range(length))


def normalize_ssid(ssid: str) -> str:
  return ssid.replace("’", "'")  # for iPhone hotspots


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


@dataclass(frozen=True)
class Network:
  ssid: str
  strength: int
  security_type: SecurityType
  is_tethering: bool
  is_hidden: bool = False


class ConnectStatus(IntEnum):
  DISCONNECTED = 0
  CONNECTING = 1
  CONNECTED = 2


class WifiError(IntEnum):
  NONE = 0
  WRONG_PASSWORD = 1
  SSID_NOT_FOUND = 2
  TIMEOUT = 3
  CONNECTION_FAILED = 4
  UNAVAILABLE = 5


class ScanState(IntEnum):
  INITIALIZING = 0
  SCANNING = 1
  READY = 2
  UNAVAILABLE = 3


@dataclass(frozen=True)
class WifiState:
  ssid: str | None = None
  status: ConnectStatus = ConnectStatus.DISCONNECTED
  error: WifiError = WifiError.NONE  # why the last network the user picked failed
  error_ssid: str | None = None
  hidden: bool = False


@dataclass
class Forget:
  """A network the user forgot, until it's known how that went"""
  since: float
  request: int  # its number on this connection
  answer_is_enough: bool  # to know. Without wpa_supplicant, networkd shows no saved networks
  send_again: bool = True  # to the next networkd. Once it's answered or joined again, that could delete a new one


def get_security_type(flags: str) -> SecurityType:
  if "PSK" in flags.replace("FT/PSK", ""):  # the driver can't do only 802.11r
    return SecurityType.WPA
  flags = flags.replace("[OWE-TRANS-OPEN]", "")  # an open network, whose encrypted twin has another name
  return SecurityType.UNSUPPORTED if "WPA" in flags or "RSN" in flags or "WEP" in flags or "OWE" in flags else SecurityType.OPEN


def parse_state(data: bytes) -> dict[str, Any]:
  """What networkd sends. ValueError if it's anything else"""
  state = json.loads(data)
  if not isinstance(state, dict) or not NO_STATE.keys() <= state.keys():  # it always sends everything
    raise ValueError("not a state")
  for name, default in NO_STATE.items():
    value = state[name]
    if type(value) is not type(default) and not (name in ("ssid", "wrong_password") and isinstance(value, str)):  # a bool is an int too
      raise ValueError(f"bad {name}")
  MeteredType(state["metered"])
  if not all(isinstance(ssid, str) for ssid in state["saved"]):
    raise ValueError("bad saved")
  for network in state["networks"]:
    if not (isinstance(network, list) and len(network) == 4 and all(isinstance(field, str) for field in network)):
      raise ValueError("bad networks")
    int(network[1])
  return state


def parse_scan_results(results: list[list[str]], tethering_ssid: str | None) -> list[Network]:
  """The strongest access point of each network"""
  networks: dict[str, Network] = {}
  for _, dbm, flags, ssid in sorted(results, key=lambda r: int(r[1])):  # the strongest of a name last
    strength = round((max(-100, min(-40, int(dbm))) + 100) / 60 * 100)  # NetworkManager's scale
    if ssid.strip("\0"):
      networks[ssid] = Network(ssid, strength, get_security_type(flags), False)
  if tethering_ssid is not None:  # a scan doesn't show it
    networks[tethering_ssid] = Network(tethering_ssid, 100, SecurityType.WPA, True)
  return list(networks.values())


class WifiManager:
  """networkd runs Wi-Fi. This sends it what the user wants, and shows the state it sends back"""
  def __init__(self):
    self._active = True  # networkd scans while this is on
    self._ipv4_forward = False

    self._sock: socket.socket | None = None
    self._sent = 0
    self._state: dict[str, Any] = NO_STATE  # what the user just picked is in here at once
    self._networks: list[Network] = []  # an unsorted list of available Networks. a Network can be comprised of multiple APs
    self._forgetting: dict[str, Forget] = {}
    self._last_scan: list[list[str]] | None = None  # of this connection
    self._running = False  # wpa_supplicant, for sure. Without it, networkd shows no saved networks
    self._lost_at = time.monotonic()  # when there was no networkd anymore
    self._active_since = time.monotonic()
    self._got_state = False
    self._seen = 0
    self._unanswered_since: float | None = None
    self._stuck = False  # there's a socket, but no answers

    # What the user wants, until networkd tells how it went
    self._attempt: str | None = None
    self._attempt_start = 0.
    self._connecting_ssid: str | None = None  # what's shown as connecting, and since when
    self._connecting_since = 0.
    self._given_up: tuple[str | None, bool] | None = None  # the ssid and hotspot that took too long. networkd may still show it as connecting
    self._settings: dict[str, Any] = {}
    self._error = WifiError.NONE
    self._error_ssid: str | None = None
    self._hidden_ssids: dict[str, SecurityType] = {}  # the ones entered by name
    self._rotating_password = False
    self._hotspot_waits = False  # for a password that isn't public
    self._hotspot_password_tried = False

    self._tethering_ssid = "weedle"
    if Params is not None:
      dongle_id = Params().get("DongleId")
      if dongle_id:
        self._tethering_ssid += "-" + dongle_id[:4]

    # Callbacks
    self._need_auth: list[Callable[[str], None]] = []
    self._activated: list[Callable[[], None]] = []
    self._forgotten: list[Callable[[str | None], None]] = []
    self._forget_failed: list[Callable[[str], None]] = []
    self._networks_updated: list[Callable[[list[Network]], None]] = []
    self._disconnected: list[Callable[[], None]] = []
    self._settings_updated: list[Callable[[], None]] = []
    self._settings_error: list[Callable[[str], None]] = []

  def add_callbacks(self, need_auth: Callable[[str], None] | None = None,
                    activated: Callable[[], None] | None = None,
                    forgotten: Callable[[str | None], None] | None = None,
                    forget_failed: Callable[[str], None] | None = None,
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
    if forget_failed is not None:
      self._forget_failed.append(forget_failed)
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
    networks = {n.ssid: n for n in self._networks}
    for hidden_ssid, security_type in self._hidden_ssids.items():  # a scan only shows them when they answer to their name
      if hidden_ssid not in networks and self._is_known(hidden_ssid):
        networks[hidden_ssid] = Network(hidden_ssid, 100, security_type, False, is_hidden=True)

    # Sort by connected/connecting, then known, then strength, then alphabetically. This is a pure UI ordering and should not affect underlying state.
    ssid = self.wifi_state.ssid
    return sorted(networks.values(), key=lambda n: (n.ssid != ssid, not self.is_connection_saved(n.ssid), -n.strength, n.ssid.lower()))

  @property
  def wifi_state(self) -> WifiState:
    ssid = self._tethering_ssid if self._state["hotspot"] else self._state["ssid"]
    if ssid is None:
      return WifiState(error=self._error, error_ssid=self._error_ssid)
    return WifiState(ssid, ConnectStatus.CONNECTED if self._state["connected"] else ConnectStatus.CONNECTING,
                     self._error, self._error_ssid, ssid in self._hidden_ssids)

  @property
  def scan_state(self) -> ScanState:
    now = time.monotonic()
    if self._stuck or (self._sock is None and now >= self._lost_at + SOCKET_TIMEOUT):
      return ScanState.UNAVAILABLE
    if self._sock is None or not self._got_state:
      return ScanState.INITIALIZING
    # networkd doesn't tell when a scan found nothing
    return ScanState.READY if self._networks or now > self._active_since + SCAN_TIMEOUT else ScanState.SCANNING

  def get_error_for_ssid(self, ssid: str) -> WifiError:
    return self._error if self._error_ssid == ssid else WifiError.NONE

  def clear_error(self, ssid: str | None = None):
    if ssid is None or self._error_ssid == ssid:
      self._error, self._error_ssid = WifiError.NONE, None

  @property
  def ipv4_address(self) -> str:
    return self._state["ip"]

  @property
  def current_network_metered(self) -> MeteredType:
    return MeteredType(self._state["metered"])

  @property
  def connecting_to_ssid(self) -> str | None:
    wifi_state = self.wifi_state
    return wifi_state.ssid if wifi_state.status == ConnectStatus.CONNECTING else None

  @property
  def connected_ssid(self) -> str | None:
    wifi_state = self.wifi_state
    return wifi_state.ssid if wifi_state.status == ConnectStatus.CONNECTED else None

  @property
  def tethering_ssid(self) -> str:
    return self._tethering_ssid

  @property
  def tethering_password(self) -> str:
    """What networkd has. Empty while that's the public one, the hotspot doesn't turn on with it"""
    password = self._state["hotspot_password"]
    return "" if password == _LEGACY_TETHERING_PASSWORD else password

  def is_tethering_active(self) -> bool:
    return self._state["hotspot"]

  def is_connection_saved(self, ssid: str) -> bool:
    return ssid in self._state["saved"]

  def _is_known(self, ssid: str) -> bool:
    """Not only from a scan"""
    return ssid in (self.wifi_state.ssid, self._error_ssid) or self.is_connection_saved(ssid)

  # *** requests ***

  def _request(self, *request, **state):
    self._state = {**self._state, **state}
    self._send(*request)
    if self._sock is None:  # networkd hangs up when nobody reads for minutes, like under the big screen's keyboard
      self._connect()
      self._send(*request)

  def _send(self, *request):
    self._sent += 1
    if self._unanswered_since is None:
      self._unanswered_since = time.monotonic()
    try:
      if self._sock is not None:
        self._sock.send(json.dumps(request).encode())
    except OSError:
      self._disconnect()

  def set_active(self, active: bool):
    if active and not self._active:
      self._active_since = time.monotonic()
    self._active = active
    self._request("active", active, **({} if active else {"wrong_password": None}))  # no dialog when it's opened hours later

  def set_ipv4_forward(self, enabled: bool):
    self._ipv4_forward = enabled

  def _select(self, ssid: str, *request):
    self.clear_error()
    self._attempt, self._attempt_start = ssid, time.monotonic()
    self._connecting_ssid = self._given_up = None
    self._hotspot_waits = False
    if ssid in self._forgetting:
      self._forgetting[ssid].send_again = False
    self._request(*request, ssid=ssid, connected=False, ip="", hotspot=False, wrong_password="")

  def connect_to_network(self, ssid: str, password: str, hidden: bool = False):
    if ssid in self._forgetting or not self._is_known(ssid):  # start from scratch
      self._hidden_ssids.pop(ssid, None)
    hidden = hidden or ssid in self._hidden_ssids
    if hidden:
      self._hidden_ssids[ssid] = SecurityType.WPA if password else SecurityType.OPEN
    self._select(ssid, "connect", ssid, password, hidden)
    if hidden:
      self._call(self._networks_updated, self.networks)  # show it at once

  def activate_connection(self, ssid: str):
    self._select(ssid, "activate", ssid)

  def forget_connection(self, ssid: str):
    self.clear_error(ssid)
    if self._attempt == ssid:
      self._attempt = None
    self._forgetting.pop(ssid, None)
    self._request("forget", ssid)
    # after that: a new connection sends the ones in here again. If there's one just now, the state is from before it
    self._forgetting[ssid] = Forget(time.monotonic(), self._sent, self._got_state and (self._running or self.is_connection_saved(ssid)))

  def set_tethering_active(self, active: bool):
    self._attempt = self._connecting_ssid = self._given_up = None
    self._settings["tethering_active"] = active
    self._hotspot_waits, self._hotspot_password_tried = active, False
    state = {**NO_CONNECTION, "hotspot": active}
    if not active:
      self._request("hotspot", False, self._tethering_ssid, self._ipv4_forward, **state)
      return
    password = self._state["hotspot_password"]
    self._state = {**self._state, **state}
    if self._got_state and self._unanswered_since is None:  # or the next state tells which password it is
      self._start_hotspot(password)

  def _start_hotspot(self, password: str) -> bool:
    """Turns it on, but never with networkd's public password. False if that one can't be replaced"""
    if password in ("", _LEGACY_TETHERING_PASSWORD):
      if self._hotspot_password_tried:
        self._hotspot_waits = False
        return False
      self._hotspot_password_tried = self._rotating_password = True
      self._request("hotspot_password", self._tethering_ssid, generate_tethering_password())
    else:
      self._send("hotspot", True, self._tethering_ssid, self._ipv4_forward)
      self._hotspot_waits = self._sock is None  # a new networkd may have another password, see its first state
    return True

  def set_tethering_password(self, password: str):
    if password == _LEGACY_TETHERING_PASSWORD:  # networkd would restart the hotspot with it at once
      self._call(self._settings_error, "tethering_password")
      self._call(self._settings_updated)
      return
    self._settings["tethering_password"] = password
    self._request("hotspot_password", self._tethering_ssid, password)

  def set_current_network_metered(self, metered: MeteredType):
    self._settings["network_metered"] = int(metered)
    self._request("metered", self._state["ssid"], int(metered))

  # *** networkd's state ***

  def _connect(self):
    if not SOCKET.exists():  # like on a PC
      return
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_NONBLOCK)
    try:
      sock.connect(str(SOCKET))
    except OSError:  # it isn't up yet
      sock.close()
      return
    self._sock, self._sent, self._seen, self._unanswered_since = sock, 0, 0, None
    self._send("active", self._active)
    # The last networkd may not have got to these. A new one tries to delete them at once, but shows no saved networks
    # until wpa_supplicant runs. Only then it's known if that worked
    self._last_scan = None
    for ssid, forget in self._forgetting.items():
      forget.answer_is_enough = False
      if forget.send_again and time.monotonic() <= forget.since + FORGET_TIMEOUT:
        self._send("forget", ssid)
        forget.request = self._sent

  def _check_answers(self, state: dict[str, Any]):
    for forget in self._forgetting.values():
      if state["seen"] >= forget.request:
        forget.send_again = False

  def _read_answers(self, sock: socket.socket):
    """The ones that are still waiting when the connection ends, so nothing is asked again that was already done"""
    for _ in range(2):  # a reset comes before them
      try:
        while data := sock.recv(1 << 20):
          try:
            self._check_answers(parse_state(data))
          except ValueError:
            pass
        return
      except ConnectionResetError:
        pass
      except OSError:
        return

  def _disconnect(self):
    if self._sock is not None:
      self._read_answers(self._sock)
      self._sock.close()
      self._sock = None
      self._unanswered_since = None
      if self._got_state:  # or it never worked
        self._lost_at = time.monotonic()
      self._got_state = False

  def process_callbacks(self):
    # Call from UI thread to follow networkd and run any pending callbacks
    if self._sock is None:
      self._connect()
    latest: dict[str, Any] | None = None
    try:
      while self._sock is not None:
        if not (data := self._sock.recv(1 << 20)):
          raise ConnectionResetError
        state = parse_state(data)
        if state["connected"] or (state["ssid"], state["hotspot"]) != self._given_up:
          self._given_up = None
        scanned = self._last_scan is not None and state["networks"] != self._last_scan
        self._running = scanned or bool(state["saved"]) or state["ssid"] is not None or state["hotspot"]
        self._last_scan = state["networks"]
        self._check_answers(state)
        if state["seen"] == self._sent:  # or it's from before our last request
          latest, self._unanswered_since = state, None
        elif state["seen"] > self._seen:  # it's getting there
          self._unanswered_since = time.monotonic()
        self._seen = state["seen"]
    except BlockingIOError:
      pass
    except (OSError, ValueError):  # ValueError: it isn't a state. The next connection gets a whole one
      self._disconnect()
    if self._unanswered_since is not None and time.monotonic() > self._unanswered_since + ANSWER_TIMEOUT:
      self._disconnect()
      self._stuck = True  # until it answers
    if latest is not None:
      self._stuck, self._got_state = False, self._sock is not None
      if self._hotspot_waits and self._start_hotspot(latest["hotspot_password"]):
        return  # the next state tells how it went
      self._update(latest if self._given_up is None else {**latest, **NO_CONNECTION})
    elif self._sock is None or self._stuck:
      gave_up = self.scan_state == ScanState.UNAVAILABLE and (self._attempt is not None or self._settings or self._forgetting)
      if self._state["ssid"] is not None or self._state["hotspot"] or gave_up:
        self._update({**self._state, **NO_CONNECTION}, lost=True)
    self._check_connecting()
    if self._sock is not None and self._unanswered_since is None:
      self._check_forgetting(lost=False)  # some may have taken too long

  def _check_connecting(self):
    """networkd always tells how it went, unless it hangs. Don't show it as connecting forever then"""
    ssid, now = self.connecting_to_ssid, time.monotonic()
    if ssid is None or ssid != self._connecting_ssid:
      self._connecting_ssid, self._connecting_since = ssid, now
    elif now > self._connecting_since + OUTCOME_TIMEOUT and self._unanswered_since is None:  # or an answer is on its way
      self._connecting_ssid = None
      self._given_up = self._state["ssid"], self._state["hotspot"]  # until it joins, tries another one, or the user picks one
      self._update({**self._state, **NO_CONNECTION})

  def _update(self, state: dict[str, Any], lost: bool = False):
    prev, prev_wrong, prev_hotspot = self.wifi_state, self._state["wrong_password"], self._state["hotspot"]
    self._state = state
    self._networks = parse_scan_results(state["networks"], state["ssid"] if state["hotspot"] else None)
    done = not lost or self.scan_state == ScanState.UNAVAILABLE  # without networkd, wait for it a bit
    if done:
      self._check_attempt(lost)
    wifi_state = self.wifi_state

    self._call(self._networks_updated, self.networks)
    if state["wrong_password"] and prev_wrong == "":  # not from before we were started
      self._call(self._need_auth, state["wrong_password"])
    # also if it's what the user wanted, or if it's trying another one by now
    if wifi_state.status == ConnectStatus.DISCONNECTED or (wifi_state.status == ConnectStatus.CONNECTING and wifi_state.ssid != prev.ssid):
      self._call(self._disconnected)
    elif wifi_state.status == ConnectStatus.CONNECTED and (wifi_state.ssid, wifi_state.status) != (prev.ssid, prev.status):
      self._call(self._activated)
    if done:
      self._check_forgetting(lost)
      self._check_settings(lost, hotspot_failed=prev_hotspot and not state["hotspot"])
    if not lost:
      self._replace_legacy_password()

  def _check_forgetting(self, lost: bool):
    forgetting, self._forgetting = self._forgetting, {}
    for ssid, forget in forgetting.items():
      known = forget.answer_is_enough or self._running  # or it may still be on the disk, and come back
      if lost or self.is_connection_saved(ssid) or (not known and time.monotonic() > forget.since + FORGET_TIMEOUT):
        self._call(self._forget_failed, ssid)
      elif not known:
        self._forgetting.setdefault(ssid, forget)
      else:
        if self._attempt != ssid:  # the user isn't already joining it again
          self._hidden_ssids.pop(ssid, None)
        self._call(self._forgotten, ssid)

  def _check_attempt(self, lost: bool):
    state = self._state
    if state["connected"]:
      self.clear_error(state["ssid"])
    if (ssid := self._attempt) is None or (state["ssid"] == ssid and not state["connected"]):
      return  # it's still trying
    self._attempt = None
    if state["ssid"] == ssid:
      return
    if lost:
      error = WifiError.UNAVAILABLE
    elif state["wrong_password"] == ssid:
      error = WifiError.WRONG_PASSWORD
    elif time.monotonic() < self._attempt_start + CONNECT_TIMEOUT:
      error = WifiError.CONNECTION_FAILED
    else:
      error = WifiError.TIMEOUT if any(n.ssid == ssid for n in self._networks) else WifiError.SSID_NOT_FOUND
    self._error, self._error_ssid = error, ssid

  def _check_settings(self, lost: bool, hotspot_failed: bool):
    settings, self._settings = self._settings, {}
    self._hotspot_waits = False
    if hotspot_failed and not lost:  # also later, when it didn't start
      settings.setdefault("tethering_active", True)
    keys = {"tethering_active": "hotspot", "tethering_password": "hotspot_password", "network_metered": "metered"}
    for name, value in settings.items():
      if lost or self._state[keys[name]] != value:
        self._call(self._settings_error, name)
    if settings:
      self._call(self._settings_updated)

  def _replace_legacy_password(self):
    if self._state["hotspot_password"] != _LEGACY_TETHERING_PASSWORD:
      self._rotating_password = False
    elif Params is None:
      return
    elif not self._rotating_password:  # only once if it can't be written, and again when the hotspot is turned on
      self._rotating_password = True
      self._request("hotspot_password", self._tethering_ssid, generate_tethering_password())
    elif self._state["hotspot"]:  # it was on before, and anyone can join it
      self._send("hotspot", False, self._tethering_ssid, self._ipv4_forward)

  def _call(self, callbacks: list[Callable], *args):
    for cb in callbacks:
      cb(*args)
