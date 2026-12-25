import copy
import json
import random
import threading
from unittest.mock import MagicMock

from openpilot.cereal import log
from openpilot.cereal.messaging import SubMaster
from opendbc.car.structs import car
from openpilot.common.params import ParamKeyFlag, Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.selfdrived.events import (
  Alert,
  AlertSize,
  AlertStatus,
  AudibleAlert,
  EmptyAlert,
  ET,
  EVENTS,
  Events,
  EventName,
  Priority,
  VisualAlert,
)
from openpilot.selfdrive.selfdrived.alertmanager import (
  ALERT_HISTORY_DEDUP_FRAMES,
  AlertManager,
  MAX_RECENT_DRIVING_ALERTS,
  MAX_RECENT_DRIVING_ALERTS_BYTES,
  RECENT_DRIVING_ALERTS_KEY,
  append_recent_driving_alerts,
  should_persist_alert,
)
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.selfdrived.state import StateMachine

State = log.SelfdriveState.OpenpilotState


class TestAlertManager(OpenpilotTestCase):

  def _make_callback_args(self, stopped_processes: list[str] | None = None):
    CP = car.CarParams.new_message()
    CS = car.CarState.new_message()
    sm = SubMaster(['managerState'])
    ms = log.ManagerState.new_message()
    procs = []
    for name in (stopped_processes or []):
      p = log.ManagerState.ProcessState.new_message()
      p.name = name
      p.running = False
      p.shouldBeRunning = True
      procs.append(p)
    ms.processes = procs
    sm.data['managerState'] = ms
    return [CP, CS, sm, False, 100, log.LongitudinalPersonality.standard]

  def _create_alert(self, event_name: int, event_type: str, callback_args=None) -> Alert:
    events = Events()
    events.add(event_name)
    events.event_counters[event_name] = 200
    alerts = events.create_alerts([event_type], callback_args or self._make_callback_args(['controlsd']))
    assert len(alerts) == 1
    return alerts[0]

  def test_duration(self):
    """
      Enforce that an alert lasts for max(alert duration, duration the alert is added)
    """
    for duration in range(1, 100):
      alert = None
      while not isinstance(alert, Alert):
        event = random.choice([e for e in EVENTS.values() if len(e)])
        alert = random.choice(list(event.values()))

      alert = copy.copy(alert)
      alert.duration = duration

      # check two cases:
      # - alert is added to AM for <= the alert's duration
      # - alert is added to AM for > alert's duration
      for greater in (True, False):
        if greater:
          add_duration = duration + random.randint(1, 10)
        else:
          add_duration = random.randint(1, duration)
        show_duration = max(duration, add_duration)

        AM = AlertManager()
        for frame in range(duration+10):
          if frame < add_duration:
            AM.add_many(frame, [alert, ])
          AM.process_alerts(frame, set())

          shown = AM.current_alert != EmptyAlert
          should_show = frame <= show_duration
          assert shown == should_show, f"{frame=} {add_duration=} {duration=}"

      # check one case:
      # - if alert is re-added to AM before it ends the duration is extended
      if duration > 1:
        AM = AlertManager()
        show_duration = duration * 2
        for frame in range(duration * 2 + 10):
          if frame == 0:
            AM.add_many(frame, [alert, ])

          if frame == duration:
            # add alert one frame before it ends
            assert AM.current_alert == alert
            AM.add_many(frame, [alert, ])
          AM.process_alerts(frame, set())

          shown = AM.current_alert != EmptyAlert
          should_show = frame <= show_duration
          assert shown == should_show, f"{frame=} {duration=}"

  def test_process_not_running_outranks_car_faults(self):
    car_faults = (EventName.steerUnavailable, EventName.accFaulted, EventName.canError)
    cb_args = self._make_callback_args(['controlsd'])

    for event_type in (ET.IMMEDIATE_DISABLE, ET.PERMANENT, ET.NO_ENTRY):
      for fault in car_faults:
        proc_alert = self._create_alert(EventName.processNotRunning, event_type, cb_args)
        fault_alert = self._create_alert(fault, event_type, cb_args)

        # Both added on the same frame in either order
        for order in ([proc_alert, fault_alert], [fault_alert, proc_alert]):
          AM = AlertManager()
          AM.add_many(10, order)
          AM.process_alerts(10, set())
          assert AM.current_alert.alert_type == proc_alert.alert_type

        # Car fault added on a later frame (newer start_frame) still loses
        AM = AlertManager()
        AM.add_many(10, [proc_alert])
        AM.process_alerts(10, set())
        AM.add_many(15, [fault_alert])
        AM.process_alerts(15, set())
        assert AM.current_alert.alert_type == proc_alert.alert_type

  def test_collision_alerts_outrank_process_not_running(self):
    collision_events = (EventName.fcw, EventName.aeb, EventName.stockAeb)
    cb_args = self._make_callback_args(['controlsd'])

    for collision in collision_events:
      for proc_et in (ET.IMMEDIATE_DISABLE, ET.PERMANENT):
        collision_alert = self._create_alert(collision, ET.PERMANENT, cb_args)
        proc_alert = self._create_alert(EventName.processNotRunning, proc_et, cb_args)

        # Both added on the same frame in either order
        for order in ([proc_alert, collision_alert], [collision_alert, proc_alert]):
          AM = AlertManager()
          AM.add_many(10, order)
          AM.process_alerts(10, set())
          assert AM.current_alert.alert_type == collision_alert.alert_type

        # processNotRunning added on a later frame (newer start_frame) still yields
        AM = AlertManager()
        AM.add_many(10, [collision_alert])
        AM.process_alerts(10, set())
        AM.add_many(15, [proc_alert])
        AM.process_alerts(15, set())
        assert AM.current_alert.alert_type == collision_alert.alert_type

  def test_engaged_crash_with_car_fault_shows_process_not_running(self):
    sm_machine = StateMachine()
    sm_machine.state = State.enabled
    events = Events()
    events.add(EventName.steerUnavailable)
    events.add(EventName.processNotRunning)

    sm_machine.update(events)
    assert sm_machine.state == State.disabled
    assert ET.IMMEDIATE_DISABLE in sm_machine.current_alert_types

    AM = AlertManager()
    alerts = events.create_alerts(sm_machine.current_alert_types, self._make_callback_args(['controlsd']))
    AM.add_many(1, alerts)
    AM.process_alerts(1, set())
    assert AM.current_alert.alert_type == "processNotRunning/immediateDisable"


