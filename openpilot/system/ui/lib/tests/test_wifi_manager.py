import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openpilot.common.parameterized import parameterized
from openpilot.system.ui.lib import wifi_manager as wm
from openpilot.system.ui.lib.tests.networkd import NetworkdTestCase, TETHERING_SSID, ap
from openpilot.system.ui.lib.wifi_manager import ConnectStatus, MeteredType, Network, ScanState, SecurityType, WifiError, WifiState

CONNECTING, CONNECTED, DISCONNECTED = ConnectStatus.CONNECTING, ConnectStatus.CONNECTED, ConnectStatus.DISCONNECTED


class TestScanResults(unittest.TestCase):
  @parameterized.expand([
    ("[ESS]", SecurityType.OPEN),
    ("", SecurityType.OPEN),
    ("[OWE-TRANS-OPEN][ESS]", SecurityType.OPEN),
    ("[WPA-PSK-TKIP][ESS]", SecurityType.WPA),
    ("[WPA2-PSK-CCMP][ESS]", SecurityType.WPA),
    ("[WPA2-PSK+SAE-CCMP][ESS]", SecurityType.WPA),
    ("[WPA2-PSK+FT/PSK-CCMP][ESS]", SecurityType.WPA),
    ("[WPA2-FT/PSK-CCMP][ESS]", SecurityType.UNSUPPORTED),
    ("[RSN-SAE-CCMP][ESS]", SecurityType.UNSUPPORTED),
    ("[WPA2-EAP-CCMP][ESS]", SecurityType.UNSUPPORTED),
    ("[RSN-OWE-CCMP][ESS]", SecurityType.UNSUPPORTED),
    ("[WEP][ESS]", SecurityType.UNSUPPORTED),
  ])
  def test_security_type(self, flags, expected):
    assert wm.get_security_type(flags) == expected

  def test_strongest_access_point_of_each_network(self):
    networks = wm.parse_scan_results([ap("A", -80), ap("A", -46), ap("A", -99), ap("B", -70, "[ESS]")], None)
    assert sorted(networks, key=lambda n: n.ssid) == [Network("A", 90, SecurityType.WPA, False), Network("B", 50, SecurityType.OPEN, False)]

  def test_strength_is_a_percentage(self):
    strengths = {n.ssid: n.strength for n in wm.parse_scan_results([ap("near", -10), ap("mid", -70), ap("far", -120)], None)}
    assert strengths == {"near": 100, "mid": 50, "far": 0}

  def test_networks_without_a_name_are_left_out(self):
    assert wm.parse_scan_results([ap(""), ap("\0\0\0")], None) == []

  def test_hotspot_is_added(self):
    assert wm.parse_scan_results([], TETHERING_SSID) == [Network(TETHERING_SSID, 100, SecurityType.WPA, True)]


class TestConnect(NetworkdTestCase):
  def test_connect(self):
    self.start(networks=[ap("home")])
    self.manager.connect_to_network("home", "password")
    assert self.networkd.requests == [["connect", "home", "password", False]]
    assert self.manager.wifi_state == WifiState("home", CONNECTING)  # shown at once
    assert self.manager.connecting_to_ssid == "home"

    self.publish(ssid="home")
    assert self.manager.wifi_state == WifiState("home", CONNECTING)
    assert self.events == []

    self.connected("home", saved=["home"])
    assert self.manager.wifi_state == WifiState("home", CONNECTED)
    assert self.manager.connected_ssid == "home" and self.manager.connecting_to_ssid is None
    assert self.manager.ipv4_address == "192.168.1.2"
    assert self.manager.is_connection_saved("home")
    assert self.events == [("activated",)]

    self.connected("home")  # a new scan
    assert self.events == [("activated",)]

  def test_activate_saved_network(self):
    self.start(networks=[ap("home")], saved=["home"])
    self.manager.activate_connection("home")
    assert self.networkd.requests == [["activate", "home"]]
    self.connected("home")
    assert self.events == [("activated",)]

  def test_callbacks_see_the_new_state(self):
    self.start()
    seen = []
    self.manager.add_callbacks(activated=lambda: seen.append((self.manager.connected_ssid, self.manager.ipv4_address)))
    self.manager.connect_to_network("home", "password")
    self.connected("home")
    assert seen == [("home", "192.168.1.2")]

  def test_auto_connect(self):
    self.start(saved=["home"])
    self.publish(ssid="home")
    assert self.manager.wifi_state == WifiState("home", CONNECTING)
    self.connected("home")
    assert self.events[-1] == ("activated",)
    assert self.manager.wifi_state.error == WifiError.NONE

  def test_states_from_before_the_last_request_are_ignored(self):
    self.start(ssid="A", connected=True, saved=["A", "B"])
    assert self.networkd.socket is not None
    before = self.networkd.socket.seen
    self.manager.activate_connection("B")
    self.publish(seen=before)
    assert self.manager.wifi_state == WifiState("B", CONNECTING)
    assert self.events == []
    self.connected("B")
    assert self.manager.connected_ssid == "B"

  def test_only_the_latest_state_counts(self):
    self.start()
    self.manager.connect_to_network("home", "password")
    self.networkd.publish(ssid="home", connected=False)
    self.connected("home")
    assert self.events == [("activated",)]

  def test_switch_networks_quickly(self):
    self.start(saved=["A", "B", "C"])
    for ssid in ("A", "B", "C"):
      self.manager.activate_connection(ssid)
    assert self.manager.connecting_to_ssid == "C"
    self.publish(ssid="C")
    self.connected("C")
    assert self.events == [("activated",)]
    assert self.manager.wifi_state == WifiState("C", CONNECTED)

  def test_networkd_moves_on_to_another_network(self):
    self.start(ssid="A", connected=True, saved=["A", "B"])
    self.publish(ssid="B", connected=False)
    assert self.events == [("disconnected",)]

  def test_network_lost(self):
    self.start(ssid="home", connected=True, saved=["home"])
    self.failed()
    assert self.manager.wifi_state == WifiState()
    assert self.events == [("disconnected",)]


