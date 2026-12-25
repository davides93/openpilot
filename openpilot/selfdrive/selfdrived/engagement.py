from openpilot.cereal import log

State = log.SelfdriveState.OpenpilotState


def is_steering_engaged(enabled: bool, active: bool, state) -> bool:
  """openpilot is engaged or may be applying steering torque. pandad.cc mirrors this."""
  # active without enabled is a soft disable that started in lateralOnly
  return enabled or active or state == State.lateralOnly


def is_lateral_only(enabled: bool, active: bool, state) -> bool:
  """openpilot steers and the driver controls the speed."""
  return not enabled and (active or state == State.lateralOnly)
