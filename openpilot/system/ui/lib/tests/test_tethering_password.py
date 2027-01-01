"""The hotspot's password is generated on each device, networkd's default one is public"""
import unittest
from unittest import mock

from openpilot.system.ui.lib import wifi_manager as wm
from openpilot.system.ui.lib.tests.networkd import NetworkdTestCase, TETHERING_SSID
from openpilot.system.ui.lib.wifi_manager import TETHERING_PASSWORD_ALPHABET, TETHERING_PASSWORD_LENGTH, generate_tethering_password

LEGACY_PASSWORD = "swagswagcomma"


class TestGenerateTetheringPassword(unittest.TestCase):
  def test_default_tethering_password_removed(self):
    assert not hasattr(wm, "DEFAULT_TETHERING_PASSWORD")

  def test_properties(self):
    passwords = {generate_tethering_password() for _ in range(32)}
    assert len(passwords) == 32
    for password in passwords:
      assert len(password) == TETHERING_PASSWORD_LENGTH
      assert 8 <= len(password) <= 63  # WPA2's limits
      assert password.isascii()
      assert all(ch in TETHERING_PASSWORD_ALPHABET for ch in password)
      assert password != LEGACY_PASSWORD


class TestReplaceLegacyPassword(NetworkdTestCase):
  def passwords_sent(self) -> list[str]:
    for request in self.networkd.requests:
      assert request[0] != "hotspot_password" or request[1] == TETHERING_SSID
    return [request[2] for request in self.networkd.requests if request[0] == "hotspot_password"]

  def rotate(self) -> str:
    self.networkd.requests.clear()
    self.manager = self.make_manager()
    self.manager.process_callbacks()
    self.publish(hotspot_password=LEGACY_PASSWORD)
    password, = self.passwords_sent()
    return password

  def test_replaced_by_a_generated_one(self):
    password = self.rotate()
    assert password != LEGACY_PASSWORD and len(password) == TETHERING_PASSWORD_LENGTH
    assert self.manager.tethering_password == ""  # neither the public one, nor one networkd may not have saved
    self.publish(hotspot_password=password)
    assert self.manager.tethering_password == password
    assert self.passwords_sent() == [password]
    assert all(not event[0].startswith("settings") for event in self.events)  # the user didn't ask for it

  def test_each_device_gets_its_own(self):
    assert self.rotate() != self.rotate()

  def test_custom_password_is_kept(self):
    self.manager.process_callbacks()
    self.publish(hotspot_password="MyCustomPass123")
    assert self.manager.tethering_password == "MyCustomPass123"
    assert self.passwords_sent() == []

  def test_unknown_password_is_kept(self):
    self.manager.process_callbacks()
    self.publish(hotspot_password="")
    assert self.passwords_sent() == []

  def test_tried_once_when_it_cannot_be_written(self):
    self.rotate()
    for _ in range(3):
      self.publish(hotspot_password=LEGACY_PASSWORD)
    assert len(self.passwords_sent()) == 1
    assert self.manager.tethering_password == ""

  def test_replaced_again_after_a_reset(self):
    password = self.rotate()
    self.publish(hotspot_password=password)
    self.publish(hotspot_password=LEGACY_PASSWORD)
    assert len(self.passwords_sent()) == 2

  def test_password_the_user_sets_wins(self):
    self.rotate()
    self.manager.set_tethering_password("MyCustomPass123")
    self.publish(hotspot_password="MyCustomPass123")
    assert self.manager.tethering_password == "MyCustomPass123"
    assert self.passwords_sent()[-1] == "MyCustomPass123"
    assert self.events[-1] == ("settings_updated",)

  def test_public_password_is_refused(self):
    for hotspot in (False, True):  # networkd restarts a hotspot that's on with a new password at once
      self.start(hotspot_password="MyCustomPass123", hotspot=hotspot, connected=hotspot, ssid=TETHERING_SSID if hotspot else None)
      self.manager.set_tethering_password(LEGACY_PASSWORD)
      assert self.networkd.requests == []
      assert self.events == [("settings_error", "tethering_password"), ("settings_updated",)]  # the page doesn't wait
      assert self.manager.tethering_password == "MyCustomPass123"
      assert self.manager.is_tethering_active() == hotspot

  def test_kept_without_params(self):  # like in a UI that runs before openpilot is built
    with mock.patch.object(wm, "Params", None):
      self.manager = self.make_manager()
      self.manager.process_callbacks()
      self.publish(hotspot_password=LEGACY_PASSWORD)
    assert self.passwords_sent() == []

  # *** the hotspot never turns on with the public password ***

  def settings_events(self) -> list[tuple]:
    return [event for event in self.events if event[0].startswith("settings")]

  def hotspot_requests(self) -> list[list]:
    return [request for request in self.networkd.requests if request[0] == "hotspot"]

  def rotation_fails(self):
    self.rotate()
    self.publish(hotspot_password=LEGACY_PASSWORD)
    self.networkd.requests.clear()
    self.events.clear()

  def test_hotspot_stays_off_when_the_password_cannot_be_written(self):
    self.rotation_fails()
    for _ in range(2):  # the user can try again
      self.manager.set_tethering_active(True)
      assert self.manager.is_tethering_active()
      self.publish(hotspot_password=LEGACY_PASSWORD)
      assert not self.manager.is_tethering_active()
      assert self.settings_events() == [("settings_error", "tethering_active"), ("settings_updated",)]
      self.events.clear()
    assert len(self.passwords_sent()) == 2
    assert self.hotspot_requests() == []

  def test_hotspot_turns_on_once_the_password_is_written(self):
    self.rotation_fails()
    self.manager.set_tethering_active(True)
    password, = self.passwords_sent()
    assert self.hotspot_requests() == []
    self.publish(hotspot_password=password)
    assert self.hotspot_requests() == [["hotspot", True, TETHERING_SSID, False]]
    assert self.manager.is_tethering_active() and self.settings_events() == []
    self.publish(hotspot=True, ssid=TETHERING_SSID, connected=True)
    assert self.settings_events() == [("settings_updated",)]
    assert self.manager.tethering_password == password

  def test_hotspot_waits_for_the_first_state(self):
    self.manager = self.make_manager()
    self.manager.process_callbacks()
    self.networkd.requests.clear()
    self.manager.set_tethering_active(True)  # it may have a custom password, or the public one
    assert self.networkd.requests == []
    self.publish(hotspot_password="MyCustomPass123")
    assert self.networkd.requests == [["hotspot", True, TETHERING_SSID, False]]

  def test_hotspot_waits_for_the_password_the_user_just_set(self):
    self.rotation_fails()
    self.manager.set_tethering_password("MyCustomPass123")
    self.manager.set_tethering_active(True)
    self.publish(hotspot_password="MyCustomPass123")
    assert self.passwords_sent() == ["MyCustomPass123"]
    assert self.hotspot_requests() == [["hotspot", True, TETHERING_SSID, False]]
    self.publish(hotspot=True, ssid=TETHERING_SSID, connected=True)
    assert self.settings_events() == [("settings_updated",)]

  def test_hotspot_asks_a_restarted_networkd_again(self):
    self.start(hotspot_password="MyCustomPass123")
    self.networkd.hang_up()
    self.manager.set_tethering_active(True)
    assert self.hotspot_requests() == []
    self.manager.process_callbacks()
    self.publish(hotspot_password=LEGACY_PASSWORD)  # it's gone
    assert self.hotspot_requests() == [] and len(self.passwords_sent()) == 1
    self.publish(hotspot_password=LEGACY_PASSWORD)
    assert self.hotspot_requests() == []
    assert self.settings_events() == [("settings_error", "tethering_active"), ("settings_updated",)]

  def test_turning_it_off_ends_the_wait(self):
    self.rotation_fails()
    self.manager.set_tethering_active(True)
    password, = self.passwords_sent()
    self.manager.set_tethering_active(False)
    self.publish(hotspot_password=password)
    assert self.hotspot_requests() == [["hotspot", False, TETHERING_SSID, False]]
    assert not self.manager.is_tethering_active()

  def test_joining_a_network_ends_the_wait(self):
    self.rotation_fails()
    self.manager.set_tethering_active(True)
    password, = self.passwords_sent()
    self.manager.activate_connection("home")
    self.publish(hotspot_password=password, ssid="home", connected=True)
    assert self.hotspot_requests() == []

  def test_a_hotspot_with_the_public_password_is_turned_off(self):
    self.networkd.state.update(hotspot=True, ssid=TETHERING_SSID, connected=True)
    self.rotate()
    self.publish(hotspot_password=LEGACY_PASSWORD)
    assert self.hotspot_requests() == [["hotspot", False, TETHERING_SSID, False]]
    self.failed(hotspot=False)
    assert ("settings_error", "tethering_active") in self.events


if __name__ == "__main__":
  unittest.main()
