"""Tests for WifiManager ObjectManager scan batching and async LastScan dispatch."""
from collections import deque
from contextlib import contextmanager
import queue
import threading
from types import SimpleNamespace
from typing import Any, cast

from jeepney import DBusAddress
from jeepney.low_level import MessageType

from openpilot.common.test import Mocker, OpenpilotTestCase
from openpilot.system.ui.lib.networkmanager import (
  NM,
  NM_ACCESS_POINT_IFACE,
  NM_ACTIVE_CONNECTION_IFACE,
  NM_CONNECTION_IFACE,
  NM_IFACE,
  NM_IP4_CONFIG_IFACE,
  NM_OBJECT_MANAGER_IFACE,
  NM_OBJECT_MANAGER_PATH,
  NM_PATH,
  NM_PROPERTIES_IFACE,
  NM_WIRELESS_IFACE,
  NMDeviceState,
  NMDeviceStateReason,
)
from openpilot.system.ui.lib.wifi_manager import (
  ConnectStatus,
  MeteredType,
  ScanState,
  WifiManager,
  WifiState,
)

WIFI_DEV = '/org/freedesktop/NetworkManager/Devices/2'
OTHER_WIFI_DEV = '/org/freedesktop/NetworkManager/Devices/9'
ACTIVE_CELL_CONN = '/org/freedesktop/NetworkManager/ActiveConnection/0'
ACTIVE_WIFI_CONN = '/org/freedesktop/NetworkManager/ActiveConnection/1'
SETTINGS_CONN = '/org/freedesktop/NetworkManager/Settings/1'
IP4_CONFIG = '/org/freedesktop/NetworkManager/IP4Config/1'


def _ok_reply(*body):
  return SimpleNamespace(
    header=SimpleNamespace(message_type=MessageType.method_return),
    body=body,
  )


def _err_reply(msg="dbus error"):
  return SimpleNamespace(
    header=SimpleNamespace(message_type=MessageType.error),
    body=(msg,),
  )


def _ap_props(ssid: str, strength: int, bssid: str = "AA:BB:CC:DD:EE:FF",
              flags: int = 0x1, wpa_flags: int = 0x100, rsn_flags: int = 0x100) -> dict:
  return {
    'Ssid': ('ay', ssid.encode("utf-8")),
    'HwAddress': ('s', bssid),
    'Strength': ('y', strength),
    'Flags': ('u', flags),
    'WpaFlags': ('u', wpa_flags),
    'RsnFlags': ('u', rsn_flags),
  }


class FakeNMRouter:
  """In-memory NetworkManager D-Bus stub supporting ObjectManager and legacy Properties calls."""

  def __init__(self, managed_objects: dict, metered: MeteredType = MeteredType.NO,
               fail_object_manager: bool = False, on_call=None):
    self.managed_objects = managed_objects
    self.metered = metered
    self.fail_object_manager = fail_object_manager
    self.on_call = on_call
    self.calls: list[tuple[str | None, str | None, str | None]] = []

  def send_and_get_reply(self, msg):
    fields = msg.header.fields
    path = fields.get(1)
    iface = fields.get(2)
    member = fields.get(3)
    self.calls.append((path, iface, member))

    if self.on_call is not None:
      self.on_call(path, iface, member)

    if iface == NM_OBJECT_MANAGER_IFACE and member == 'GetManagedObjects':
      if self.fail_object_manager or path != NM_OBJECT_MANAGER_PATH:
        return _err_reply("ObjectManager unavailable")
      return _ok_reply(self.managed_objects)

    if iface == NM_PROPERTIES_IFACE and member == 'GetAll':
      target_iface = msg.body[0]
      props = self.managed_objects.get(path, {}).get(target_iface)
      if props is None:
        return _err_reply(f"Missing {path} {target_iface}")
      return _ok_reply(props)

    if iface == NM_PROPERTIES_IFACE and member == 'Get':
      target_iface, prop_name = msg.body
      props = self.managed_objects.get(path, {}).get(target_iface, {})
      if prop_name not in props:
        return _err_reply(f"Missing property {prop_name} on {path}")
      return _ok_reply(props[prop_name])

    if iface == NM_CONNECTION_IFACE and member == 'GetSettings':
      return _ok_reply({'connection': {'metered': ('i', int(self.metered))}})

    return _err_reply(f"Unhandled call: {path} {iface}.{member}")


