from collections.abc import Callable
from openpilot.common.params import Params
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.scroller import NavScroller
from openpilot.selfdrive.ui.mici.widgets.button import BigButton
from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialog
from openpilot.selfdrive.ui.mici.layouts.settings.driving import DrivingLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout import NetworkLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import DeviceInfoLayoutMici, DeviceLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.developer import DeveloperLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.software import SoftwareLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.firehose import FirehoseLayout
from openpilot.selfdrive.ui.mici.layouts.settings.profiles import ProfilesLayoutMici
from openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog import CabinCameraDialog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.multilang import tr


class SettingsBigButton(BigButton):
  def _get_label_font_size(self):
    return 64


class SettingsLayout(NavScroller):
  def __init__(self):
    super().__init__()
    self._params = Params()

    driving_panel = DrivingLayoutMici()
    driving_btn = SettingsBigButton(tr("driving"), "", gui_app.texture("icons_mici/wheel.png", 64, 64))
    driving_btn.set_click_callback(lambda: gui_app.push_widget(driving_panel))

    self._profiles_panel = ProfilesLayoutMici()
    self._profiles_button = SettingsBigButton(tr("profiles"), "", gui_app.texture("icons_mici/body.png", 64, 44))
    self._profiles_button.set_click_callback(lambda: gui_app.push_widget(self._profiles_panel))

    self._network_panel = NetworkLayoutMici()
    self._network_button = SettingsBigButton(tr("network"), "", gui_app.texture("icons_mici/settings/network/wifi_strength_full.png", 76, 56))
    self._network_button.set_click_callback(lambda: gui_app.push_widget(self._network_panel))

    self._device_panel = DeviceLayoutMici()
    self._device_button = SettingsBigButton(tr("device"), "", gui_app.texture("icons_mici/settings/device_icon.png", 72, 58))
    self._device_button.set_click_callback(lambda: gui_app.push_widget(self._device_panel))

    self._software_panel = SoftwareLayoutMici()
    self._software_button = SettingsBigButton(tr("software"), "", gui_app.texture("icons_mici/settings/software.png", 64, 75))
    self._software_button.set_click_callback(lambda: gui_app.push_widget(self._software_panel))

    developer_panel = DeveloperLayoutMici()
    developer_btn = SettingsBigButton(tr("developer"), "", gui_app.texture("icons_mici/settings/developer_icon.png", 64, 60))
    developer_btn.set_click_callback(lambda: gui_app.push_widget(developer_panel))

    firehose_panel = FirehoseLayout()
    firehose_btn = SettingsBigButton(tr("firehose"), "", gui_app.texture("icons_mici/settings/firehose.png", 52, 62))
    firehose_btn.set_click_callback(lambda: gui_app.push_widget(firehose_panel))

    self._scroller.add_widgets([
      driving_btn,
      self._profiles_button,
      self._network_button,
      self._device_button,
      self._software_button,
      firehose_btn,
      developer_btn,
    ])

    self._font_medium = gui_app.font(FontWeight.MEDIUM)

  def _push_panel(self, panel: NavScroller, button: Widget, on_shown: Callable[[], None] | None = None):
    gui_app.push_widget(self)
    # add settings in the back stack without showing its entrance animation.
    self._y_pos_filter.x = 0.0
    self.set_visible(lambda: self.enabled or panel.is_dismissing)
    self.set_shown_callback(lambda: self._scroll_to_button(button))
    gui_app.push_widget(panel)

    def _on_panel_shown():
      self.set_visible(True)
      if on_shown is not None:
        on_shown()

    panel.set_shown_callback(_on_panel_shown)

  def _scroll_to_button(self, button: Widget):
    self._scroller._layout()
    offset = (button.rect.x + button.rect.width / 2) - (self._rect.x + self._rect.width / 2)
    self._scroller.scroll_to(offset, smooth=False)

  def show_profiles(self):
    self._push_panel(self._profiles_panel, self._profiles_button)

  def show_network(self):
    self._push_panel(self._network_panel, self._network_button)

  def show_device(self):
    self._push_panel(self._device_panel, self._device_button)

  def show_software(self):
    self._push_panel(self._software_panel, self._software_button)

  def show_pairing(self):
    self._push_panel(self._device_panel, self._device_button, on_shown=self._device_panel.scroll_to_pairing)

  def show_driver_view(self):
    if ui_state.is_offroad():
      gui_app.push_widget(CabinCameraDialog())
    else:
      gui_app.push_widget(BigDialog("", tr("Vehicle must be off to preview driver camera.")))

  def show_dongle_id(self):
    scroller = NavScroller()
    scroller._scroller.add_widget(DeviceInfoLayoutMici())
    gui_app.push_widget(scroller)