class TestErrors(NetworkdTestCase):
  def test_wrong_password_then_retry(self):
    self.start(networks=[ap("home")])
    self.manager.connect_to_network("home", "wrong one")
    self.publish(ssid="home")
    self.failed(wrong_password="home")
    assert self.manager.get_error_for_ssid("home") == WifiError.WRONG_PASSWORD
    assert self.manager.get_error_for_ssid("other") == WifiError.NONE
    assert self.manager.wifi_state == WifiState(error=WifiError.WRONG_PASSWORD, error_ssid="home")
    assert self.events.count(("need_auth", "home")) == 1

    self.failed()  # it stays in the state
    assert self.events.count(("need_auth", "home")) == 1
    assert self.manager.get_error_for_ssid("home") == WifiError.WRONG_PASSWORD

    self.events.clear()
    self.manager.connect_to_network("home", "the right one")
    assert self.manager.wifi_state == WifiState("home", CONNECTING)
    self.connected("home", wrong_password="")
    assert self.events == [("activated",)]
    assert self.manager.get_error_for_ssid("home") == WifiError.NONE

  def test_wrong_password_twice_asks_twice(self):
    self.start()
    for _ in range(2):
      self.manager.connect_to_network("home", "wrong one")
      self.failed(wrong_password="home")
    assert self.events.count(("need_auth", "home")) == 2

  def test_wrong_password_from_before_the_ui_started(self):
    self.manager.process_callbacks()
    self.publish(wrong_password="home")
    assert ("need_auth", "home") not in self.events

  @parameterized.expand([
    ("refused", 2., True, WifiError.CONNECTION_FAILED),
    ("no_answer", 30., True, WifiError.TIMEOUT),
    ("not_there", 30., False, WifiError.SSID_NOT_FOUND),
  ])
  def test_failure(self, _name, seconds, in_scan, expected):
    self.start(networks=[ap("home")] if in_scan else [])
    self.manager.connect_to_network("home", "password")
    self.publish(ssid="home")
    self.now += seconds
    self.failed()
    assert self.manager.wifi_state == WifiState(error=expected, error_ssid="home")
    assert self.events == [("disconnected",)]

  def test_error_stays_when_another_network_joins(self):
    self.start(saved=["home"])
    self.manager.connect_to_network("other", "wrong one")
    self.publish(ssid="home", wrong_password="other")
    self.connected("home")
    assert self.manager.wifi_state == WifiState("home", CONNECTED, WifiError.WRONG_PASSWORD, "other")

  def test_error_is_cleared(self):
    def fail():
      self.manager.connect_to_network("home", "password")
      self.failed(wrong_password="home")
      assert self.manager.get_error_for_ssid("home") == WifiError.WRONG_PASSWORD

    self.start()
    fail()
    self.manager.clear_error("other")
    assert self.manager.get_error_for_ssid("home") == WifiError.WRONG_PASSWORD
    self.manager.clear_error("home")
    assert self.manager.get_error_for_ssid("home") == WifiError.NONE
    fail()
    self.manager.clear_error()
    assert self.manager.get_error_for_ssid("home") == WifiError.NONE
    fail()
    self.manager.activate_connection("other")
    assert self.manager.get_error_for_ssid("home") == WifiError.NONE

  def test_error_is_cleared_when_it_joins_later(self):
    self.start(saved=["home"])
    self.manager.activate_connection("home")
    self.failed()
    assert self.manager.get_error_for_ssid("home") == WifiError.CONNECTION_FAILED
    self.connected("home")
    assert self.manager.wifi_state == WifiState("home", CONNECTED)

  def test_closing_the_page_drops_a_pending_dialog(self):
    self.start()
    self.manager.connect_to_network("home", "wrong one")
    self.manager.set_active(False)
    assert self.networkd.requests[-1] == ["active", False]
    self.failed(wrong_password="home")
    assert ("need_auth", "home") not in self.events
    assert self.manager.get_error_for_ssid("home") == WifiError.WRONG_PASSWORD  # but the network shows it


