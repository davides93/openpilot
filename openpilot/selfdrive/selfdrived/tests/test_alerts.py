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

    # Populated process list should include only stopped processes with shouldBeRunning=True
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
      alert = cb(self.CP, self.CS, sm_pop, False, 100, log.LongitudinalPersonality.standard)
      assert alert.priority == expected_priority
      self._assert_alert_text_valid(alert)
      assert "controlsd" in alert.alert_text_2
      assert "modeld" in alert.alert_text_2
      assert "ui" not in alert.alert_text_2
      assert "updated" not in alert.alert_text_2
      assert "reboot" in alert.alert_text_2.lower()

  def test_daemon_error_alerts(self):
    sm = SubMaster(['vehicleParameters'])
    vp = log.Event.new_message(vehicleParameters={}).vehicleParameters
    vp.angleOffsetValid = True
    vp.steerRatioValid = True
    vp.stiffnessFactorValid = True
    sm.data['vehicleParameters'] = vp

    for event_name in (EventName.locationdTemporaryError, EventName.paramsdTemporaryError):
      for et in (ET.NO_ENTRY, ET.SOFT_DISABLE):
        entry = EVENTS[event_name][et]
        alert = entry if isinstance(entry, Alert) else entry(self.CP, self.CS, sm, False, 100, log.LongitudinalPersonality.standard)
        self._assert_alert_text_valid(alert)
        combined = f"{alert.alert_text_1} {alert.alert_text_2}".lower()
        assert "locationd" not in combined
        assert "paramsd" not in combined
        assert "reboot" in combined or "wait" in combined
