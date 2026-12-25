from openpilot.cereal import log
from openpilot.common.params import Params, UnknownKeyName
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.list_view import ListItem, multiple_button_item, toggle_item
from openpilot.system.ui.widgets.scroller_tici import Scroller
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.selfdrive.controls.lib.desire_helper import has_bsm
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.layouts.settings.initial_cruise_speed import InitialCruiseSpeedControl
from openpilot.selfdrive.ui.layouts.settings.speed_limit_assist import SpeedLimitOffsetControl

PERSONALITY_TO_INT = log.LongitudinalPersonality.schema.enumerants

# Description constants
DESCRIPTIONS = {
  "OpenpilotEnabledToggle": tr_noop(
    "Use the openpilot system for adaptive cruise control and lane keep driver assistance. " +
    "Your attention is required at all times to use this feature."
  ),
  "AlwaysOnLateral": tr_noop(
    "Keep lane centering active while modulating speed manually with cruise main armed. " +
    "Speed control stays manual when cruise is inactive."
  ),
  "DisengageOnAccelerator": tr_noop("When enabled, pressing the accelerator pedal will disengage openpilot."),
  "QuietMode": tr_noop("Reduce volume of routine engage and disengage chimes. Critical safety warnings remain at full volume."),
  "LeadDepartureChime": tr_noop("Play a subtle chime and alert when a stopped lead vehicle moves away."),
  "LongitudinalPersonality": tr_noop(
    "Standard is recommended. Aggressive follows closer, with firmer gas and braking. " +
    "Relaxed follows at the same distance as Standard, with gentler acceleration. " +
    "On supported cars, you can cycle through these personalities with your steering wheel distance button."
  ),
  "IsLdwEnabled": tr_noop(
    "Receive alerts to steer back into the lane when your vehicle drifts over a detected lane line " +
    "without a turn signal activated while driving over 31 mph (50 km/h)."
  ),
  "AutoLaneChangeEnabled": tr_noop(
    "Automatically start a lane change 1 second after activating your turn signal above 20 mph when the blindspot is clear and you are paying attention."
  ),
  "AlwaysOnDM": tr_noop("Enable driver monitoring even when openpilot is not engaged."),
  'RecordFront': tr_noop("Upload data from the cabin camera and help improve the driver monitoring algorithm."),
  "IsMetric": tr_noop("Display speed in km/h instead of mph."),
  "RecordAudio": tr_noop("Record and store microphone audio while driving. The audio will be included in the dashcam video in comma connect."),
}


