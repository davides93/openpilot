"""Tests for per-device cryptographic Wi-Fi tethering password generation and legacy migration."""
from types import SimpleNamespace
from typing import Any, cast
import unittest

from jeepney.low_level import MessageType

import openpilot.system.ui.lib.wifi_manager as wm
from openpilot.system.ui.lib.networkmanager import NM_CONNECTION_IFACE, NM_SETTINGS_IFACE
from openpilot.system.ui.lib.wifi_manager import (
  TETHERING_PASSWORD_ALPHABET,
  TETHERING_PASSWORD_LENGTH,
  WifiManager,
  WifiState,
  generate_tethering_password,
)

TETHERING_CONN_PATH = '/org/freedesktop/NetworkManager/Settings/42'
LEGACY_PASSWORD = "swagswagcomma"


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


class CapturingRouter:
  """Minimal D-Bus router stub that records outgoing messages and returns configurable replies."""

  def __init__(self, reply_fn=None):
    self.messages = []
    self._reply_fn = reply_fn

  def send_and_get_reply(self, msg):
    self.messages.append(msg)
    if self._reply_fn is not None:
      return self._reply_fn(msg)
    return None


def _make_wm(router: CapturingRouter, ssid: str = "weedle-1234",
             connections: dict[str, str] | None = None) -> WifiManager:
  mgr = object.__new__(WifiManager)
  mgr._exit = True
  mgr._tethering_ssid = ssid
  mgr._tethering_password = ""
  mgr._connections = dict(connections or {})
  mgr._wifi_state = WifiState()
  mgr._callback_queue = []
  mgr._settings_updated = []
  mgr._router_main = cast(Any, router)
  return mgr