class TestNoOutcome(NetworkdTestCase):
  def test_attempt(self):
    for networks, expected in (([ap("home")], WifiError.TIMEOUT), ([], WifiError.SSID_NOT_FOUND)):
      self.start(networks=networks, ssid=None, connected=False)
      self.manager.connect_to_network("home", "password")
      self.publish(ssid="home")
      self.now += wm.OUTCOME_TIMEOUT - 1
      self.manager.process_callbacks()
      assert self.manager.wifi_state == WifiState("home", CONNECTING)
      assert self.events == []
      self.now += 2
      for _ in range(3):  # only once
        self.manager.process_callbacks()
      assert self.manager.wifi_state == WifiState(error=expected, error_ssid="home")
      assert self.events == [("disconnected",)]

  def test_it_joins_after_all(self):
    self.start(networks=[ap("home")])
    self.manager.connect_to_network("home", "password")
    self.publish(ssid="home")
    self.now += 90
    self.manager.process_callbacks()
    self.connected("home")
    assert self.manager.wifi_state == WifiState("home", CONNECTED)

  def test_each_attempt_gets_its_time(self):
    self.start(networks=[ap("home")])
    for _ in range(3):
      self.manager.connect_to_network("home", "password")
      self.publish(ssid="home")
      self.now += wm.OUTCOME_TIMEOUT - 1
      self.manager.process_callbacks()
      assert self.manager.wifi_state == WifiState("home", CONNECTING)

  def test_scans_do_not_extend_it(self):
    self.start(networks=[ap("home")])
    self.manager.connect_to_network("home", "password")
    for i in range(13):
      self.publish(ssid="home", networks=[ap("home", -50 - i)])
      self.now += 5
    self.manager.process_callbacks()
    assert self.manager.get_error_for_ssid("home") == WifiError.TIMEOUT

  def give_up(self, **state):
    self.start(networks=[ap("home")], **state)
    self.manager.connect_to_network("home", "password")
    self.publish(ssid="home")
    self.now += wm.OUTCOME_TIMEOUT + 1
    self.manager.process_callbacks()
    assert self.manager.wifi_state == WifiState(error=WifiError.TIMEOUT, error_ssid="home")
    self.events.clear()

  def test_it_does_not_start_over(self):
    self.give_up()
    for i in range(40):  # only the signal changes
      self.now += 5
      self.publish(networks=[ap("home", -50 - i)])
      assert self.manager.wifi_state == WifiState(error=WifiError.TIMEOUT, error_ssid="home")
      assert self.manager.connecting_to_ssid is None
    self.connected("home")
    assert self.manager.wifi_state == WifiState("home", CONNECTED)
    assert self.events[-1] == ("activated",)
    self.publish(connected=False, ip="")  # it's a new one
    assert self.manager.wifi_state == WifiState("home", CONNECTING)

  def test_it_does_not_start_over_with_a_new_connection(self):
    self.give_up()
    self.networkd.hang_up()
    for _ in range(2):
      self.manager.process_callbacks()
    self.publish(seen=0)
    self.publish()
    assert self.manager.wifi_state == WifiState(error=WifiError.TIMEOUT, error_ssid="home")

  @parameterized.expand([(False,), (True,)])
  def test_something_new_after_it(self, by_the_user):
    self.give_up(saved=["home", "other"])
    if by_the_user:
      self.manager.activate_connection("home")
    else:
      self.publish(ssid="other")
      assert self.manager.connecting_to_ssid == "other"
    self.publish(ssid="home")
    assert self.manager.connecting_to_ssid == "home"
    self.now += wm.OUTCOME_TIMEOUT - 1
    self.manager.process_callbacks()
    assert self.manager.connecting_to_ssid == "home"

  def test_network_it_joins_by_itself(self):
    self.start(saved=["home"])
    self.publish(ssid="home")
    self.now += 90
    self.manager.process_callbacks()
    assert self.manager.wifi_state == WifiState()  # no error, the user didn't ask for it

  def test_hotspot(self):
    self.start()
    self.manager.set_tethering_active(True)
    self.publish(ssid=TETHERING_SSID, hotspot=True)
    self.events.clear()
    self.now += 90
    self.manager.process_callbacks()
    assert not self.manager.is_tethering_active()
    assert self.manager.wifi_state == WifiState()
    assert self.events == [("disconnected",), ("settings_error", "tethering_active"), ("settings_updated",)]
    self.events.clear()
    for dbm in (-50, -60):
      self.publish(networks=[ap("home", dbm)])
    assert not self.manager.is_tethering_active()
    assert set(self.events) == {("disconnected",)}
    self.publish(connected=True, ip="192.168.43.1")  # after all
    assert self.manager.is_tethering_active()

  def test_outcome_that_waited_while_the_page_was_closed(self):
    self.start(networks=[ap("home")])
    self.manager.connect_to_network("home", "password")
    self.publish(ssid="home")
    self.manager.set_active(False)
    self.networkd.publish(ssid="home", connected=True)
    self.now += 3600
    self.events.clear()
    self.manager.set_active(True)
    self.manager.process_callbacks()
    self.publish()
    assert self.manager.connected_ssid == "home"
    assert self.events == [("activated",)]


class TestForget(NetworkdTestCase):
  def test_forget_connected(self):
    self.start(ssid="home", connected=True, saved=["home"])
    self.manager.forget_connection("home")
    assert self.networkd.requests == [["forget", "home"]]
    assert self.events == []
    self.failed(saved=[])
    assert self.events == [("disconnected",), ("forgotten", "home")]
    assert not self.manager.is_connection_saved("home")

  def test_forget_while_connecting(self):
    self.start()
    self.manager.connect_to_network("home", "password")
    self.publish(ssid="home")
    self.manager.forget_connection("home")
    self.failed()
    assert self.manager.wifi_state == WifiState()  # not an error
    assert self.events == [("disconnected",), ("forgotten", "home")]

  def test_forget_one_and_connect_to_another(self):
    self.start(ssid="A", connected=True, saved=["A"])
    self.manager.forget_connection("A")
    self.manager.connect_to_network("B", "password")
    self.publish(ssid="B", connected=False, saved=[])
    assert ("forgotten", "A") in self.events
    self.connected("B", saved=["B"])
    assert self.manager.wifi_state == WifiState("B", CONNECTED)
    assert self.events[-1] == ("activated",)

  def test_forget_two_at_once(self):
    self.start(ssid="C", connected=True, saved=["A", "B", "C"])
    self.manager.forget_connection("A")
    self.manager.forget_connection("B")
    self.publish(saved=["C"])
    assert self.events == [("forgotten", "A"), ("forgotten", "B")]

  def test_still_saved(self):
    self.start(ssid="home", connected=True, saved=["home"])
    self.manager.forget_connection("home")
    self.publish()
    assert self.events == [("forget_failed", "home")]
    assert self.manager.is_connection_saved("home")

  def test_hidden_network_that_is_still_saved_is_still_shown(self):
    self.start()
    self.manager.connect_to_network("secret", "password", hidden=True)
    self.connected("secret", saved=["secret"])
    self.failed()
    self.manager.forget_connection("secret")
    self.publish()
    assert [n.ssid for n in self.manager.networks] == ["secret"]

  def test_forget_clears_the_error(self):
    self.start()
    self.manager.connect_to_network("home", "wrong one")
    self.failed(wrong_password="home")
    self.manager.forget_connection("home")
    assert self.manager.wifi_state.error == WifiError.NONE