class TogglesLayout(Widget):
  def __init__(self):
    super().__init__()
    self._params = Params()

    # param, title, desc, icon, needs_restart
    self._toggle_defs = {
      "OpenpilotEnabledToggle": (
        lambda: tr("Enable openpilot"),
        DESCRIPTIONS["OpenpilotEnabledToggle"],
        "chffr_wheel.png",
        True,
      ),
      "AlwaysOnLateral": (
        lambda: tr("Always-On Lateral"),
        DESCRIPTIONS["AlwaysOnLateral"],
        "chffr_wheel.png",
        False,
      ),
      "DisengageOnAccelerator": (
        lambda: tr("Disengage on Accelerator Pedal"),
        DESCRIPTIONS["DisengageOnAccelerator"],
        "disengage_on_accelerator.png",
        False,
      ),
      "QuietMode": (
        lambda: tr("Quiet Mode"),
        DESCRIPTIONS["QuietMode"],
        "microphone.png",
        False,
      ),
      "LeadDepartureChime": (
        lambda: tr("Lead Departure Chime"),
        DESCRIPTIONS["LeadDepartureChime"],
        "road.png",
        False,
      ),
      "IsLdwEnabled": (
        lambda: tr("Enable Lane Departure Warnings"),
        DESCRIPTIONS["IsLdwEnabled"],
        "warning.png",
        False,
      ),
      "AutoLaneChangeEnabled": (
        lambda: tr("Hands-Free Lane Change"),
        DESCRIPTIONS["AutoLaneChangeEnabled"],
        "chffr_wheel.png",
        False,
      ),
      "AlwaysOnDM": (
        lambda: tr("Always-On Driver Monitoring"),
        DESCRIPTIONS["AlwaysOnDM"],
        "monitoring.png",
        False,
      ),
      "RecordFront": (
        lambda: tr("Record and Upload Cabin Camera"),
        DESCRIPTIONS["RecordFront"],
        "monitoring.png",
        True,
      ),
      "RecordAudio": (
        lambda: tr("Record and Upload Microphone Audio"),
        DESCRIPTIONS["RecordAudio"],
        "microphone.png",
        True,
      ),
      "IsMetric": (
        lambda: tr("Use Metric System"),
        DESCRIPTIONS["IsMetric"],
        "metric.png",
        False,
      ),
    }

    self._long_personality_setting = multiple_button_item(
      lambda: tr("Driving Personality"),
      lambda: tr(DESCRIPTIONS["LongitudinalPersonality"]),
      buttons=[lambda: tr("Aggressive"), lambda: tr("Standard"), lambda: tr("Relaxed")],
      button_width=255,
      callback=self._set_longitudinal_personality,
      selected_index=self._params.get("LongitudinalPersonality", return_default=True),
      icon="speed_limit.png"
    )

    self._toggles: dict[str, ListItem] = {}
    self._initial_cruise_speed = ListItem(
      title=lambda: tr("Initial Max Speed"),
      description=lambda: tr("Max speed when engaging openpilot. If you are already driving faster, your current speed is used. " +
                             "Resume restores the previous max speed. Changes apply the next time you engage."),
      action_item=InitialCruiseSpeedControl(),
      icon="speed_limit.png",
    )
    self._initial_cruise_speed.set_visible(lambda: ui_state.CP is not None and ui_state.has_longitudinal_control and not ui_state.CP.pcmCruise)

    self._speed_limit_assist = toggle_item(
      lambda: tr("Speed Limit Assist"),
      lambda: tr("Match max cruise speed to posted road speed limits."),
      self._params.get_bool("SpeedLimitAssistEnabled"),
      callback=self._set_speed_limit_assist,
      icon="speed_limit.png",
    )
    self._speed_limit_assist.set_visible(lambda: ui_state.has_longitudinal_control)

    self._speed_limit_offset_type = multiple_button_item(
      lambda: tr("Offset Mode"),
      lambda: tr("Choose whether Speed Limit Assist applies a fixed speed offset or a percentage offset."),
      buttons=[lambda: tr("Fixed"), lambda: tr("Percentage")],
      button_width=320,
      callback=self._set_speed_limit_offset_type,
      selected_index=self._params.get("SpeedLimitOffsetType", return_default=True),
      icon="speed_limit.png",
    )
    self._speed_limit_offset_type.set_visible(lambda: ui_state.has_longitudinal_control)

    self._speed_limit_offset = ListItem(
      title=lambda: tr("Speed Offset"),
      description=lambda: tr("Offset added to the posted speed limit when Speed Limit Assist is active."),
      action_item=SpeedLimitOffsetControl(),
      icon="speed_limit.png",
    )
    self._speed_limit_offset.set_visible(lambda: ui_state.has_longitudinal_control)
    self._locked_toggles = set()
    for param, (title, desc, icon, needs_restart) in self._toggle_defs.items():
      toggle = toggle_item(
        title,
        desc,
        self._params.get_bool(param),
        callback=lambda state, p=param: self._toggle_callback(state, p),
        icon=icon,
      )

      try:
        locked = self._params.get_bool(param + "Lock")
      except UnknownKeyName:
        locked = False
      toggle.action_item.set_enabled(not locked)

      # Make description callable for live translation
      if param == "AutoLaneChangeEnabled":
        bsm_note = tr_noop("Unavailable: your vehicle does not report blindspot monitoring support.")
        toggle.set_description(
          lambda og_desc=toggle.description, note=bsm_note: tr(og_desc) + (
            " " + tr(note) if ui_state.CP is not None and not has_bsm(ui_state.CP) else ""
          )
        )
      else:
        additional_desc = ""
        if needs_restart and not locked:
          additional_desc = tr_noop("Changing this setting will restart openpilot if the car is powered on.")
        toggle.set_description(lambda og_desc=toggle.description, add_desc=additional_desc: tr(og_desc) + (" " + tr(add_desc) if add_desc else ""))

      # track for engaged state updates
      if locked:
        self._locked_toggles.add(param)

      self._toggles[param] = toggle

      # insert longitudinal personality after Quiet Mode toggle
      if param == "QuietMode":
        self._toggles["LongitudinalPersonality"] = self._long_personality_setting
        self._toggles["InitialCruiseSpeedKph"] = self._initial_cruise_speed
        self._toggles["SpeedLimitAssistEnabled"] = self._speed_limit_assist
        self._toggles["SpeedLimitOffsetType"] = self._speed_limit_offset_type
        self._toggles["SpeedLimitOffset"] = self._speed_limit_offset

    self._scroller = Scroller(list(self._toggles.values()), line_separator=True, spacing=0)

    ui_state.add_engaged_transition_callback(self._update_toggles)

  def _update_state(self):
    if ui_state.sm.updated["selfdriveState"]:
      personality = PERSONALITY_TO_INT[ui_state.sm["selfdriveState"].personality]
      if personality != ui_state.personality and ui_state.started:
        self._long_personality_setting.action_item.set_selected_button(personality)
      ui_state.personality = personality

  def show_event(self):
    super().show_event()
    self._scroller.show_event()
    self._update_toggles()

  def _update_toggles(self):
    ui_state.update_params()
    self._initial_cruise_speed.action_item.refresh()
    self._speed_limit_assist.action_item.set_state(self._params.get_bool("SpeedLimitAssistEnabled"))
    self._speed_limit_offset_type.action_item.set_selected_button(self._params.get("SpeedLimitOffsetType", return_default=True))
    self._speed_limit_offset.action_item.refresh()

    if ui_state.CP is not None:
      self._long_personality_setting.action_item.set_enabled(ui_state.has_longitudinal_control)
      if "AutoLaneChangeEnabled" not in self._locked_toggles:
        self._toggles["AutoLaneChangeEnabled"].action_item.set_enabled(has_bsm(ui_state.CP))
    elif "AutoLaneChangeEnabled" not in self._locked_toggles:
      self._toggles["AutoLaneChangeEnabled"].action_item.set_enabled(True)
    self._long_personality_setting.action_item.set_selected_button(ui_state.personality_param)

    # TODO: make a param control list item so we don't need to manage internal state as much here
    # refresh toggles from params to mirror external changes
    self._long_personality_setting.action_item.set_selected_button(
      self._params.get("LongitudinalPersonality", return_default=True)
    )
    for param in self._toggle_defs:
      self._toggles[param].action_item.set_state(self._params.get_bool(param))

    # block toggles that require restart or must not change while driving engaged
    engaged_or_lateral = ui_state.engaged or ui_state.lateral_only
    for toggle_def in self._toggle_defs:
      if (self._toggle_defs[toggle_def][3] or toggle_def == "AlwaysOnLateral") and toggle_def not in self._locked_toggles:
        self._toggles[toggle_def].action_item.set_enabled(not engaged_or_lateral)

  def _render(self, rect):
    self._scroller.render(rect)

  def _toggle_callback(self, state: bool, param: str):
    self._params.put_bool(param, state, block=True)
    if param == "IsMetric":
      self._update_toggles()

    if self._toggle_defs[param][3]:
      self._params.put_bool("OnroadCycleRequested", True, block=True)

  def _set_longitudinal_personality(self, button_index: int):
    self._params.put("LongitudinalPersonality", button_index, block=True)

  def _set_speed_limit_assist(self, state: bool):
    self._params.put_bool("SpeedLimitAssistEnabled", state, block=True)
    ui_state.update_params()

  def _set_speed_limit_offset_type(self, button_index: int):
    self._params.put("SpeedLimitOffsetType", button_index, block=True)
    ui_state.update_params()
    self._speed_limit_offset.action_item.refresh()
