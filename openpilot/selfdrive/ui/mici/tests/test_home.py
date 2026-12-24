import unittest
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.selfdrive.ui.mici.layouts.home import ALERTS_ZONE_WIDTH, MiciHomeLayout, NetworkIcon, NetworkType
from openpilot.system.ui.lib.application import FontWeight, MousePos, TextAlignment, TextAlignmentVertical


def _fake_texture(name: str, width: int, height: int) -> MagicMock:
  tex = MagicMock(name=name)
  tex.width = width
  tex.height = height
  return tex


class TestMiciHomeLayoutTapRouting(unittest.TestCase):
  def _build_home_layout(self) -> MiciHomeLayout:
    mock_ui_state = MagicMock()
    mock_ui_state.params.get.return_value = None

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.home.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.home.gui_app.texture", side_effect=_fake_texture),
      patch("openpilot.system.ui.widgets.icon_widget.gui_app.texture", side_effect=_fake_texture),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=MagicMock()),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(100, 40)),
    ):
      layout = MiciHomeLayout()

    layout.set_rect(rl.Rectangle(0, 0, 536, 240))
    return layout

  def test_right_zone_tap_routes_to_settings_when_no_alerts(self):
    layout = self._build_home_layout()
    on_settings = MagicMock()
    on_alerts = MagicMock()
    layout.set_callbacks(on_settings=on_settings, on_alerts=on_alerts, alert_count_callback=lambda: 0)

    layout._handle_mouse_release(MousePos(536 - ALERTS_ZONE_WIDTH + 20, 120))

    on_settings.assert_called_once()
    on_alerts.assert_not_called()

  def test_right_zone_tap_routes_to_settings_when_alert_callback_missing(self):
    layout = self._build_home_layout()
    on_settings = MagicMock()
    on_alerts = MagicMock()
    layout.set_callbacks(on_settings=on_settings, on_alerts=on_alerts, alert_count_callback=None)

    layout._handle_mouse_release(MousePos(520, 120))

    on_settings.assert_called_once()
    on_alerts.assert_not_called()

  def test_right_zone_tap_routes_to_alerts_when_alerts_present(self):
    layout = self._build_home_layout()
    on_settings = MagicMock()
    on_alerts = MagicMock()
    layout.set_callbacks(on_settings=on_settings, on_alerts=on_alerts, alert_count_callback=lambda: 2)

    layout._handle_mouse_release(MousePos(536 - ALERTS_ZONE_WIDTH + 20, 120))

    on_alerts.assert_called_once()
    on_settings.assert_not_called()

  def test_left_zone_tap_routes_to_settings_even_when_alerts_present(self):
    layout = self._build_home_layout()
    on_settings = MagicMock()
    on_alerts = MagicMock()
    layout.set_callbacks(on_settings=on_settings, on_alerts=on_alerts, alert_count_callback=lambda: 2)

    layout._handle_mouse_release(MousePos(100, 120))

    on_settings.assert_called_once()
    on_alerts.assert_not_called()


class TestNetworkIconRender(unittest.TestCase):
  def _build_network_icon(self) -> NetworkIcon:
    with patch("openpilot.selfdrive.ui.mici.layouts.home.gui_app.texture", side_effect=_fake_texture):
      return NetworkIcon()

  def test_ethernet_renders_eth_label_not_wifi_slash(self):
    icon = self._build_network_icon()
    icon._net_type = NetworkType.ethernet

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.home.gui_label") as mock_label,
      patch("openpilot.selfdrive.ui.mici.layouts.home.rl.draw_texture_ex") as mock_draw_tex,
    ):
      icon._render(icon.rect)

    mock_draw_tex.assert_not_called()
    mock_label.assert_called_once()
    args, kwargs = mock_label.call_args
    assert args[0] == icon.rect
    assert args[1] == "ETH"
    assert kwargs["font_weight"] == FontWeight.SEMI_BOLD
    assert kwargs["alignment"] == TextAlignment.CENTER
    assert kwargs["alignment_vertical"] == TextAlignmentVertical.MIDDLE
    assert kwargs["color"].r == 255
    assert kwargs["color"].g == 255
    assert kwargs["color"].b == 255
    assert kwargs["color"].a == int(255 * 0.9)

  def test_none_renders_wifi_slash_texture(self):
    icon = self._build_network_icon()
    icon._net_type = NetworkType.none

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.home.gui_label") as mock_label,
      patch("openpilot.selfdrive.ui.mici.layouts.home.rl.draw_texture_ex") as mock_draw_tex,
    ):
      icon._render(icon.rect)

    mock_label.assert_not_called()
    mock_draw_tex.assert_called_once()
    assert mock_draw_tex.call_args.args[0] is icon._wifi_slash_txt


if __name__ == "__main__":
  unittest.main()