class TestSocket(NetworkdTestCase):
  def test_asks_for_scans_when_it_connects(self):
    self.manager.process_callbacks()
    assert self.networkd.requests == [["active", True]]

  def test_starting(self):
    self.networkd.up = False
    self.manager.process_callbacks()
    assert self.manager.scan_state == ScanState.INITIALIZING
    self.now += 5
    self.networkd.up = True
    self.manager.process_callbacks()
    assert self.manager.scan_state == ScanState.INITIALIZING
    self.publish()
    assert self.manager.scan_state == ScanState.SCANNING

  def test_restart(self):
    self.start(ssid="home", connected=True, saved=["home"])
    self.networkd.hang_up()
    self.networkd.up = False
    self.manager.process_callbacks()
    assert self.manager.wifi_state == WifiState()
    assert self.events == [("disconnected",)]
    for _ in range(3):  # only once
      self.manager.process_callbacks()
    assert self.events == [("disconnected",)]

    self.networkd.up = True
    self.manager.process_callbacks()
    self.connected("home")
    assert self.manager.connected_ssid == "home"
    assert self.events == [("disconnected",), ("activated",)]

  def test_request_after_networkd_hung_up(self):
    self.start(saved=["home"])
    self.networkd.hang_up()
    self.manager.activate_connection("home")
    assert self.networkd.requests == [["active", True], ["activate", "home"]]
    self.connected("home")
    assert self.manager.wifi_state == WifiState("home", CONNECTED)

  def test_gives_up_without_networkd(self):
    self.networkd.up = False
    self.manager.connect_to_network("home", "password")
    self.manager.process_callbacks()
    assert self.manager.wifi_state.error == WifiError.NONE  # it may still be starting
    self.now += 11
    self.manager.process_callbacks()
    assert self.manager.scan_state == ScanState.UNAVAILABLE
    assert self.manager.wifi_state == WifiState(error=WifiError.UNAVAILABLE, error_ssid="home")

  def test_no_networkd_at_all(self):  # like on a PC
    self.socket_path.exists.return_value = False
    with mock.patch.object(wm, "SOCKET_TIMEOUT", 0.):
      assert self.manager.scan_state == ScanState.UNAVAILABLE
      self.manager.connect_to_network("home", "password")
      self.manager.set_tethering_active(True)
      self.manager.set_tethering_password("a new password")
      self.manager.process_callbacks()
      assert self.events == [("disconnected",), ("settings_error", "tethering_active"), ("settings_error", "tethering_password"), ("settings_updated",)]
      assert not self.manager.is_tethering_active()
      self.events.clear()

      self.manager.activate_connection("home")
      self.manager.process_callbacks()
      assert self.manager.get_error_for_ssid("home") == WifiError.UNAVAILABLE
      self.events.clear()
      self.manager.process_callbacks()
      assert self.events == []

  def test_not_forgotten_without_networkd(self):
    self.start(saved=["home"])
    self.networkd.hang_up()
    self.networkd.up = False
    self.manager.forget_connection("home")
    self.manager.process_callbacks()
    assert self.events == []  # it may be restarting
    self.now += 11
    for _ in range(3):  # only once
      self.manager.process_callbacks()
    assert self.events == [("disconnected",), ("forget_failed", "home")]
    assert self.networkd.requests == []
    assert self.manager.is_connection_saved("home")

  def test_forget_is_asked_again_after_a_restart(self):
    for saved, expected in ((["home"], "forget_failed"), (["other"], "forgotten")):
      self.start(saved=["home"])
      self.manager.forget_connection("home")
      self.networkd.hang_up()
      self.networkd.requests.clear()  # it didn't get to it
      self.manager.process_callbacks()
      self.manager.process_callbacks()
      assert self.networkd.requests == [["active", True], ["forget", "home"]]
      self.publish(seen=1, saved=[])  # wpa_supplicant isn't running yet, so this tells nothing
      assert self.events == []
      self.publish(saved=saved)
      assert [e for e in self.events if "forg" in e[0]] == [(expected, "home")]

  def forget_during_a_restart(self, ssid: str = "home"):
    """networkd tried to delete it, but wpa_supplicant isn't running yet: no saved networks"""
    self.start(ssid=None, connected=False, saved=[ssid], networks=[])
    self.manager.forget_connection(ssid)
    self.networkd.hang_up()
    for _ in range(2):
      self.manager.process_callbacks()
    self.publish(seen=0, saved=[])
    self.publish()
    assert self.networkd.requests[-1] == ["forget", ssid]
    assert self.forget_events() == []

  def forget_events(self) -> list[tuple]:
    return [e for e in self.events if e[0].startswith("forg")]

  @parameterized.expand([
    ("couldnt_be_deleted", {"saved": ["home"]}, "forget_failed"),
    ("couldnt_be_deleted_and_joins", {"ssid": "home", "saved": ["home"]}, "forget_failed"),
    ("others_are_saved", {"saved": ["other"]}, "forgotten"),
    ("joins_another", {"ssid": "other"}, "forgotten"),
    ("scanned", {"networks": [ap("home")]}, "forgotten"),
  ])
  def test_forgotten_only_once_wpa_supplicant_runs(self, _name, state, expected):
    self.forget_during_a_restart()
    for _ in range(3):  # nothing new
      self.now += 1
      self.publish()
    assert self.forget_events() == []
    self.publish(**state)
    assert self.forget_events() == [(expected, "home")]
    self.publish()
    assert len(self.forget_events()) == 1

  def test_forget_without_a_sign_of_wpa_supplicant(self):
    self.forget_during_a_restart()
    self.now += wm.FORGET_TIMEOUT - 1
    self.manager.process_callbacks()
    assert self.forget_events() == []
    self.now += 2
    for _ in range(3):  # only once
      self.manager.process_callbacks()
    assert self.forget_events() == [("forget_failed", "home")]

  def test_forget_when_wpa_supplicant_died_before(self):
    self.start(saved=["home"], networks=[ap("home")])
    self.publish(saved=[], networks=[ap("home", -60)])
    self.publish(metered=1)  # the last scan stays
    self.manager.forget_connection("home")  # from a dialog that was open
    self.publish()
    assert self.forget_events() == []
    self.publish(saved=["home"])
    assert self.forget_events() == [("forget_failed", "home")]

  def test_joined_again_while_it_is_unknown(self):
    self.forget_during_a_restart()
    self.manager.connect_to_network("home", "password")
    self.publish(ssid="home")
    assert self.forget_events() == [("forgotten", "home")]
    self.connected("home", saved=["home"])
    assert self.manager.wifi_state == WifiState("home", CONNECTED)
    assert len(self.forget_events()) == 1

  def test_forget_is_sent_once_when_networkd_hung_up_before(self):
    self.start(saved=["home"])
    self.networkd.hang_up()
    self.manager.forget_connection("home")
    assert self.networkd.requests == [["active", True], ["forget", "home"]]

  def test_forget_is_not_asked_again_once_answered(self):
    self.start(saved=["home"])
    self.manager.forget_connection("home")
    self.publish(saved=[])
    self.networkd.hang_up()
    self.networkd.requests.clear()
    self.manager.process_callbacks()
    self.manager.process_callbacks()
    assert self.networkd.requests == [["active", True]]

  def test_a_network_that_is_joined_again_is_not_forgotten_after_a_restart(self):
    self.start(saved=["home"])
    self.manager.forget_connection("home")
    self.manager.connect_to_network("home", "password")
    self.networkd.hang_up()
    self.networkd.requests.clear()
    self.manager.process_callbacks()
    self.manager.process_callbacks()
    assert self.networkd.requests == [["active", True]]  # it may have joined it by now

  def restart(self):
    self.networkd.hang_up()
    self.networkd.requests.clear()
    for _ in range(2):
      self.manager.process_callbacks()

  def test_also_when_something_else_was_picked_after_it(self):
    self.start(saved=["home"])
    self.manager.forget_connection("home")
    self.manager.connect_to_network("home", "password")
    self.manager.set_tethering_active(True)
    self.restart()
    assert ["forget", "home"] not in self.networkd.requests

  @parameterized.expand([("soon", 1, 1), ("around_the_deadline", 27, 5), ("page_closed", 27, 100)])
  def test_a_new_network_is_not_deleted_by_an_answered_forget(self, _name, before, after):
    self.forget_during_a_restart()  # answered, but it's unknown if it worked
    self.now += before
    self.manager.process_callbacks()
    self.networkd.hang_up()
    self.networkd.requests.clear()
    self.now += after
    for _ in range(2):
      self.manager.process_callbacks()
    assert self.networkd.requests == [["active", True]]
    self.publish(saved=["home"])
    assert self.forget_events() == [("forget_failed", "home")]

  @parameterized.expand([
    ("unknown", {"saved": []}, "forget_failed"),
    ("still_there", {"saved": ["home"]}, "forget_failed"),
    ("gone", {"saved": ["other"]}, "forgotten"),
  ])
  def test_forget_is_not_asked_again_much_later(self, _name, state, expected):
    self.start(saved=["home"])
    self.manager.forget_connection("home")
    self.networkd.hang_up()
    self.networkd.requests.clear()
    self.now += wm.FORGET_TIMEOUT + 1
    self.manager.set_active(True)  # the page opens, which connects at once
    self.manager.process_callbacks()
    assert self.networkd.requests == [["active", True], ["active", True]]
    self.publish(**state)
    assert self.forget_events() == [(expected, "home")]

  @parameterized.expand([("request", True), ("bad_state", False)])
  def test_an_answer_that_waits_when_the_connection_ends_counts(self, _name, by_request):
    self.start(saved=["home"])
    self.manager.forget_connection("home")
    self.manager.set_active(False)
    if not by_request:
      assert self.networkd.socket is not None
      self.networkd.socket.states.append(b"{")
    self.networkd.publish(saved=[])  # nobody reads it
    self.networkd.hang_up()
    self.networkd.requests.clear()
    self.now += 15
    if by_request:
      self.manager.set_active(True)
    for _ in range(2):
      self.manager.process_callbacks()
    assert ["forget", "home"] not in self.networkd.requests and self.networkd.requests
    self.publish(saved=["home"])  # made again
    assert self.forget_events() == [("forget_failed", "home")]

  def test_only_the_unanswered_forget_is_asked_again(self):
    self.start(saved=["A", "B"])
    self.publish(saved=[])  # wpa_supplicant died
    self.manager.forget_connection("A")
    self.manager.forget_connection("B")
    assert self.networkd.socket is not None
    self.publish(seen=self.networkd.socket.seen - 1)
    self.restart()
    assert self.networkd.requests == [["active", True], ["forget", "B"]]
    self.publish()
    self.restart()  # B is answered by now too
    assert self.networkd.requests == [["active", True]]

  def test_each_forget_has_its_own_deadline(self):
    self.forget_during_a_restart("A")
    self.now += wm.FORGET_TIMEOUT - 2
    self.manager.forget_connection("B")
    self.publish()
    assert self.forget_events() == []
    self.now += 3
    self.manager.process_callbacks()
    assert self.forget_events() == [("forget_failed", "A")]
    self.now += wm.FORGET_TIMEOUT - 2
    self.manager.process_callbacks()
    assert self.forget_events() == [("forget_failed", "A"), ("forget_failed", "B")]

  def test_no_answer(self):
    self.start(networks=[ap("home")], saved=["old"])
    self.manager.forget_connection("old")
    self.manager.set_current_network_metered(MeteredType.YES)
    self.manager.connect_to_network("home", "password")
    self.now += wm.ANSWER_TIMEOUT - 1
    self.manager.process_callbacks()
    assert self.manager.wifi_state == WifiState("home", CONNECTING)
    assert self.events == []
    self.now += 2
    self.manager.process_callbacks()
    assert self.manager.scan_state == ScanState.UNAVAILABLE
    assert self.manager.wifi_state == WifiState(error=WifiError.UNAVAILABLE, error_ssid="home")
    assert self.events == [("disconnected",), ("forget_failed", "old"), ("settings_error", "network_metered"), ("settings_updated",)]

    self.events.clear()
    self.now += 1
    self.manager.process_callbacks()
    assert self.manager.scan_state == ScanState.UNAVAILABLE  # a new connection isn't an answer
    self.manager.connect_to_network("home", "password")
    self.manager.process_callbacks()
    assert self.manager.get_error_for_ssid("home") == WifiError.UNAVAILABLE
    self.connected("home", saved=["home"])
    assert self.manager.scan_state == ScanState.READY
    assert self.manager.wifi_state == WifiState("home", CONNECTED)

  def test_slow_answers_are_answers(self):
    self.start(saved=["A", "B"])
    assert self.networkd.socket is not None
    for _ in range(5):
      self.manager.activate_connection("A")
      self.manager.activate_connection("B")
      self.now += wm.ANSWER_TIMEOUT - 1
      self.publish(seen=self.networkd.socket.seen - 1)
    assert self.manager.connecting_to_ssid == "B"
    self.connected("B")
    assert self.manager.connected_ssid == "B"

  def test_an_answer_that_waited_while_the_page_was_closed(self):
    self.start(ssid="home", connected=True, saved=["home"])
    self.manager.set_active(False)
    self.networkd.publish()
    self.now += 3600
    self.manager.set_active(True)
    self.manager.process_callbacks()
    self.publish()
    assert self.manager.connected_ssid == "home"
    assert self.events == []

  @parameterized.expand([(name,) for name in wm.NO_STATE])
  def test_a_state_is_complete(self, name):
    self.start(ssid="home", connected=True, saved=["home"])
    self.manager.forget_connection("home")
    assert self.networkd.socket is not None
    state = {**self.networkd.state, "ssid": None, "connected": False, "saved": [], "seen": self.networkd.socket.seen}
    del state[name]
    self.networkd.socket.states.append(json.dumps(state).encode())
    self.manager.process_callbacks()
    assert self.forget_events() == []
    assert self.manager.is_connection_saved("home")

  @parameterized.expand([(b'{"ssid": "ho',), (b"[1, 2]",), (b"1",), (b"null",), (b"\xff\xfe",)] + [(json.dumps({**wm.NO_STATE, **bad}).encode(),) for bad in (
    {"seen": "1"}, {"seen": None}, {"seen": True}, {"ssid": 1}, {"ssid": ["home"]}, {"connected": None}, {"connected": 1}, {"ip": None}, {"metered": None},
    {"metered": 7}, {"networks": None}, {"networks": {}}, {"networks": [[]]}, {"networks": [None]}, {"networks": ["home"]}, {"networks": [ap("home")[:3]]},
    {"networks": [["1", None, "", "home"]]}, {"networks": [["1", "strong", "", "home"]]}, {"networks": [["1", "-50", None, "home"]]},
    {"networks": [ap("other"), ["1", "-50", "", None]]}, {"saved": None}, {"saved": [1]}, {"wrong_password": 0}, {"hotspot": "no"}, {"hotspot_password": None},
  )])
  def test_not_a_state(self, data):
    self.start(ssid="home", connected=True, saved=["home"])
    assert self.networkd.socket is not None
    self.networkd.socket.states.append(data)
    self.manager.process_callbacks()
    self.manager.process_callbacks()
    assert self.networkd.requests == [["active", True]]  # a new connection
    self.publish()
    assert self.manager.connected_ssid == "home"

  def test_a_bad_state_changes_nothing(self):
    self.start(networks=[ap("home")], saved=["home"])
    self.manager.activate_connection("home")
    self.networkd.publish(ssid="home", connected=True, networks=None)
    self.manager.process_callbacks()
    assert [n.ssid for n in self.manager.networks] == ["home"]
    assert self.manager.connected_ssid is None and self.manager.is_connection_saved("home")

  def test_never_a_state(self):
    self.manager.connect_to_network("home", "password")
    for _ in range(30):
      self.now += 1
      self.manager.process_callbacks()
      if self.manager._sock is not None and self.networkd.socket is not None:
        self.networkd.socket.states.append(b"{")
    assert self.manager.get_error_for_ssid("home") == WifiError.UNAVAILABLE


