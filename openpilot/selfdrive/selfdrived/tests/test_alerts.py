import copy
import json
import os
import random

from openpilot.common.test import OpenpilotTestCase
from openpilot.cereal import log
from opendbc.car.structs import car
from openpilot.cereal.messaging import SubMaster
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.selfdrive.selfdrived.events import Alert, EVENTS, ET, EventName, Priority
from openpilot.selfdrive.selfdrived.alertmanager import set_offroad_alert
from openpilot.selfdrive.test.process_replay.process_replay import CONFIGS

AlertSize = log.SelfdriveState.AlertSize

OFFROAD_ALERTS_PATH = os.path.join(BASEDIR, "openpilot/selfdrive/selfdrived/alerts_offroad.json")

# TODO: add callback alerts
ALERTS = []
for event_types in EVENTS.values():
  for alert in event_types.values():
    ALERTS.append(alert)


class TestAlerts(OpenpilotTestCase):

  @classmethod
  def setup_class(cls):
    with open(OFFROAD_ALERTS_PATH) as f:
      cls.offroad_alerts = json.loads(f.read())

      # Create fake objects for callback
      cls.CS = car.CarState.new_message()
      cls.CP = car.CarParams.new_message()
      cfg = [c for c in CONFIGS if c.proc_name == 'selfdrived'][0]
      cls.sm = SubMaster(cfg.pubs)

  def test_events_defined(self):
    # Ensure all events in capnp schema are defined in events.py
    events = log.OnroadEvent.EventName.schema.enumerants

    for name, e in events.items():
      if not name.endswith("DEPRECATED"):
        fail_msg = f"{name} @{e} not in EVENTS"
        assert e in EVENTS.keys(), fail_msg

  def test_alert_sanity_check(self):
    for event_types in EVENTS.values():
      for event_type, a in event_types.items():
        # TODO: add callback alerts
        if not isinstance(a, Alert):
          continue

        if a.alert_size == AlertSize.none:
          assert len(a.alert_text_1) == 0
          assert len(a.alert_text_2) == 0
        elif a.alert_size == AlertSize.small:
          assert len(a.alert_text_1) > 0
          assert len(a.alert_text_2) == 0
        elif a.alert_size == AlertSize.mid:
          assert len(a.alert_text_1) > 0
          assert len(a.alert_text_2) > 0
        else:
          assert len(a.alert_text_1) > 0

        assert a.duration >= 0.

        if event_type not in (ET.WARNING, ET.PERMANENT, ET.PRE_ENABLE):
          assert a.creation_delay == 0.

  def test_offroad_alerts(self):
    params = Params()
    for a in self.offroad_alerts:
      # set the alert
      alert = copy.copy(self.offroad_alerts[a])
      set_offroad_alert(a, True)
      alert['extra'] = ''
      assert alert == params.get(a)

      # then delete it
      set_offroad_alert(a, False)
      assert params.get(a) is None

  def test_offroad_alerts_extra_text(self):
    params = Params()
    for i in range(50):
      # set the alert
      a = random.choice(list(self.offroad_alerts))
      alert = self.offroad_alerts[a]
      set_offroad_alert(a, True, extra_text="a"*i)

      written_alert = params.get(a)
      assert "a"*i == written_alert['extra']
      assert alert["text"] == written_alert['text']

  def _assert_alert_text_valid(self, alert: Alert):
    if alert.alert_size == AlertSize.none:
      assert len(alert.alert_text_1) == 0
      assert len(alert.alert_text_2) == 0
    elif alert.alert_size == AlertSize.small:
      assert len(alert.alert_text_1) > 0
      assert len(alert.alert_text_2) == 0
    elif alert.alert_size == AlertSize.mid:
      assert len(alert.alert_text_1) > 0
      assert len(alert.alert_text_2) > 0
    else:
      assert len(alert.alert_text_1) > 0

  def test_process_not_running_alerts(self):
    event_map = EVENTS[EventName.processNotRunning]
    assert ET.IMMEDIATE_DISABLE in event_map
    assert ET.SOFT_DISABLE not in event_map
    assert ET.PERMANENT in event_map
    assert ET.NO_ENTRY in event_map

    imm_alert = event_map[ET.IMMEDIATE_DISABLE]
    assert isinstance(imm_alert, Alert)
    assert imm_alert.priority == Priority.HIGHEST
    self._assert_alert_text_valid(imm_alert)

    # Empty process list must fall back to non-empty reboot guidance
    sm_empty = SubMaster(['managerState'])
    for et, expected_priority in ((ET.NO_ENTRY, Priority.HIGH), (ET.PERMANENT, Priority.MID)):
      cb = event_map[et]
      assert not isinstance(cb, Alert)
      alert = cb(self.CP, self.CS, sm_empty, False, 100, log.LongitudinalPersonality.standard)
      assert alert.priority == expected_priority
      self._assert_alert_text_valid(alert)
      assert "reboot" in alert.alert_text_2.lower()

    # Populated process list should hide raw daemon names by default and include them in debug mode
    sm_pop = SubMaster(['managerState'])
    ms = log.ManagerState.new_message()
    specs = [
      ("controlsd", False, True),
      ("modeld", False, True),
      ("ui", True, True),
      ("updated", False, False),
    ]
    procs = []
    for name, running, should_run in specs:
      p = log.ManagerState.ProcessState.new_message()
      p.name = name
      p.running = running
      p.shouldBeRunning = should_run
      procs.append(p)
    ms.processes = procs
    sm_pop.data['managerState'] = ms

    for et, expected_priority in ((ET.NO_ENTRY, Priority.HIGH), (ET.PERMANENT, Priority.MID)):
      cb = event_map[et]
      assert not isinstance(cb, Alert)

      default_alert = cb(self.CP, self.CS, sm_pop, False, 100, log.LongitudinalPersonality.standard)
      assert default_alert.priority == expected_priority
      self._assert_alert_text_valid(default_alert)
      combined_default = f"{default_alert.alert_text_1} {default_alert.alert_text_2}".lower()
      assert "controlsd" not in combined_default
      assert "modeld" not in combined_default
      assert "reboot" in combined_default

      debug_alert = cb(self.CP, self.CS, sm_pop, False, 100, log.LongitudinalPersonality.standard, True)
      assert debug_alert.priority == expected_priority
      self._assert_alert_text_valid(debug_alert)
      assert "controlsd" in debug_alert.alert_text_2
      assert "modeld" in debug_alert.alert_text_2
      assert "ui" not in debug_alert.alert_text_2
      assert "updated" not in debug_alert.alert_text_2
      assert "reboot" in debug_alert.alert_text_2.lower()

  def test_daemon_error_alerts(self):
    sm = SubMaster(['vehicleParameters'])
    vp = log.Event.new_message(vehicleParameters={}).vehicleParameters
    vp.angleOffsetValid = True
    vp.steerRatioValid = True
    vp.stiffnessFactorValid = True
    sm.data['vehicleParameters'] = vp

    expected_debug = {
      EventName.locationdTemporaryError: "locationd",
      EventName.paramsdTemporaryError: "paramsd",
    }
    for event_name, daemon in expected_debug.items():
      for et in (ET.NO_ENTRY, ET.SOFT_DISABLE):
        entry = EVENTS[event_name][et]
        assert not isinstance(entry, Alert)
        alert = entry(self.CP, self.CS, sm, False, 100, log.LongitudinalPersonality.standard, False)
        self._assert_alert_text_valid(alert)
        combined = f"{alert.alert_text_1} {alert.alert_text_2}".lower()
        assert "locationd" not in combined
        assert "paramsd" not in combined
        assert "reboot" in combined or "wait" in combined

        debug_alert = entry(self.CP, self.CS, sm, False, 100, log.LongitudinalPersonality.standard, True)
        self._assert_alert_text_valid(debug_alert)
        combined_debug = f"{debug_alert.alert_text_1} {debug_alert.alert_text_2}".lower()
        assert daemon in combined_debug

  def test_posenet_invalid_alert(self):
    sm = SubMaster(['modelV2'])
    mv2 = log.ModelDataV2.new_message()
    mv2.velocity.x = [10.0]
    sm.data['modelV2'] = mv2

    cs = car.CarState.new_message()
    cs.vEgo = 20.0  # 10 m/s error -> 36 km/h or 22 mph

    cb = EVENTS[EventName.posenetInvalid][ET.NO_ENTRY]
    assert not isinstance(cb, Alert)

    for metric, expected_unit in ((True, "km/h"), (False, "mph")):
      default_alert = cb(self.CP, cs, sm, metric, 100, log.LongitudinalPersonality.standard, False)
      self._assert_alert_text_valid(default_alert)
      combined_default = f"{default_alert.alert_text_1} {default_alert.alert_text_2}"
      assert "posenet" not in combined_default.lower()
      assert expected_unit in combined_default
      assert "m/s" not in combined_default

      debug_alert = cb(self.CP, cs, sm, metric, 100, log.LongitudinalPersonality.standard, True)
      self._assert_alert_text_valid(debug_alert)
      combined_debug = f"{debug_alert.alert_text_1} {debug_alert.alert_text_2}"
      assert "posenet" in combined_debug.lower()
      assert expected_unit in combined_debug

    # Empty velocity (NaN error) must not raise and must preserve valid alert text
    sm_empty = SubMaster(['modelV2'])
    for debug in (False, True):
      alert = cb(self.CP, cs, sm_empty, True, 100, log.LongitudinalPersonality.standard, debug)
      self._assert_alert_text_valid(alert)

    # Soft disable alert respects ShowDebugInfo
    soft_cb = EVENTS[EventName.posenetInvalid][ET.SOFT_DISABLE]
    assert not isinstance(soft_cb, Alert)
    soft_default = soft_cb(self.CP, cs, sm, True, 100, log.LongitudinalPersonality.standard, False)
    soft_debug = soft_cb(self.CP, cs, sm, True, 100, log.LongitudinalPersonality.standard, True)
    self._assert_alert_text_valid(soft_default)
    self._assert_alert_text_valid(soft_debug)
    assert "posenet" not in soft_default.alert_text_2.lower()
    assert "posenet" in soft_debug.alert_text_2.lower()

  def test_camera_malfunction_alert(self):
    sm = SubMaster(['narrowRoadCameraState', 'cabinCameraState', 'wideRoadCameraState'])
    cb = EVENTS[EventName.cameraMalfunction][ET.PERMANENT]
    assert not isinstance(cb, Alert)

    default_alert = cb(self.CP, self.CS, sm, False, 100, log.LongitudinalPersonality.standard, False)
    self._assert_alert_text_valid(default_alert)
    assert "front camera" in default_alert.alert_text_2.lower()
    assert "driver camera" in default_alert.alert_text_2.lower()
    assert "wide camera" in default_alert.alert_text_2.lower()
    assert "reboot" in default_alert.alert_text_2.lower()
    assert "narrowRoadCamera" not in default_alert.alert_text_2
    assert "cabinCamera" not in default_alert.alert_text_2
    assert "wideRoadCamera" not in default_alert.alert_text_2

    debug_alert = cb(self.CP, self.CS, sm, False, 100, log.LongitudinalPersonality.standard, True)
    self._assert_alert_text_valid(debug_alert)
    assert "narrowRoadCamera" in debug_alert.alert_text_2
    assert "cabinCamera" in debug_alert.alert_text_2
    assert "wideRoadCamera" in debug_alert.alert_text_2

  def test_comm_issue_alert(self):
    sm = SubMaster(['modelV2', 'controlsState'])
    cb = EVENTS[EventName.commIssue][ET.NO_ENTRY]
    assert not isinstance(cb, Alert)

    default_alert = cb(self.CP, self.CS, sm, False, 100, log.LongitudinalPersonality.standard, False)
    self._assert_alert_text_valid(default_alert)
    combined_default = f"{default_alert.alert_text_1} {default_alert.alert_text_2}".lower()
    assert "modelv2" not in combined_default
    assert "controlsstate" not in combined_default
    assert "reboot" in combined_default or "wait" in combined_default

    debug_alert = cb(self.CP, self.CS, sm, False, 100, log.LongitudinalPersonality.standard, True)
    self._assert_alert_text_valid(debug_alert)
    assert "modelV2" in debug_alert.alert_text_2
    assert "controlsState" in debug_alert.alert_text_2

    # All-healthy service list in debug mode still satisfies AlertSize invariants
    sm_healthy = SubMaster(['modelV2'])
    sm_healthy.alive['modelV2'] = True
    sm_healthy.valid['modelV2'] = True
    sm_healthy.freq_ok['modelV2'] = True
    debug_empty = cb(self.CP, self.CS, sm_healthy, False, 100, log.LongitudinalPersonality.standard, True)
    self._assert_alert_text_valid(debug_empty)

  def test_callback_alerts_sanity_check(self):
    ad = log.Event.new_message(alertDebug={}).alertDebug
    ad.alertText1 = "Maneuver Active"
    self.sm.data['alertDebug'] = ad

    for show_debug_info in (False, True):
      for event_types in EVENTS.values():
        for event_type, a in event_types.items():
          if isinstance(a, Alert):
            continue
          alert = a(self.CP, self.CS, self.sm, False, 100, log.LongitudinalPersonality.standard, show_debug_info)
          self._assert_alert_text_valid(alert)
          assert alert.duration >= 0.
          if event_type not in (ET.WARNING, ET.PERMANENT, ET.PRE_ENABLE):
            assert alert.creation_delay == 0.

  def test_offroad_alerts_driver_copy(self):
    for key, alert in self.offroad_alerts.items():
      text = alert["text"].lower()
      assert "pull request" not in text, f"{key} contains pull request jargon"
      assert "chestnut" not in text, f"{key} contains Chestnut codename"
      assert "actuation" not in text, f"{key} contains raw actuation wording"

    from openpilot.selfdrive.selfdrived.helpers import ExcessiveActuationType
    from openpilot.selfdrive.selfdrived.selfdrived import EXCESSIVE_ACTUATION_LABELS
    assert EXCESSIVE_ACTUATION_LABELS[ExcessiveActuationType.LATERAL] == "steering"
    assert EXCESSIVE_ACTUATION_LABELS[ExcessiveActuationType.LONGITUDINAL] == "acceleration"

    from openpilot.system.hardware.chestnut.status import ChestnutStatus
    for power_lost, power_restored, power_unavailable in (
      (False, False, False),
      (True, True, False),
      (True, False, True),
      (True, False, False),
    ):
      status = ChestnutStatus()
      status.pcie_failed = True
      status.power_lost = power_lost
      status.power_restored = power_restored
      status.power_unavailable = power_unavailable
      captured: dict[str, tuple[bool, str | None]] = {}
      status.update(True, "release", [], False, False, None, None, lambda k, v, extra=None, out=captured: out.__setitem__(k, (v, extra)))
      active, extra_msg = captured["Offroad_ChestnutPcieUnavailable"]
      assert active
      assert extra_msg and "chestnut" not in extra_msg.lower()