def _make_wm(router: FakeNMRouter, connections: dict[str, str] | None = None,
             wifi_state: WifiState | None = None) -> WifiManager:
  wm = WifiManager.__new__(WifiManager)
  wm._exit = True  # prevent stop() in __del__ from touching threads/sockets
  wm._active = True
  wm._wifi_device = WIFI_DEV
  wm._router_main = cast(Any, router)
  wm._conn_monitor = cast(Any, None)
  wm._nm = DBusAddress(NM_PATH, bus_name=NM, interface=NM_IFACE)
  wm._networks = []
  wm._connections = dict(connections or {})
  wm._hidden_ssids = {}
  wm._wifi_state = wifi_state or WifiState()
  wm._scan_state = ScanState.INITIALIZING
  wm._user_epoch = 0
  wm._ipv4_address = ""
  wm._current_network_metered = MeteredType.UNKNOWN
  wm._tethering_ssid = "weedle-1234"
  wm._callback_queue = []
  wm._need_auth = []
  wm._activated = []
  wm._forgotten = []
  wm._networks_updated = []
  wm._disconnected = []
  wm._settings_updated = []
  wm._scan_lock = threading.Lock()
  wm._scan_pending = False
  wm._requests = queue.Queue()
  return wm


def _build_snapshot(num_aps: int = 5, connected: bool = True, ipv4: str = "192.168.1.42") -> dict:
  ap_paths = [f'/org/freedesktop/NetworkManager/AccessPoint/{i}' for i in range(num_aps)]
  objects: dict = {
    NM_PATH: {
      NM_IFACE: {
        'ActiveConnections': ('ao', [ACTIVE_CELL_CONN, ACTIVE_WIFI_CONN] if connected else []),
      },
    },
    WIFI_DEV: {
      NM_WIRELESS_IFACE: {
        'AccessPoints': ('ao', ap_paths),
      },
    },
  }
  for i, path in enumerate(ap_paths):
    objects[path] = {
      NM_ACCESS_POINT_IFACE: _ap_props(
        ssid=f'OfficeNet-{i:03d}',
        strength=20 + (i % 80),
        bssid=f'AA:BB:CC:DD:{i // 256:02X}:{i % 256:02X}',
      ),
    }

  if connected:
    objects[ACTIVE_CELL_CONN] = {
      NM_ACTIVE_CONNECTION_IFACE: {
        'Type': ('s', 'gsm'),
        'Connection': ('o', '/org/freedesktop/NetworkManager/Settings/99'),
        'Ip4Config': ('o', '/'),
      },
    }
    objects[ACTIVE_WIFI_CONN] = {
      NM_ACTIVE_CONNECTION_IFACE: {
        'Type': ('s', '802-11-wireless'),
        'Connection': ('o', SETTINGS_CONN),
        'Ip4Config': ('o', IP4_CONFIG),
      },
    }
    objects[IP4_CONFIG] = {
      NM_IP4_CONFIG_IFACE: {
        'AddressData': ('aa{sv}', [{'address': ('s', ipv4), 'prefix': ('u', 24)}]),
      },
    }

  return objects