@unittest.skipUnless(sys.platform == "linux", "SOCK_SEQPACKET")
class TestRealSocket(NetworkdTestCase):
  def setup_method(self):
    super().openpilot_setup_method()
    path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "socket"
    self.listener = self.enterContext(socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET))
    self.listener.bind(str(path))
    self.listener.listen()
    self.listener.settimeout(5)
    self.enterContext(mock.patch.object(wm, "socket", socket))
    self.enterContext(mock.patch.object(wm, "SOCKET", path))

  def accept(self) -> socket.socket:
    conn = self.enterContext(self.listener.accept()[0])
    conn.settimeout(5)
    return conn

  def answer(self, conn: socket.socket, seen: int, **state):
    conn.send(json.dumps({**self.networkd.state, **state, "seen": seen}).encode())

  @parameterized.expand([(answered, unread, by_request) for answered in (True, False) for unread in (True, False) for by_request in (True, False)])
  def test_forget_when_networkd_goes_away(self, answered, unread, by_request):
    self.manager.process_callbacks()
    conn = self.accept()
    assert json.loads(conn.recv(65536)) == ["active", True]
    self.answer(conn, 1, saved=["home"])
    self.manager.process_callbacks()
    assert self.manager.is_connection_saved("home")

    self.manager.forget_connection("home")
    assert json.loads(conn.recv(65536)) == ["forget", "home"]
    if answered:
      self.answer(conn, 2)
    self.manager.set_active(False)
    if not unread:  # closing with something unread resets the connection
      conn.recv(65536)
    conn.close()

    if by_request:
      self.manager.set_active(True)
    for _ in range(2):
      self.manager.process_callbacks()
    conn = self.accept()
    requests = [json.loads(conn.recv(65536)) for _ in range((not answered) + 1 + by_request)]
    assert requests == [["active", by_request]] + [["forget", "home"]] * (not answered) + [["active", True]] * by_request
    conn.setblocking(False)
    with self.assertRaises(BlockingIOError):
      conn.recv(65536)