class TestDrivingAlertHistory(OpenpilotTestCase):
  def _make_alert(
    self,
    *,
    alert_text_1: str = "TAKE CONTROL IMMEDIATELY",
    alert_text_2: str = "CAN Error: Check Connections",
    alert_type: str = "canError/immediateDisable",
    event_type: str = ET.IMMEDIATE_DISABLE,
    alert_status=AlertStatus.critical,
    priority: Priority = Priority.HIGHEST,
  ) -> Alert:
    alert = Alert(
      alert_text_1,
      alert_text_2,
      alert_status,
      AlertSize.full,
      priority,
      VisualAlert.steerRequired,
      AudibleAlert.warningImmediateUser,
      2.0,
    )
    alert.alert_type = alert_type
    alert.event_type = event_type
    return alert

  def test_should_persist_alert_filtering(self):
    assert should_persist_alert(self._make_alert(event_type=ET.IMMEDIATE_DISABLE, priority=Priority.HIGHEST)) is True
    assert should_persist_alert(self._make_alert(event_type=ET.SOFT_DISABLE, priority=Priority.MID)) is True
    assert should_persist_alert(self._make_alert(event_type=ET.NO_ENTRY, priority=Priority.LOW)) is True
    assert should_persist_alert(self._make_alert(event_type=ET.PERMANENT, priority=Priority.MID)) is True
    assert should_persist_alert(self._make_alert(event_type=ET.WARNING, priority=Priority.MID)) is True
    assert should_persist_alert(self._make_alert(event_type=ET.WARNING, priority=Priority.HIGH)) is True

    # Low-priority WARNING / PERMANENT and non-fault event types are ignored
    assert should_persist_alert(self._make_alert(event_type=ET.WARNING, priority=Priority.LOW)) is False
    assert should_persist_alert(self._make_alert(event_type=ET.PERMANENT, priority=Priority.LOW)) is False
    assert should_persist_alert(self._make_alert(event_type=ET.USER_DISABLE, priority=Priority.HIGH)) is False
    assert should_persist_alert(self._make_alert(event_type=ET.ENABLE, priority=Priority.HIGH)) is False
    assert should_persist_alert(EmptyAlert) is False

  def test_deduplication_within_ten_second_window(self):
    AM = AlertManager()
    alert = self._make_alert()

    # 30 seconds at 100 Hz = 3000 frames -> should record at frames 0, 1000, 2000 (3 entries max)
    for frame in range(ALERT_HISTORY_DEDUP_FRAMES * 3):
      AM.add_many(frame, [alert])

    queued = AM.drain_history_queue()
    assert len(queued) == 3
    assert all(r["alert_type"] == "canError/immediateDisable" for r in queued)
    assert all(r["alert_status"] == "critical" for r in queued)
    assert all(r["timestamp"].endswith("Z") for r in queued)
    assert AM.drain_history_queue() == []

  def test_ring_buffer_cap_truncation_and_reboot_persistence(self):
    with OpenpilotPrefix():
      params = Params()
      records = [
        {
          "alert_text_1": f"Alert {i} " + ("X" * 300),
          "alert_text_2": f"Detail {i} " + ("Y" * 300),
          "alert_type": f"event_{i}/immediateDisable",
          "event_type": ET.IMMEDIATE_DISABLE,
          "alert_status": "critical",
          "timestamp": f"2026-12-21T09:{i % 60:02d}:00Z",
          "route": "00000142",
        }
        for i in range(MAX_RECENT_DRIVING_ALERTS + 15)
      ]
      stored = append_recent_driving_alerts(params, records, current_route="00000142")
      assert len(stored) == MAX_RECENT_DRIVING_ALERTS
      assert stored[0]["alert_type"] == "event_15/immediateDisable"
      assert stored[-1]["alert_type"] == f"event_{MAX_RECENT_DRIVING_ALERTS + 14}/immediateDisable"
      assert len(stored[0]["alert_text_1"]) <= 160
      assert len(stored[0]["alert_text_2"]) <= 160
      payload_bytes = len(json.dumps(stored, separators=(",", ":")).encode("utf-8"))
      assert payload_bytes <= MAX_RECENT_DRIVING_ALERTS_BYTES

      # Survives full reboot (manager start) and onroad/offroad transitions
      params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
      params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)
      params.clear_all(ParamKeyFlag.CLEAR_ON_OFFROAD_TRANSITION)
      persisted = params.get(RECENT_DRIVING_ALERTS_KEY)
      assert isinstance(persisted, list)
      assert len(persisted) == MAX_RECENT_DRIVING_ALERTS

  def test_append_recovers_from_malformed_existing_json(self):
    with OpenpilotPrefix():
      params = Params()
      # Write corrupt raw bytes directly to the param file
      param_path = params.get_param_path(RECENT_DRIVING_ALERTS_KEY)
      with open(param_path, "wb") as f:
        f.write(b"{not valid json")

      stored = append_recent_driving_alerts(
        params,
        [{
          "alert_text_1": "openpilot Unavailable",
          "alert_text_2": "Brake Pressed",
          "alert_type": "pedalPressed/noEntry",
          "event_type": ET.NO_ENTRY,
          "alert_status": "normal",
          "timestamp": "2026-12-21T09:42:00Z",
          "route": "",
        }],
        current_route="00000142",
      )
      assert len(stored) == 1
      assert stored[0]["route"] == "00000142"
      assert params.get(RECENT_DRIVING_ALERTS_KEY) == stored

  def test_selfdrived_flushes_history_in_params_thread_only(self):
    with OpenpilotPrefix():
      params = Params()
      params.put("CurrentRoute", "00000199", block=True)

      sd = SelfdriveD.__new__(SelfdriveD)
      sd.params = params
      sd.AM = AlertManager()
      sd.personality = log.LongitudinalPersonality.standard
      sd._personality_param = sd.personality

      alert = self._make_alert(
        alert_text_1="openpilot Unavailable",
        alert_text_2="Brake Pressed",
        alert_type="pedalPressed/noEntry",
        event_type=ET.NO_ENTRY,
        alert_status=AlertStatus.normal,
        priority=Priority.LOW,
      )
      sd.AM.add_many(10, [alert])
      # Adding alert on 100 Hz thread must NOT write to Params synchronously
      assert params.get(RECENT_DRIVING_ALERTS_KEY) is None

      evt = threading.Event()
      evt.set()  # Exits loop immediately and runs final flush
      sd.params_thread(evt)

      persisted = params.get(RECENT_DRIVING_ALERTS_KEY)
      assert isinstance(persisted, list)
      assert len(persisted) == 1
      assert persisted[0]["alert_type"] == "pedalPressed/noEntry"
      assert persisted[0]["route"] == "00000199"

      # Verify no Params calls happen when queue is empty
      mock_params = MagicMock()
      sd.params = mock_params
      sd._flush_alert_history()
      mock_params.get.assert_not_called()
      mock_params.put.assert_not_called()