class TestObjectManagerParityAndFallback(OpenpilotTestCase):
  def test_object_manager_matches_legacy_path_and_filters_other_devices(self, mocker: Mocker):
    """GetManagedObjects produces the exact same networks, IPv4, and MeteredType as legacy."""
    ap_home_weak = '/org/freedesktop/NetworkManager/AccessPoint/1'
    ap_home_strong = '/org/freedesktop/NetworkManager/AccessPoint/2'
    ap_saved = '/org/freedesktop/NetworkManager/AccessPoint/3'
    ap_open = '/org/freedesktop/NetworkManager/AccessPoint/4'
    ap_tether = '/org/freedesktop/NetworkManager/AccessPoint/5'
    ap_hidden = '/org/freedesktop/NetworkManager/AccessPoint/6'
    ap_missing = '/org/freedesktop/NetworkManager/AccessPoint/7'
    ap_malformed = '/org/freedesktop/NetworkManager/AccessPoint/8'
    ap_other_dev = '/org/freedesktop/NetworkManager/AccessPoint/99'

    snapshot = {
      NM_PATH: {
        NM_IFACE: {
          'ActiveConnections': ('ao', [ACTIVE_CELL_CONN, ACTIVE_WIFI_CONN]),
        },
      },
      WIFI_DEV: {
        NM_WIRELESS_IFACE: {
          'AccessPoints': ('ao', [
            ap_home_weak, ap_home_strong, ap_saved, ap_open,
            ap_tether, ap_hidden, ap_missing, ap_malformed,
          ]),
        },
      },
      OTHER_WIFI_DEV: {
        NM_WIRELESS_IFACE: {
          'AccessPoints': ('ao', [ap_other_dev]),
        },
      },
      ap_home_weak: {NM_ACCESS_POINT_IFACE: _ap_props('HomeNet', 30)},
      ap_home_strong: {NM_ACCESS_POINT_IFACE: _ap_props('HomeNet', 85)},
      ap_saved: {NM_ACCESS_POINT_IFACE: _ap_props('SavedNet', 60)},
      ap_open: {NM_ACCESS_POINT_IFACE: _ap_props('CafeOpen', 95, flags=0x0, wpa_flags=0x0, rsn_flags=0x0)},
      ap_tether: {NM_ACCESS_POINT_IFACE: _ap_props('weedle-1234', 40)},
      ap_hidden: {NM_ACCESS_POINT_IFACE: _ap_props('', 75)},
      # ap_missing intentionally absent from managed objects
      ap_malformed: {NM_ACCESS_POINT_IFACE: {'Ssid': ('ay', b'BrokenAP')}},  # missing HwAddress/Strength/Flags
      ap_other_dev: {NM_ACCESS_POINT_IFACE: _ap_props('OtherDeviceAP', 100)},
      ACTIVE_CELL_CONN: {
        NM_ACTIVE_CONNECTION_IFACE: {
          'Type': ('s', 'gsm'),
          'Connection': ('o', '/org/freedesktop/NetworkManager/Settings/99'),
          'Ip4Config': ('o', '/'),
        },
      },
      ACTIVE_WIFI_CONN: {
        NM_ACTIVE_CONNECTION_IFACE: {
          'Type': ('s', '802-11-wireless'),
          'Connection': ('o', SETTINGS_CONN),
          'Ip4Config': ('o', IP4_CONFIG),
        },
      },
      IP4_CONFIG: {
        NM_IP4_CONFIG_IFACE: {
          'AddressData': ('aa{sv}', [{'address': ('s', '10.0.0.55'), 'prefix': ('u', 24)}]),
        },
      },
    }

    conns = {'HomeNet': SETTINGS_CONN, 'SavedNet': '/org/freedesktop/NetworkManager/Settings/2'}
    state = WifiState(ssid='HomeNet', status=ConnectStatus.CONNECTED)

    om_router = FakeNMRouter(snapshot, metered=MeteredType.YES, fail_object_manager=False)
    wm_om = _make_wm(om_router, connections=conns, wifi_state=state)
    om_cb = mocker.MagicMock()
    wm_om.add_callbacks(networks_updated=om_cb)
    wm_om._update_networks(block=True)

    legacy_router = FakeNMRouter(snapshot, metered=MeteredType.YES, fail_object_manager=True)
    wm_legacy = _make_wm(legacy_router, connections=conns, wifi_state=state)
    legacy_cb = mocker.MagicMock()
    wm_legacy.add_callbacks(networks_updated=legacy_cb)
    wm_legacy._update_networks(block=True)

    assert wm_om.networks == wm_legacy.networks
    assert [n.ssid for n in wm_om.networks] == ['HomeNet', 'SavedNet', 'weedle-1234', 'CafeOpen']
    assert wm_om.networks[0].strength == 85  # strongest AP selected for HomeNet
    assert wm_om.networks[2].is_tethering is True
    assert wm_om.networks[2].strength == 100
    assert 'OtherDeviceAP' not in [n.ssid for n in wm_om.networks]
    assert wm_om.ipv4_address == '10.0.0.55' == wm_legacy.ipv4_address
    assert wm_om.current_network_metered == MeteredType.YES == wm_legacy.current_network_metered

    wm_om.process_callbacks()
    wm_legacy.process_callbacks()
    om_cb.assert_called_once_with(wm_om.networks)
    legacy_cb.assert_called_once_with(wm_legacy.networks)

  def test_fallback_on_object_manager_error_logs_warning(self, mocker: Mocker):
    """D-Bus error from GetManagedObjects logs warning and falls back to per-object Properties.GetAll."""
    snapshot = _build_snapshot(num_aps=3, connected=True, ipv4="192.168.50.10")
    router = FakeNMRouter(snapshot, metered=MeteredType.NO, fail_object_manager=True)
    wm = _make_wm(router)
    warn_spy = mocker.patch('openpilot.system.ui.lib.wifi_manager.cloudlog.warning')

    wm._update_networks(block=True)

    assert len(wm.networks) == 3
    assert wm.ipv4_address == "192.168.50.10"
    assert wm.current_network_metered == MeteredType.NO
    assert any("falling back" in str(c) for c in warn_spy.call_args_list)
    # First call tried GetManagedObjects, subsequent calls used Properties.GetAll
    assert router.calls[0] == (NM_OBJECT_MANAGER_PATH, NM_OBJECT_MANAGER_IFACE, 'GetManagedObjects')
    assert any(iface == NM_PROPERTIES_IFACE and member == 'GetAll' for _, iface, member in router.calls[1:])