class TestScan(NetworkdTestCase):
  def test_states(self):
    self.start()
    assert self.manager.scan_state == ScanState.SCANNING
    self.publish(networks=[ap("home")])
    assert self.manager.scan_state == ScanState.READY

  def test_nothing_around(self):
    self.start()
    self.now += wm.SCAN_TIMEOUT + 1
    assert self.manager.scan_state == ScanState.READY
    self.manager.set_active(False)
    self.manager.set_active(True)
    assert self.manager.scan_state == ScanState.SCANNING

  def test_every_state_updates_the_ui_once(self):
    self.start()
    self.shown.clear()
    networks = [ap(f"net {i}", -40 - i % 60) for i in range(100)]
    self.publish(networks=networks)
    assert [len(n) for n in self.shown] == [100]
    self.manager.process_callbacks()
    assert len(self.shown) == 1
    assert self.networkd.requests == []

  def test_order(self):
    self.start(networks=[ap("b", -60), ap("a", -60), ap("strong", -40), ap("saved", -90), ap("current", -95)], saved=["saved", "current"],
               ssid="current", connected=True)
    assert [n.ssid for n in self.manager.networks] == ["current", "saved", "strong", "a", "b"]


class TestHiddenNetworks(NetworkdTestCase):
  def hidden(self, ssid: str = "secret") -> Network | None:
    return next((n for n in self.manager.networks if n.ssid == ssid), None)

  def test_shown_while_connecting_and_after(self):
    self.start()
    self.shown.clear()
    self.manager.connect_to_network("secret", "password", hidden=True)
    assert self.networkd.requests == [["connect", "secret", "password", True]]
    assert [[n.ssid for n in networks] for networks in self.shown] == [["secret"]]
    assert self.hidden() == Network("secret", 100, SecurityType.WPA, False, is_hidden=True)
    assert self.manager.wifi_state == WifiState("secret", CONNECTING, hidden=True)
    self.connected("secret", saved=["secret"])
    self.failed()
    assert self.hidden() is not None  # it's saved

  def test_retry_is_hidden_too(self):
    self.start()
    self.manager.connect_to_network("secret", "wrong one", hidden=True)
    self.failed(wrong_password="secret")
    assert self.manager.get_error_for_ssid("secret") == WifiError.WRONG_PASSWORD
    assert self.hidden() is not None
    self.manager.connect_to_network("secret", "the right one")
    assert self.networkd.requests[-1] == ["connect", "secret", "the right one", True]

  def test_open(self):
    self.start()
    self.manager.connect_to_network("secret", "", hidden=True)
    network = self.hidden()
    assert network is not None and network.security_type == SecurityType.OPEN

  def test_scan_result_wins(self):
    self.start()
    self.manager.connect_to_network("secret", "password", hidden=True)
    self.connected("secret", networks=[ap("secret", -70)])
    assert self.manager.networks == [Network("secret", 50, SecurityType.WPA, False)]

  @parameterized.expand([("scanned", [ap("home")]), ("no_scan_since", [])])
  def test_forgotten(self, _name, networks):
    self.start()
    self.manager.connect_to_network("secret", "wrong one", hidden=True)
    self.failed(wrong_password="secret", networks=networks)
    self.manager.forget_connection("secret")
    self.publish()
    assert self.hidden() is None
    self.manager.connect_to_network("secret", "password")
    assert self.networkd.requests[-1] == ["connect", "secret", "password", False]

  @parameterized.expand([("gone", [], False), ("still_saved", ["secret"], True)])
  def test_after_a_forget_that_took_too_long(self, _name, saved, hidden):
    self.start()
    self.manager.connect_to_network("secret", "wrong one", hidden=True)
    self.failed(wrong_password="secret")
    self.manager.forget_connection("secret")
    self.publish()
    self.now += wm.FORGET_TIMEOUT + 1
    self.publish(saved=saved)
    assert self.events[-1] == ("forget_failed", "secret")
    self.manager.connect_to_network("secret", "password")
    assert self.networkd.requests[-1] == ["connect", "secret", "password", hidden]


