from openpilot.common.test import OpenpilotTestCase
from openpilot.cereal import log
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.selfdrived.state import StateMachine, SOFT_DISABLE_TIME
from openpilot.selfdrive.selfdrived.events import Events, ET, EVENTS, EventName, NormalPermanentAlert

State = log.SelfdriveState.OpenpilotState

# The event types that maintain the current state
MAINTAIN_STATES = {State.enabled: (None,), State.disabled: (None,), State.softDisabling: (ET.SOFT_DISABLE,),
                   State.preEnabled: (ET.PRE_ENABLE,), State.overriding: (ET.OVERRIDE_LATERAL, ET.OVERRIDE_LONGITUDINAL),
                   State.lateralOnly: (None,)}
ALL_STATES = tuple(State.schema.enumerants.values())
# The event types checked in DISABLED section of state machine
ENABLE_EVENT_TYPES = (ET.ENABLE, ET.PRE_ENABLE, ET.OVERRIDE_LATERAL, ET.OVERRIDE_LONGITUDINAL)


def make_event(event_types: list[str | None]):
  EVENTS[0] = {}
  for ev in event_types:
    if ev is not None:
      EVENTS[0][ev] = NormalPermanentAlert("alert")
  return 0


class TestStateMachine(OpenpilotTestCase):
  def setup_method(self):
    self.events = Events()
    self.state_machine = StateMachine()
    self.state_machine.soft_disable_timer = int(SOFT_DISABLE_TIME / DT_CTRL)

  def test_immediate_disable(self):
    for state in ALL_STATES:
      for et in MAINTAIN_STATES[state]:
        self.events.add(make_event([et, ET.IMMEDIATE_DISABLE]))
        self.state_machine.state = state
        self.state_machine.update(self.events, allow_lateral_only=(state == State.lateralOnly))
        assert State.disabled == self.state_machine.state
        self.events.clear()

  def test_user_disable(self):
    for state in ALL_STATES:
      for et in MAINTAIN_STATES[state]:
        self.events.add(make_event([et, ET.USER_DISABLE]))
        self.state_machine.state = state
        self.state_machine.update(self.events)
        assert State.disabled == self.state_machine.state
        self.events.clear()

  def test_soft_disable(self):
    for state in ALL_STATES:
      if state == State.preEnabled:  # preEnabled considers NO_ENTRY instead
        continue
      for et in MAINTAIN_STATES[state]:
        self.events.add(make_event([et, ET.SOFT_DISABLE]))
        self.state_machine.state = state
        self.state_machine.update(self.events, allow_lateral_only=(state == State.lateralOnly))
        assert self.state_machine.state == (State.disabled if state == State.disabled else State.softDisabling)
        self.events.clear()

  def test_soft_disable_timer(self):
    self.state_machine.state = State.enabled
    self.events.add(make_event([ET.SOFT_DISABLE]))
    self.state_machine.update(self.events)
    for _ in range(int(SOFT_DISABLE_TIME / DT_CTRL)):
      assert self.state_machine.state == State.softDisabling
      self.state_machine.update(self.events)

    assert self.state_machine.state == State.disabled

  def test_no_entry(self):
    # Make sure noEntry keeps us disabled
    for et in ENABLE_EVENT_TYPES:
      self.events.add(make_event([ET.NO_ENTRY, et]))
      self.state_machine.update(self.events)
      assert self.state_machine.state == State.disabled
      self.events.clear()

  def test_no_entry_pre_enable(self):
    # preEnabled with noEntry event
    self.state_machine.state = State.preEnabled
    self.events.add(make_event([ET.NO_ENTRY, ET.PRE_ENABLE]))
    self.state_machine.update(self.events)
    assert self.state_machine.state == State.preEnabled

  def test_maintain_states(self):
    # Given current state's event type, we should maintain state
    for state in ALL_STATES:
      for et in MAINTAIN_STATES[state]:
        self.state_machine.state = state
        self.events.add(make_event([et]))
        self.state_machine.update(self.events, allow_lateral_only=(state == State.lateralOnly))
        assert self.state_machine.state == state
        self.events.clear()

  def test_lateral_only_user_disable_transitions(self):
    for event_name in (EventName.pedalPressed, EventName.buttonCancel, EventName.pcmDisable):
      self.state_machine.state = State.enabled
      self.events.clear()
      self.events.add(event_name)
      enabled, active = self.state_machine.update(self.events, allow_lateral_only=True)
      assert self.state_machine.state == State.lateralOnly
      assert not enabled
      assert not active
      assert ET.USER_DISABLE in self.state_machine.current_alert_types

      # Staying in lateralOnly on subsequent frames does not re-emit USER_DISABLE
      enabled, active = self.state_machine.update(self.events, allow_lateral_only=True)
      assert self.state_machine.state == State.lateralOnly
      assert not enabled
      assert not active
      assert ET.USER_DISABLE not in self.state_machine.current_alert_types

  def test_lateral_only_blocked_for_critical_user_disables(self):
    for event_name in (EventName.wrongCarMode, EventName.parkBrake, EventName.reverseGear, EventName.steerDisengage):
      self.state_machine.state = State.enabled
      self.events.clear()
      self.events.add(EventName.pedalPressed)
      self.events.add(event_name)
      enabled, active = self.state_machine.update(self.events, allow_lateral_only=True)
      assert self.state_machine.state == State.disabled
      assert not enabled
      assert not active

  def test_lateral_only_disabled_when_allowance_drops(self):
    self.state_machine.state = State.lateralOnly
    self.events.clear()
    enabled, active = self.state_machine.update(self.events, allow_lateral_only=False)
    assert self.state_machine.state == State.disabled
    assert not enabled
    assert not active

  def test_lateral_only_soft_disable_timeout_and_recovery(self):
    # Recovery returns to lateralOnly without enabling longitudinal
    self.state_machine.state = State.lateralOnly
    self.events.clear()
    self.events.add(make_event([ET.SOFT_DISABLE]))
    enabled, active = self.state_machine.update(self.events, allow_lateral_only=True)
    assert self.state_machine.state == State.softDisabling
    assert not enabled
    assert active

    self.events.clear()
    enabled, active = self.state_machine.update(self.events, allow_lateral_only=True)
    assert self.state_machine.state == State.lateralOnly
    assert not enabled
    assert not active

    # Timeout transitions to disabled
    self.events.add(make_event([ET.SOFT_DISABLE]))
    self.state_machine.update(self.events, allow_lateral_only=True)
    for _ in range(int(SOFT_DISABLE_TIME / DT_CTRL)):
      assert self.state_machine.state == State.softDisabling
      self.state_machine.update(self.events, allow_lateral_only=True)
    assert self.state_machine.state == State.disabled

  def test_lateral_only_reengage(self):
    self.state_machine.state = State.lateralOnly
    self.events.clear()
    self.events.add(EventName.pcmEnable)
    enabled, active = self.state_machine.update(self.events, allow_lateral_only=True)
    assert self.state_machine.state == State.enabled
    assert enabled
    assert active
    assert ET.ENABLE in self.state_machine.current_alert_types
