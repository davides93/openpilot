from openpilot.cereal import log
from openpilot.selfdrive.selfdrived.events import Events, ET, EVENTS, EventName
from openpilot.common.realtime import DT_CTRL

State = log.SelfdriveState.OpenpilotState

SOFT_DISABLE_TIME = 3  # seconds
ACTIVE_STATES = (State.enabled, State.softDisabling, State.overriding)
ENABLED_STATES = (State.preEnabled, *ACTIVE_STATES)
LATERAL_ONLY_USER_DISABLE_EVENTS = (
  EventName.pedalPressed,
  EventName.buttonCancel,
  EventName.pcmDisable,
)


def _only_lateral_user_disable(events: Events) -> bool:
  user_disable_events = [e for e in events.names if ET.USER_DISABLE in EVENTS.get(e, {})]
  return bool(user_disable_events) and all(e in LATERAL_ONLY_USER_DISABLE_EVENTS for e in user_disable_events)


class StateMachine:
  def __init__(self):
    self.current_alert_types = [ET.PERMANENT]
    self.state = State.disabled
    self.soft_disable_timer = 0
    self._soft_disable_from_lateral_only = False
    self._user_disables: set[int] = set()

  @property
  def lateral_only_steering(self) -> bool:
    """Steering only, or the warning that ends it."""
    return self.state == State.lateralOnly or (self.state == State.softDisabling and self._soft_disable_from_lateral_only)

  def _continues_lateral_soft_disable(self, events: Events, allow_lateral_only: bool, new_user_disables: set[int]) -> bool:
    """Only a new action of the driver cuts the warning that ends steering only. A cruise that is
    already off (pcmDisable in every step with stock cruise) or a brake still held is not one."""
    starting = self.state == State.lateralOnly and events.contains(ET.SOFT_DISABLE)
    ongoing = self.state == State.softDisabling and self._soft_disable_from_lateral_only
    allowed = allow_lateral_only or EventName.steeringOnlyDriverLockout in events.names
    return (starting or ongoing) and allowed and not new_user_disables and \
      _only_lateral_user_disable(events) and not events.contains(ET.ENABLE)

  def update(self, events: Events, allow_lateral_only: bool = False):
    # decrement the soft disable timer at every step, as it's reset on
    # entrance in SOFT_DISABLING state
    self.soft_disable_timer = max(0, self.soft_disable_timer - 1)

    self.current_alert_types = [ET.PERMANENT]

    user_disables = {e for e in events.names if ET.USER_DISABLE in EVENTS.get(e, {})}
    new_user_disables = user_disables - self._user_disables
    self._user_disables = user_disables

    # ENABLED, SOFT DISABLING, PRE ENABLING, OVERRIDING, LATERAL ONLY
    if self.state != State.disabled:
      # user and immediate disable always have priority in a non-disabled state
      if events.contains(ET.IMMEDIATE_DISABLE):
        self.state = State.disabled
        self._soft_disable_from_lateral_only = False
        self.current_alert_types.append(ET.IMMEDIATE_DISABLE)

      elif events.contains(ET.USER_DISABLE) and \
           not self._continues_lateral_soft_disable(events, allow_lateral_only, new_user_disables):
        if allow_lateral_only and _only_lateral_user_disable(events) and not events.contains(ET.SOFT_DISABLE):
          was_lateral_only = self.state == State.lateralOnly
          self.state = State.lateralOnly
          self._soft_disable_from_lateral_only = False
          if not was_lateral_only:
            self.current_alert_types.append(ET.USER_DISABLE)
        else:
          self.state = State.disabled
          self._soft_disable_from_lateral_only = False
          self.current_alert_types.append(ET.USER_DISABLE)

      else:
        # ENABLED
        if self.state == State.enabled:
          if events.contains(ET.SOFT_DISABLE):
            self.state = State.softDisabling
            self._soft_disable_from_lateral_only = False
            self.soft_disable_timer = int(SOFT_DISABLE_TIME / DT_CTRL)
            self.current_alert_types.append(ET.SOFT_DISABLE)

          elif events.contains(ET.OVERRIDE_LATERAL) or events.contains(ET.OVERRIDE_LONGITUDINAL):
            self.state = State.overriding
            self.current_alert_types += [ET.OVERRIDE_LATERAL, ET.OVERRIDE_LONGITUDINAL]

        # SOFT DISABLING
        elif self.state == State.softDisabling:
          if not events.contains(ET.SOFT_DISABLE):
            # no more soft disabling condition, so go back to previous active state
            if self._soft_disable_from_lateral_only:
              self.state = State.lateralOnly if allow_lateral_only else State.disabled
            else:
              self.state = State.enabled
            self._soft_disable_from_lateral_only = False

          elif self.soft_disable_timer > 0:
            self.current_alert_types.append(ET.SOFT_DISABLE)

          elif self.soft_disable_timer <= 0:
            self.state = State.disabled
            self._soft_disable_from_lateral_only = False

        # PRE ENABLING
        elif self.state == State.preEnabled:
          if not events.contains(ET.PRE_ENABLE):
            self.state = State.enabled
          else:
            self.current_alert_types.append(ET.PRE_ENABLE)

        # OVERRIDING
        elif self.state == State.overriding:
          if events.contains(ET.SOFT_DISABLE):
            self.state = State.softDisabling
            self._soft_disable_from_lateral_only = False
            self.soft_disable_timer = int(SOFT_DISABLE_TIME / DT_CTRL)
            self.current_alert_types.append(ET.SOFT_DISABLE)
          elif not (events.contains(ET.OVERRIDE_LATERAL) or events.contains(ET.OVERRIDE_LONGITUDINAL)):
            self.state = State.enabled
          else:
            self.current_alert_types += [ET.OVERRIDE_LATERAL, ET.OVERRIDE_LONGITUDINAL]

        # LATERAL ONLY
        elif self.state == State.lateralOnly:
          # a driver monitoring lockout ends steering only through the soft disable below
          if not allow_lateral_only and EventName.steeringOnlyDriverLockout not in events.names:
            self.state = State.disabled
          elif events.contains(ET.SOFT_DISABLE):
            self.state = State.softDisabling
            self._soft_disable_from_lateral_only = True
            self.soft_disable_timer = int(SOFT_DISABLE_TIME / DT_CTRL)
            self.current_alert_types.append(ET.SOFT_DISABLE)
          elif events.contains(ET.ENABLE):
            if events.contains(ET.NO_ENTRY):
              self.current_alert_types.append(ET.NO_ENTRY)
            else:
              if events.contains(ET.PRE_ENABLE):
                self.state = State.preEnabled
              elif events.contains(ET.OVERRIDE_LATERAL) or events.contains(ET.OVERRIDE_LONGITUDINAL):
                self.state = State.overriding
              else:
                self.state = State.enabled
              self.current_alert_types.append(ET.ENABLE)
          elif events.contains(ET.OVERRIDE_LATERAL):
            self.current_alert_types.append(ET.OVERRIDE_LATERAL)

    # DISABLED
    elif self.state == State.disabled:
      if events.contains(ET.ENABLE):
        if events.contains(ET.NO_ENTRY):
          self.current_alert_types.append(ET.NO_ENTRY)

        else:
          if events.contains(ET.PRE_ENABLE):
            self.state = State.preEnabled
          elif events.contains(ET.OVERRIDE_LATERAL) or events.contains(ET.OVERRIDE_LONGITUDINAL):
            self.state = State.overriding
          else:
            self.state = State.enabled
          self.current_alert_types.append(ET.ENABLE)

    # Check if openpilot is engaged and actuators are enabled
    enabled = self.state in ENABLED_STATES and not (self.state == State.softDisabling and self._soft_disable_from_lateral_only)
    active = self.state in ACTIVE_STATES
    if active or self.state == State.lateralOnly:
      self.current_alert_types.append(ET.WARNING)
    return enabled, active