class TestRpcBudgetRegression(OpenpilotTestCase):
  def test_connected_100_aps_at_most_2_dbus_rpcs(self):
    """Regression guard: connected refresh with 100 APs must issue at most 2 D-Bus RPCs."""
    snapshot = _build_snapshot(num_aps=100, connected=True)
    router = FakeNMRouter(snapshot, metered=MeteredType.NO)
    wm = _make_wm(router)

    wm._update_networks(block=True)

    assert len(wm.networks) == 100
    assert wm.ipv4_address == "192.168.1.42"
    assert wm.current_network_metered == MeteredType.NO
    assert len(router.calls) <= 2
    assert router.calls == [
      (NM_OBJECT_MANAGER_PATH, NM_OBJECT_MANAGER_IFACE, 'GetManagedObjects'),
      (SETTINGS_CONN, NM_CONNECTION_IFACE, 'GetSettings'),
    ]

  def test_disconnected_100_aps_single_dbus_rpc(self):
    """Regression guard: disconnected refresh with 100 APs must issue exactly 1 D-Bus RPC."""
    snapshot = _build_snapshot(num_aps=100, connected=False)
    router = FakeNMRouter(snapshot)
    wm = _make_wm(router)

    wm._update_networks(block=True)

    assert len(wm.networks) == 100
    assert wm.ipv4_address == ""
    assert wm.current_network_metered == MeteredType.UNKNOWN
    assert router.calls == [
      (NM_OBJECT_MANAGER_PATH, NM_OBJECT_MANAGER_IFACE, 'GetManagedObjects'),
    ]


class TestLockScopeAndStandaloneConnectionInfo(OpenpilotTestCase):
  def test_scan_lock_not_held_during_dbus_io(self):
    """_scan_lock must not be held while blocking D-Bus calls execute."""
    snapshot = _build_snapshot(num_aps=10, connected=True)
    lock_free_during_calls: list[bool] = []
    wm_holder: list[WifiManager] = []

    def check_lock(_path, _iface, _member):
      acquired = wm_holder[0]._scan_lock.acquire(blocking=False)
      lock_free_during_calls.append(acquired)
      if acquired:
        wm_holder[0]._scan_lock.release()

    router = FakeNMRouter(snapshot, on_call=check_lock)
    wm = _make_wm(router)
    wm_holder.append(wm)

    wm._update_networks(block=True)

    assert len(lock_free_during_calls) == 2
    assert all(lock_free_during_calls)

  def test_standalone_update_active_connection_info(self):
    """_update_active_connection_info() remains usable standalone (e.g. from ACTIVATED)."""
    snapshot = _build_snapshot(num_aps=2, connected=True, ipv4="172.16.0.8")
    lock_free_during_calls: list[bool] = []
    wm_holder: list[WifiManager] = []

    def check_lock(_path, _iface, _member):
      acquired = wm_holder[0]._scan_lock.acquire(blocking=False)
      lock_free_during_calls.append(acquired)
      if acquired:
        wm_holder[0]._scan_lock.release()

    router = FakeNMRouter(snapshot, metered=MeteredType.YES, on_call=check_lock)
    wm = _make_wm(router)
    wm_holder.append(wm)

    wm._update_active_connection_info()

    assert wm.ipv4_address == "172.16.0.8"
    assert wm.current_network_metered == MeteredType.YES
    assert len(lock_free_during_calls) > 0
    assert all(lock_free_during_calls)