class TestSettings(NetworkdTestCase):
  def test_tethering(self):
    self.start(ssid="home", connected=True, saved=["home"])
    self.manager.set_ipv4_forward(True)
    self.manager.set_tethering_active(True)
    assert self.networkd.requests == [["hotspot", True, TETHERING_SSID, True]]
    assert self.manager.is_tethering_active()
    assert self.manager.wifi_state == WifiState(TETHERING_SSID, CONNECTING)
    self.publish(ssid=TETHERING_SSID, hotspot=True, connected=True, ip="192.168.43.1")
    assert self.events == [("activated",), ("settings_updated",)]
    assert self.manager.networks[0] == Network(TETHERING_SSID, 100, SecurityType.WPA, True)

    self.events.clear()
    self.manager.set_tethering_active(False)
    assert self.networkd.requests[-1] == ["hotspot", False, TETHERING_SSID, True]
    self.failed(hotspot=False)
    assert self.events == [("disconnected",), ("settings_updated",)]

  def test_tethering_fails_at_once(self):
    self.start()
    self.manager.set_tethering_active(True)
    self.failed(hotspot=False)
    assert self.events[1:] == [("settings_error", "tethering_active"), ("settings_updated",)]
    assert not self.manager.is_tethering_active()

  def test_tethering_fails_later(self):
    self.start()
    self.manager.set_tethering_active(True)
    self.publish(ssid=TETHERING_SSID, hotspot=True)
    assert self.events == [("settings_updated",)]
    self.events.clear()
    self.failed(hotspot=False)
    assert self.events == [("disconnected",), ("settings_error", "tethering_active"), ("settings_updated",)]

  def test_joining_a_network_ends_tethering(self):
    self.start(ssid=TETHERING_SSID, hotspot=True, connected=True, saved=["home"])
    self.manager.activate_connection("home")
    assert not self.manager.is_tethering_active()
    self.connected("home", hotspot=False)
    assert self.events == [("activated",)]  # not a failure

  def test_tethering_ends_an_attempt(self):
    self.start()
    self.manager.connect_to_network("home", "password")
    self.manager.set_tethering_active(True)
    self.publish(ssid=TETHERING_SSID, hotspot=True, connected=True)
    assert self.manager.wifi_state.error == WifiError.NONE

  @parameterized.expand([(True,), (False,)])
  def test_password(self, accepted):
    self.start()
    self.manager.set_tethering_password("a new password")
    assert self.networkd.requests == [["hotspot_password", TETHERING_SSID, "a new password"]]
    self.publish(hotspot_password="a new password" if accepted else "a custom one")
    assert self.manager.tethering_password == ("a new password" if accepted else "a custom one")
    assert [e for e in self.events if e[0].startswith("settings")] == \
           ([] if accepted else [("settings_error", "tethering_password")]) + [("settings_updated",)]

  @parameterized.expand([(True,), (False,)])
  def test_metered(self, accepted):
    self.start(ssid="home", connected=True, saved=["home"])
    self.manager.set_current_network_metered(MeteredType.YES)
    assert self.networkd.requests == [["metered", "home", 1]]
    self.publish(metered=1 if accepted else 0)
    assert self.manager.current_network_metered == (MeteredType.YES if accepted else MeteredType.UNKNOWN)
    assert self.events == ([] if accepted else [("settings_error", "network_metered")]) + [("settings_updated",)]

  def test_settings_are_answered_when_networkd_is_gone(self):
    self.start(ssid="home", connected=True, saved=["home"])
    self.networkd.hang_up()
    self.networkd.up = False
    self.manager.set_current_network_metered(MeteredType.NO)
    self.manager.process_callbacks()
    assert ("settings_error", "network_metered") not in self.events  # it may be restarting
    self.now += 11
    self.manager.process_callbacks()
    assert self.events[-2:] == [("settings_error", "network_metered"), ("settings_updated",)]


if __name__ == "__main__":
  unittest.main()
