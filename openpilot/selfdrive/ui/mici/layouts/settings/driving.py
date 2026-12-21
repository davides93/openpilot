from openpilot.cereal import log

from openpilot.system.ui.widgets.scroller import NavScroller
from openpilot.selfdrive.ui.mici.widgets.button import BigParamControl, BigMultiParamToggle
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.selfdrive.ui.layouts.settings.common import restart_needed_callback
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.mici.layouts.settings.initial_cruise_speed import InitialCruiseSpeedButton

PERSONALITY_TO_INT = log.LongitudinalPersonality.schema.enumerants


class DrivingLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()

    self._personality_toggle = BigMultiParamToggle(
      tr("driving personality"), "LongitudinalPersonality",
      [tr("aggressive"), tr("standard"), tr("relaxed")],
      description="\n".join([
        tr("Standard is recommended."),
        tr("Aggressive follows closer, with firmer gas and braking."),
        tr("Relaxed follows at the same distance as Standard, with gentler acceleration."),
        tr("Use the steering wheel distance button on supported cars."),
      ]),
    )
    self._initial_cruise_speed = InitialCruiseSpeedButton()
    self._initial_cruise_speed.set_visible(lambda: ui_state.CP is not None and ui_state.has_longitudinal_control and not ui_state.CP.pcmCruise)
    ldw_toggle = BigParamControl(
      tr("lane departure warnings"), "IsLdwEnabled",
      description="\n".join([
        tr("Warn when you drift across a detected lane line."),
        tr("Only above 31 mph (50 km/h), with no turn signal."),
      ]),
    )
    always_on_lateral_toggle = BigParamControl(
      tr("always-on lateral"), "AlwaysOnLateral",
      description="\n".join([
        tr("Keep lane centering active while modulating speed manually with cruise main armed."),
        tr("Speed control stays manual when cruise is inactive."),
      ]),
    )
    always_on_dm_toggle = BigParamControl(tr("always-on driver monitor"), "AlwaysOnDM",
                                          description=tr("Monitor the driver even when openpilot is not engaged."))
    quiet_mode_toggle = BigParamControl(
      tr("quiet mode"), "QuietMode",
      description=tr("Reduce volume of routine engage and disengage chimes. Critical safety warnings remain at full volume."),
    )
    enable_openpilot = BigParamControl(
      tr("enable openpilot"), "OpenpilotEnabledToggle", toggle_callback=restart_needed_callback,
      description="\n".join([
        tr("Enable to use openpilot driver assistance."),
        tr("Disable to use your car's stock driver assistance."),
      ]),
    )

    self._scroller.add_widgets([
      self._personality_toggle,
      self._initial_cruise_speed,
      always_on_lateral_toggle,
      quiet_mode_toggle,
      always_on_dm_toggle,
      ldw_toggle,
      enable_openpilot,
    ])

    # Toggle lists
    self._refresh_toggles = (
      ("AlwaysOnLateral", always_on_lateral_toggle),
      ("QuietMode", quiet_mode_toggle),
      ("IsLdwEnabled", ldw_toggle),
      ("AlwaysOnDM", always_on_dm_toggle),
      ("OpenpilotEnabledToggle", enable_openpilot),
    )

    enable_openpilot.set_enabled(lambda: not ui_state.engaged and not ui_state.lateral_only)
    always_on_lateral_toggle.set_enabled(lambda: not ui_state.engaged and not ui_state.lateral_only)
    always_on_dm_toggle.set_enabled(not ui_state.params.get_bool("AlwaysOnDMLock"))

    if ui_state.params.get_bool("ShowDebugInfo"):
      gui_app.set_show_touches(True)
      gui_app.set_show_fps(True)

    ui_state.add_engaged_transition_callback(self._update_toggles)

  def _update_state(self):
    super()._update_state()

    if ui_state.sm.updated["selfdriveState"]:
      personality = PERSONALITY_TO_INT[ui_state.sm["selfdriveState"].personality]
      if personality != ui_state.personality and ui_state.started:
        self._personality_toggle.set_value(self._personality_toggle._options[personality])
      ui_state.personality = personality

  def show_event(self):
    super().show_event()
    self._update_toggles()

  def _update_toggles(self):
    ui_state.update_params()
    self._initial_cruise_speed.refresh()

    if ui_state.CP is not None:
      self._personality_toggle.set_visible(ui_state.has_longitudinal_control)

    # Refresh toggles from params to mirror external changes
    for key, item in self._refresh_toggles:
      item.set_checked(ui_state.params.get_bool(key))
