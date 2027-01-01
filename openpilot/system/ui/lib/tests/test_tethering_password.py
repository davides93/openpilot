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
    assert self.manager.tethering_password == password  # the public one is never shown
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
    assert self.manager.tethering_password == LEGACY_PASSWORD  # what the hotspot really uses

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

  def test_kept_without_params(self):  # like in a UI that runs before openpilot is built
    with mock.patch.object(wm, "Params", None):
      self.manager = self.make_manager()
      self.manager.process_callbacks()
      self.publish(hotspot_password=LEGACY_PASSWORD)
    assert self.passwords_sent() == []


if __name__ == "__main__":
  unittest.main()