class TestTetheringPasswordGeneration(unittest.TestCase):
  def test_default_tethering_password_removed(self):
    self.assertFalse(hasattr(wm, "DEFAULT_TETHERING_PASSWORD"))

  def test_generate_tethering_password_properties(self):
    passwords = {generate_tethering_password() for _ in range(32)}
    self.assertEqual(len(passwords), 32)
    for pwd in passwords:
      self.assertEqual(len(pwd), TETHERING_PASSWORD_LENGTH)
      self.assertGreaterEqual(len(pwd), 8)
      self.assertLessEqual(len(pwd), 63)
      self.assertTrue(pwd.isascii())
      self.assertTrue(all(ch in TETHERING_PASSWORD_ALPHABET for ch in pwd))
      self.assertNotEqual(pwd, LEGACY_PASSWORD)

  def test_add_tethering_connection_generates_distinct_passphrases(self):
    mgr_a = object.__new__(WifiManager)
    mgr_a._exit = True
    mgr_a._tethering_ssid = "weedle-aaaa"
    mgr_a._router_main = cast(Any, CapturingRouter())
    mgr_a._add_tethering_connection()

    mgr_b = object.__new__(WifiManager)
    mgr_b._exit = True
    mgr_b._tethering_ssid = "weedle-bbbb"
    mgr_b._router_main = cast(Any, CapturingRouter())
    mgr_b._add_tethering_connection()

    psk_a = mgr_a._router_main.messages[0].body[0]["802-11-wireless-security"]["psk"][1]
    psk_b = mgr_b._router_main.messages[0].body[0]["802-11-wireless-security"]["psk"][1]

    self.assertNotEqual(psk_a, psk_b)
    self.assertNotEqual(psk_a, LEGACY_PASSWORD)
    self.assertNotEqual(psk_b, LEGACY_PASSWORD)
    self.assertTrue(8 <= len(psk_a) <= 63)
    self.assertTrue(8 <= len(psk_b) <= 63)
    self.assertEqual(mgr_a.tethering_password, psk_a)
    self.assertEqual(mgr_b.tethering_password, psk_b)

  def test_add_tethering_connection_records_conn_path_and_handles_error(self):
    ok_router = CapturingRouter(lambda _msg: _ok_reply(TETHERING_CONN_PATH))
    mgr_ok = _make_wm(ok_router, ssid="weedle-1111")
    mgr_ok._add_tethering_connection()

    self.assertEqual(mgr_ok._connections["weedle-1111"], TETHERING_CONN_PATH)
    self.assertTrue(8 <= len(mgr_ok.tethering_password) <= 63)
    self.assertEqual(ok_router.messages[0].header.fields.get(2), NM_SETTINGS_IFACE)
    self.assertEqual(ok_router.messages[0].header.fields.get(3), "AddConnection")

    err_router = CapturingRouter(lambda _msg: _err_reply("failed"))
    mgr_err = _make_wm(err_router, ssid="weedle-2222")
    mgr_err._add_tethering_connection()

    self.assertEqual(mgr_err.tethering_password, "")
    self.assertNotIn("weedle-2222", mgr_err._connections)

  def test_init_tethering_password_rotates_legacy_default(self):
    updated_settings = []

    def reply_fn(msg):
      iface = msg.header.fields.get(2)
      member = msg.header.fields.get(3)
      if iface == NM_CONNECTION_IFACE and member == "GetSecrets":
        return _ok_reply({"802-11-wireless-security": {"psk": ("s", LEGACY_PASSWORD)}})
      if iface == NM_CONNECTION_IFACE and member == "GetSettings":
        return _ok_reply({
          "connection": {"id": ("s", "Hotspot")},
          "802-11-wireless-security": {"key-mgmt": ("s", "wpa-psk")},
        })
      if iface == NM_CONNECTION_IFACE and member == "Update":
        updated_settings.append(msg.body[0])
        return _ok_reply()
      return _err_reply(f"unexpected {iface}.{member}")

    router = CapturingRouter(reply_fn)
    mgr = _make_wm(router, connections={"weedle-1234": TETHERING_CONN_PATH})
    mgr._init_tethering_password()

    self.assertEqual(len(updated_settings), 1)
    rotated_psk = updated_settings[0]["802-11-wireless-security"]["psk"][1]
    self.assertNotEqual(rotated_psk, LEGACY_PASSWORD)
    self.assertTrue(8 <= len(rotated_psk) <= 63)
    self.assertEqual(mgr.tethering_password, rotated_psk)

  def test_init_tethering_password_preserves_custom_password(self):
    custom_psk = "MyCustomPass123"

    def reply_fn(msg):
      iface = msg.header.fields.get(2)
      member = msg.header.fields.get(3)
      if iface == NM_CONNECTION_IFACE and member == "GetSecrets":
        return _ok_reply({"802-11-wireless-security": {"psk": ("s", custom_psk)}})
      return _err_reply(f"unexpected {iface}.{member}")

    router = CapturingRouter(reply_fn)
    mgr = _make_wm(router, connections={"weedle-1234": TETHERING_CONN_PATH})
    mgr._init_tethering_password()

    self.assertEqual(mgr.tethering_password, custom_psk)
    self.assertEqual([m.header.fields.get(3) for m in router.messages], ["GetSecrets"])

  def test_init_tethering_password_does_not_overwrite_on_dbus_error(self):
    router = CapturingRouter(lambda _msg: _err_reply("transient dbus error"))
    mgr = _make_wm(router, connections={"weedle-1234": TETHERING_CONN_PATH})
    mgr._init_tethering_password()

    self.assertEqual(mgr.tethering_password, "")
    self.assertEqual([m.header.fields.get(3) for m in router.messages], ["GetSecrets"])

  def test_init_tethering_password_keeps_generated_password_when_get_secrets_empty(self):
    router = CapturingRouter(lambda _msg: _err_reply("not registered yet"))
    mgr = _make_wm(router)
    mgr._tethering_password = "FreshGenPass9"
    mgr._init_tethering_password()

    self.assertEqual(mgr.tethering_password, "FreshGenPass9")


if __name__ == "__main__":
  unittest.main()
