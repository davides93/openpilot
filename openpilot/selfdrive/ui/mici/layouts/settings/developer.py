from collections.abc import Callable
from openpilot.common.time_helpers import system_time_valid
from openpilot.system.ui.widgets.scroller import NavScroller
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigToggle, BigParamControl, BigCircleParamControl, GreyBigButton
from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialog, BigInputDialog, BigConfirmationCircleButton
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.selfdrive.ui.layouts.settings.developer_common import (COMMON_REFRESH_PARAMS, apply_alpha_longitudinal, apply_ui_debug_mode,
                                                                      can_enable_adb, compute_developer_toggle_state, set_exclusive_debug_mode)
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.widgets.ssh_key import SshKeyFetcher


class AlphaLongConfirmPage(NavScroller):
  def __init__(self, on_confirm: Callable[[], None]):
    super().__init__()

    accept = BigConfirmationCircleButton(tr("enable alpha\nlongitudinal"),
                                         gui_app.texture("icons_mici/setup/driver_monitoring/dm_check.png", 64, 64),
                                         lambda: self.dismiss(on_confirm))

    self._scroller.add_widgets([
      GreyBigButton(tr("enabling alpha longitudinal"), tr("scroll to continue"),
                    gui_app.texture("icons_mici/setup/warning.png", 64, 64)),
      GreyBigButton("", tr("WARNING: alpha longitudinal control may disable Automatic Emergency Braking (AEB)")),
      GreyBigButton("", tr("On this car, openpilot defaults to the stock system's built-in ACC.")),
      GreyBigButton("", tr("Enabling this will switch to openpilot longitudinal control.")),
      accept,
    ])


class DeveloperLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()
    self._ssh_fetcher = SshKeyFetcher(ui_state.params)

    def github_username_callback(username: str):
      if username:
        self._ssh_keys_btn.set_value(tr("loading..."))
        self._ssh_keys_btn.set_enabled(False)

        def on_response(error):
          self._ssh_keys_btn.set_enabled(True)
          if error is None:
            self._ssh_keys_btn.set_value(username)
          else:
            self._ssh_keys_btn.set_value(ui_state.params.get("GithubUsername") or tr("not set"))
            gui_app.push_widget(BigDialog("", error))

        self._ssh_fetcher.fetch(username, on_response)
      else:
        self._ssh_fetcher.clear()
        self._ssh_keys_btn.set_value(tr("not set"))

    def ssh_keys_callback():
      github_username = ui_state.params.get("GithubUsername") or ""
      dlg = BigInputDialog(tr("enter GitHub username..."), github_username, minimum_length=0, confirm_callback=github_username_callback)
      if not system_time_valid():
        dlg = BigDialog("", tr("Please connect to Wi-Fi to fetch your key."))
        gui_app.push_widget(dlg)
        return
      gui_app.push_widget(dlg)

    txt_ssh = gui_app.texture("icons_mici/settings/developer/ssh.png", 56, 64)
    github_username = ui_state.params.get("GithubUsername") or ""
    self._ssh_keys_btn = BigButton(tr("ssh keys"), tr("not set") if not github_username else github_username, icon=txt_ssh,
                                   description=tr("Grant SSH access to all public keys in your GitHub settings. Only enter your own username."))
    self._ssh_keys_btn.set_click_callback(ssh_keys_callback)

    # adb, ssh, ssh keys, debug mode, joystick debug mode, longitudinal maneuver mode, ip address
    # ******** Main Scroller ********
    self._adb_toggle = BigCircleParamControl(gui_app.texture("icons_mici/adb_short.png", 82, 82), "AdbEnabled", icon_offset=(0, 12),
                                             description=tr("Use Android Debug Bridge (ADB) over USB or the network."), title=tr("enable ADB"))
    self._ssh_toggle = BigCircleParamControl(gui_app.texture("icons_mici/ssh_short.png", 82, 82), "SshEnabled", icon_offset=(0, 12),
                                             description=tr("Access the device remotely using your SSH keys."), title=tr("enable SSH"))
    self._joystick_toggle = BigToggle(tr("joystick debug\nmode"), initial_state=ui_state.params.get_bool("JoystickDebugMode"),
                                      toggle_callback=self._on_joystick_debug_mode, description=tr("Control the car with a joystick for debugging."))
    self._long_maneuver_toggle = BigToggle(tr("longitudinal maneuver mode"), initial_state=ui_state.params.get_bool("LongitudinalManeuverMode"),
                                           toggle_callback=self._on_long_maneuver_mode,
                                           description=tr("Run longitudinal maneuvers for testing gas and brake control."))
    self._lat_maneuver_toggle = BigToggle(tr("lateral maneuver mode"), initial_state=ui_state.params.get_bool("LateralManeuverMode"),
                                          toggle_callback=self._on_lat_maneuver_mode,
                                          description=tr("Run lateral maneuvers for testing steering control."))
    self._alpha_long_toggle = BigToggle(tr("alpha longitudinal"), initial_state=ui_state.params.get_bool("AlphaLongitudinalEnabled"),
                                        toggle_callback=self._on_alpha_long_enabled,
                                        description=tr("Use alpha openpilot longitudinal control instead of stock ACC. This may disable Automatic Emergency Braking (AEB)."))  # noqa: E501
    self._navigation_toggle = BigParamControl(tr("navigation (alpha)"), "NavigationEnabled",
                                              description=tr("Turn-by-turn navigation with a route map. Set a destination from comma connect."))
    self._debug_mode_toggle = BigParamControl(tr("ui debug mode"), "ShowDebugInfo",
                                              toggle_callback=apply_ui_debug_mode,
                                              description=tr("Show touch locations and the UI frame rate."))

    self._scroller.add_widgets([
      self._adb_toggle,
      self._ssh_toggle,
      self._ssh_keys_btn,
      self._joystick_toggle,
      self._long_maneuver_toggle,
      self._lat_maneuver_toggle,
      self._alpha_long_toggle,
      self._debug_mode_toggle,
      self._navigation_toggle,
    ])

    # Toggle lists
    self._refresh_params: tuple[str, ...] = COMMON_REFRESH_PARAMS + ("NavigationEnabled",)
    self._toggles_by_param = dict(zip(
      self._refresh_params,
      (self._adb_toggle, self._ssh_toggle, self._joystick_toggle, self._long_maneuver_toggle,
       self._lat_maneuver_toggle, self._alpha_long_toggle, self._debug_mode_toggle, self._navigation_toggle),
      strict=True,
    ))
    onroad_blocked_toggles = (self._adb_toggle, self._joystick_toggle)
    release_blocked_toggles = (self._joystick_toggle, self._long_maneuver_toggle, self._lat_maneuver_toggle, self._alpha_long_toggle, self._navigation_toggle)
    engaged_blocked_toggles = (self._long_maneuver_toggle, self._lat_maneuver_toggle, self._alpha_long_toggle)

    # Hide non-release toggles on release builds
    for item in release_blocked_toggles:
      item.set_visible(not ui_state.is_release)

    # Disable toggles that require offroad
    for item in onroad_blocked_toggles:
      item.set_enabled(lambda: ui_state.is_offroad())
    self._adb_toggle.set_enabled(lambda: can_enable_adb(ui_state.params, ui_state.is_offroad()))

    # Disable toggles that require not engaged
    for item in engaged_blocked_toggles:
      item.set_enabled(lambda: not ui_state.engaged)

    # Set initial state
    if ui_state.params.get_bool("ShowDebugInfo"):
      apply_ui_debug_mode(True)

    ui_state.add_offroad_transition_callback(self._update_toggles)

  def _update_state(self):
    super()._update_state()
    self._ssh_fetcher.update()

  def show_event(self):
    super().show_event()
    self._update_toggles()

  def _update_toggles(self):
    ui_state.update_params()

    # CP gating
    toggle_state = compute_developer_toggle_state(ui_state.CP, ui_state.has_longitudinal_control, ui_state.is_offroad(), ui_state.is_release)
    self._alpha_long_toggle.set_visible(toggle_state.alpha_long_visible)
    if toggle_state.remove_alpha_long_param:
      ui_state.params.remove("AlphaLongitudinalEnabled")

    self._long_maneuver_toggle.set_enabled(
      lambda: ui_state.CP is not None and ui_state.has_longitudinal_control and ui_state.is_offroad() and not ui_state.engaged
    )
    self._lat_maneuver_toggle.set_enabled(
      lambda: ui_state.CP is not None and ui_state.is_offroad() and not ui_state.engaged
    )

    # Refresh toggles from params to mirror external changes
    for key in self._refresh_params:
      self._toggles_by_param[key].set_checked(ui_state.params.get_bool(key))

  def _set_debug_mode(self, active_param: str, state: bool, request_restart: bool = False):
    for cleared_param in set_exclusive_debug_mode(ui_state.params, active_param, state, request_restart=request_restart):
      self._toggles_by_param[cleared_param].set_checked(False)

  def _on_joystick_debug_mode(self, state: bool):
    self._set_debug_mode("JoystickDebugMode", state, request_restart=False)

  def _on_long_maneuver_mode(self, state: bool):
    self._set_debug_mode("LongitudinalManeuverMode", state, request_restart=True)

  def _on_lat_maneuver_mode(self, state: bool):
    self._set_debug_mode("LateralManeuverMode", state, request_restart=True)

  def _on_alpha_long_enabled(self, state: bool):
    def do_toggle(_state: bool):
      apply_alpha_longitudinal(ui_state.params, _state, block_restart=False)
      self._update_toggles()

    if state:
      # Don't show enabled state until confirm
      self._alpha_long_toggle.set_checked(False)
      gui_app.push_widget(AlphaLongConfirmPage(lambda: do_toggle(True)))
    else:
      do_toggle(False)