class TestAsyncLastScanAndCoalescing(OpenpilotTestCase):
  def test_monitor_state_last_scan_does_not_block_state_changed(self, mocker: Mocker):
    """LastScan in _monitor_state() dispatches asynchronously so StateChanged drains immediately."""
    dbus_started = threading.Event()
    release_dbus = threading.Event()
    state_changed_processed = threading.Event()

    def slow_dbus(_path, _iface, _member):
      dbus_started.set()
      release_dbus.wait(timeout=5)

    snapshot = _build_snapshot(num_aps=5, connected=False)
    router = FakeNMRouter(snapshot, on_call=slow_dbus)
    wm = _make_wm(router)
    wm._exit = False

    # Prepare fake monitor queues: props_q has two LastScan signals, state_q has one StateChanged
    state_q: deque = deque()
    new_conn_q: deque = deque()
    removed_conn_q: deque = deque()
    props_q: deque = deque()
    queues = [state_q, new_conn_q, removed_conn_q, props_q]
    q_idx = 0

    class FakeConnMonitor:
      def send_and_get_reply(self, _msg):
        return _ok_reply()

      @contextmanager
      def filter(self, _rule, bufsize=10):
        nonlocal q_idx
        q = queues[q_idx]
        q_idx += 1
        yield q

      def recv_messages(self, timeout=1):
        # Deliver two overlapping LastScan signals and a StateChanged signal in the same batch
        props_q.append(SimpleNamespace(body=(NM_WIRELESS_IFACE, {'LastScan': ('x', 100)}, [])))
        props_q.append(SimpleNamespace(body=(NM_WIRELESS_IFACE, {'LastScan': ('x', 101)}, [])))
        state_q.append(SimpleNamespace(body=(NMDeviceState.DISCONNECTED, NMDeviceState.ACTIVATED, NMDeviceStateReason.USER_REQUESTED)))
        wm._exit = True  # exit after processing this batch

    wm._conn_monitor = cast(Any, FakeConnMonitor())
    wm._wifi_state = WifiState(ssid="OfficeNet-000", status=ConnectStatus.CONNECTED)

    orig_handle = wm._handle_state_change

    def spy_handle(new_state: int, prev_state: int, change_reason: int) -> None:
      orig_handle(new_state, prev_state, change_reason)
      state_changed_processed.set()

    mocker.patch.object(wm, '_handle_state_change', side_effect=spy_handle)

    # Run _monitor_state() — must return immediately without blocking on slow_dbus
    wm._monitor_state()

    assert state_changed_processed.is_set()
    assert wm.wifi_state == WifiState(ssid=None, status=ConnectStatus.DISCONNECTED)
    assert not dbus_started.is_set()  # D-Bus refresh was NOT executed synchronously on monitor thread
    # Two overlapping LastScan signals coalesced into a single queued refresh
    assert wm._requests.qsize() == 1

    # Now drain the queued refresh on a worker thread and release D-Bus
    worker_fn = wm._requests.get_nowait()
    t = threading.Thread(target=worker_fn)
    t.start()
    assert dbus_started.wait(timeout=2)
    release_dbus.set()
    t.join(timeout=2)
    assert not t.is_alive()
    assert len(wm.networks) == 5

  def test_coalesce_overlapping_set_active_and_last_scan(self):
    """Overlapping set_active(True) and _update_networks(block=False) queue only one refresh."""
    snapshot = _build_snapshot(num_aps=3, connected=False)
    router = FakeNMRouter(snapshot)
    wm = _make_wm(router)

    wm._update_networks(block=False)
    wm._update_networks(block=False)
    wm._update_networks(block=False)

    assert wm._requests.qsize() == 1

    # Drain the single queued task
    wm._requests.get_nowait()()
    assert len(router.calls) == 1
    assert wm._requests.empty()

    # Subsequent refresh after completion can enqueue again
    wm._update_networks(block=False)
    assert wm._requests.qsize() == 1

  def test_last_scan_during_inflight_refresh_queues_one_followup(self):
    """A LastScan arriving mid-refresh queues exactly one follow-up refresh; extra ones coalesce."""
    in_dbus = threading.Event()
    release_first = threading.Event()
    call_num = 0

    def on_call(_path, _iface, _member):
      nonlocal call_num
      call_num += 1
      if call_num == 1:
        in_dbus.set()
        release_first.wait(timeout=5)

    snapshot = _build_snapshot(num_aps=2, connected=False)
    router = FakeNMRouter(snapshot, on_call=on_call)
    wm = _make_wm(router)

    wm._update_networks(block=False)
    first_worker = wm._requests.get_nowait()
    t = threading.Thread(target=first_worker)
    t.start()
    assert in_dbus.wait(timeout=2)

    # While first refresh is in flight, multiple LastScan events arrive
    wm._update_networks(block=False)
    wm._update_networks(block=False)
    assert wm._requests.qsize() == 1

    release_first.set()
    t.join(timeout=2)

    # Run the single coalesced follow-up
    wm._requests.get_nowait()()
    assert wm._requests.empty()
    assert len(router.calls) == 2

  def test_inactive_clears_pending_flag_without_dbus_call(self):
    """If set_active(False) runs before a queued refresh executes, no D-Bus call is made and future refreshes still work."""
    snapshot = _build_snapshot(num_aps=2, connected=False)
    router = FakeNMRouter(snapshot)
    wm = _make_wm(router)

    wm._update_networks(block=False)
    assert wm._requests.qsize() == 1

    wm.set_active(False)
    wm._requests.get_nowait()()
    assert len(router.calls) == 0

    # Re-activating should successfully enqueue a new refresh
    wm._active = True
    wm._update_networks(block=False)
    assert wm._requests.qsize() == 1
