"""A networkd for WifiManager's tests: it records the requests, and sends the states a test gives it"""
import json
from types import SimpleNamespace
from typing import Any
from unittest import mock

from openpilot.common.test import OpenpilotTestCase
from openpilot.system.ui.lib import wifi_manager as wm

DONGLE_ID = "1234567890abcdef"
TETHERING_SSID = "weedle-1234"


def ap(ssid: str, dbm: int = -50, flags: str = "[WPA2-PSK-CCMP][ESS]", bssid: str = "00:00:00:00:00:01") -> list[str]:
  return [bssid, str(dbm), flags, ssid]


class FakeNetworkd:
  def __init__(self):
    self.up = True
    self.requests: list[list[Any]] = []
    self.state: dict[str, Any] = {**wm.NO_STATE, "wrong_password": "", "hotspot_password": "a custom one"}
    self.socket: FakeSocket | None = None

  def hang_up(self):
    if self.socket is not None:
      self.socket.hung_up = True
      self.socket = None

  def publish(self, *, seen: int | None = None, **changes):
    self.state.update(changes)
    assert self.socket is not None, "nobody is listening"
    self.socket.states.append(json.dumps({**self.state, "seen": self.socket.seen if seen is None else seen}).encode())


class FakeSocket:
  def __init__(self, networkd: FakeNetworkd):
    self.networkd = networkd
    self.states: list[bytes] = []
    self.seen = 0
    self.hung_up = False

  def connect(self, _path: str):
    if not self.networkd.up:
      raise ConnectionRefusedError
    self.networkd.socket = self

  def send(self, data: bytes):
    if self.hung_up:
      raise BrokenPipeError
    self.seen += 1
    self.networkd.requests.append(json.loads(data))

  def recv(self, _size: int) -> bytes:
    if self.states:
      return self.states.pop(0)
    if self.hung_up:
      return b""
    raise BlockingIOError

  def close(self):
    pass


class NetworkdTestCase(OpenpilotTestCase):
  def setup_method(self):
    self.now = 1000.
    self.networkd = FakeNetworkd()
    self.socket_path = mock.Mock(**{"exists.return_value": True})
    fake_socket = SimpleNamespace(AF_UNIX=1, SOCK_SEQPACKET=5, SOCK_NONBLOCK=2048, socket=lambda *_: FakeSocket(self.networkd))
    for name, value in {
      "socket": fake_socket,
      "time": SimpleNamespace(monotonic=lambda: self.now),
      "SOCKET": self.socket_path,
      "SOCKET_TIMEOUT": 10.,
      "Params": lambda: SimpleNamespace(get=lambda _key: DONGLE_ID),
    }.items():
      self.enterContext(mock.patch.object(wm, name, value))

    self.events: list[tuple] = []  # the callbacks, but networks_updated
    self.shown: list[list[wm.Network]] = []
    self.manager = self.make_manager()

  def make_manager(self) -> wm.WifiManager:
    def record(name):
      return lambda *args: self.events.append((name, *args))

    manager = wm.WifiManager()
    manager.add_callbacks(need_auth=record("need_auth"), activated=record("activated"), forgotten=record("forgotten"), forget_failed=record("forget_failed"),
                          networks_updated=self.shown.append, disconnected=record("disconnected"),
                          settings_updated=record("settings_updated"), settings_error=record("settings_error"))
    return manager

  def start(self, **state):
    """networkd's first state, with the callbacks it makes dropped"""
    self.manager.process_callbacks()
    self.publish(**state)
    self.events.clear()
    self.networkd.requests.clear()

  def publish(self, **state):
    self.networkd.publish(**state)
    self.manager.process_callbacks()

  def connected(self, ssid: str, **state):
    self.publish(ssid=ssid, connected=True, ip="192.168.1.2", **state)

  def failed(self, **state):
    self.publish(ssid=None, connected=False, ip="", **state)
