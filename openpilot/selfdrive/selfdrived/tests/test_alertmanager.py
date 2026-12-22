import copy
import random

from openpilot.cereal import log
from openpilot.cereal.messaging import SubMaster
from opendbc.car.structs import car
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.selfdrived.events import Alert, EmptyAlert, ET, EVENTS, Events, EventName
from openpilot.selfdrive.selfdrived.alertmanager import AlertManager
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

