import unittest
from unittest.mock import MagicMock, patch
import raylib_nb as rl

from openpilot.cereal import log
from openpilot.selfdrive.selfdrived.offroad_alert_actions import OffroadAlertActionId
from openpilot.selfdrive.ui.layouts.sidebar import Colors, Sidebar
from openpilot.selfdrive.ui.mici.layouts.offroad_alerts import MiciOffroadAlerts
from openpilot.selfdrive.ui.mici.widgets.button import BigPillButton
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog
from openpilot.selfdrive.ui.widgets.offroad_alerts import AlertConstants, AlertData, OffroadAlert, UpdateAlert
from openpilot.system.ui.widgets.scroller import NavScroller


def _fake_texture(width: int = 64, height: int = 64) -> rl.Texture:
  tex = MagicMock(spec=rl.Texture)
  tex.width = width
  tex.height = height
  return tex


def _fake_font() -> rl.Font:
  font = MagicMock(spec=rl.Font)
  font.texture = MagicMock()
  font.texture.id = 1
  return font


class TestMiciOffroadAlerts(unittest.TestCase):
  def _make_mici_alerts(self):
    mock_params = MagicMock()
    mock_params.get.return_value = None
    mock_params.get_bool.return_value = False

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.offroad_alerts.Params", return_value=mock_params),
      patch("openpilot.selfdrive.ui.mici.layouts.offroad_alerts.threading.Thread"),
      patch("openpilot.selfdrive.ui.mici.layouts.offroad_alerts.gui_app.add_nav_stack_tick"),
      patch("openpilot.selfdrive.ui.mici.layouts.offroad_alerts.gui_app.texture", side_effect=lambda *a, **kw: _fake_texture()),
      patch("openpilot.system.ui.widgets.label.gui_app.font", side_effect=lambda *a, **kw: _fake_font()),
    ):
      alerts = MiciOffroadAlerts()
    return alerts, mock_params

  def _find_item(self, alerts: MiciOffroadAlerts, key: str):
    return next(item for item in alerts.alert_items if item.alert_data.key == key)

  def test_update_available_requires_confirmation_before_reboot(self):
    alerts, _ = self._make_mici_alerts()
    item = self._find_item(alerts, "UpdateAvailable")
    assert item._click_callback is not None

    pushed: list = []
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.offroad_alerts.gui_app.texture", side_effect=lambda *a, **kw: _fake_texture()),
      patch("openpilot.selfdrive.ui.mici.layouts.offroad_alerts.gui_app.push_widget", side_effect=pushed.append),
      patch("openpilot.selfdrive.ui.mici.layouts.offroad_alerts.HARDWARE.reboot") as mock_reboot,
      patch("openpilot.system.ui.widgets.slider.gui_app.texture", side_effect=lambda *a, **kw: _fake_texture()),
      patch("openpilot.system.ui.widgets.label.gui_app.font", side_effect=lambda *a, **kw: _fake_font()),
    ):
      item._click_callback()
      mock_reboot.assert_not_called()
      assert len(pushed) == 1
      dialog = pushed[0]
      assert isinstance(dialog, BigConfirmationDialog)
      assert dialog._exit_on_confirm is False

      dialog._on_confirm()
      mock_reboot.assert_called_once()

  def test_excessive_actuation_acknowledges_instead_of_uninstalling(self):
    alerts, mock_params = self._make_mici_alerts()
    dispatched: list[OffroadAlertActionId] = []
    alerts.set_action_callback(dispatched.append)
    item = self._find_item(alerts, "Offroad_ExcessiveActuation")
    assert item._click_callback is not None

    pushed: list = []
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.offroad_alerts.gui_app.texture", side_effect=lambda *a, **kw: _fake_texture()),
      patch("openpilot.selfdrive.ui.mici.layouts.offroad_alerts.gui_app.push_widget", side_effect=pushed.append),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", side_effect=lambda *a, **kw: _fake_texture()),
      patch("openpilot.system.ui.widgets.label.gui_app.font", side_effect=lambda *a, **kw: _fake_font()),
    ):
      item._click_callback()
      mock_params.remove.assert_not_called()
      mock_params.put_bool.assert_not_called()
      assert len(pushed) == 1
      sheet = pushed[0]
      assert isinstance(sheet, NavScroller)
      buttons = [w for w in sheet._scroller.items if isinstance(w, BigPillButton)]
      assert len(buttons) == 3

      ack_btn = buttons[1]
      assert ack_btn._click_callback is not None
      with patch.object(sheet, "dismiss", side_effect=lambda cb=None: cb() if cb else None) as mock_dismiss:
        ack_btn._click_callback()
        mock_dismiss.assert_called_once()
      assert dispatched == [OffroadAlertActionId.ACKNOWLEDGE_EXCESSIVE_ACTUATION]

      alerts.acknowledge_excessive_actuation()
      mock_params.remove.assert_called_once_with("Offroad_ExcessiveActuation")
      mock_params.put_bool.assert_not_called()

  def test_connectivity_needed_snoozes_update_after_confirmation(self):
    alerts, mock_params = self._make_mici_alerts()
    dispatched: list[OffroadAlertActionId] = []
    alerts.set_action_callback(dispatched.append)
    item = self._find_item(alerts, "Offroad_ConnectivityNeeded")
    assert item._click_callback is not None

    pushed: list = []
    with (
      patch("openpilot.selfdrive.ui.mici.layouts.offroad_alerts.gui_app.texture", side_effect=lambda *a, **kw: _fake_texture()),
      patch("openpilot.selfdrive.ui.mici.layouts.offroad_alerts.gui_app.push_widget", side_effect=pushed.append),
      patch("openpilot.selfdrive.ui.mici.widgets.button.gui_app.texture", side_effect=lambda *a, **kw: _fake_texture()),
      patch("openpilot.system.ui.widgets.label.gui_app.font", side_effect=lambda *a, **kw: _fake_font()),
    ):
      item._click_callback()
      mock_params.put_bool.assert_not_called()
      assert len(pushed) == 1
      sheet = pushed[0]
      assert isinstance(sheet, NavScroller)
      buttons = [w for w in sheet._scroller.items if isinstance(w, BigPillButton)]
      assert len(buttons) == 2

      snooze_btn = buttons[1]
      assert snooze_btn._click_callback is not None
      with patch.object(sheet, "dismiss", side_effect=lambda cb=None: cb() if cb else None) as mock_dismiss:
        snooze_btn._click_callback()
        mock_dismiss.assert_called_once()
      assert dispatched == [OffroadAlertActionId.SNOOZE_UPDATE]


class TestTiciOffroadAlerts(unittest.TestCase):
  def test_update_alert_uses_html_renderer_height_and_responds_to_width(self):
    mock_params = MagicMock()
    html_notes = b"<h1>Release 0.10</h1><h2>Highlights</h2><p>" + b"word " * 80 + b"</p><h2>Details</h2><ul><li>Item one</li><li>Item two</li></ul>"
    mock_params.get_bool.return_value = True
    mock_params.get.return_value = html_notes

    with (
      patch("openpilot.selfdrive.ui.widgets.offroad_alerts.Params", return_value=mock_params),
      patch("openpilot.selfdrive.ui.widgets.offroad_alerts.gui_app.font", side_effect=lambda *a, **kw: _fake_font()),
      patch("openpilot.system.ui.widgets.html_render.gui_app.font", side_effect=lambda *a, **kw: _fake_font()),
      patch("openpilot.system.ui.lib.wrap_text.font_fallback", side_effect=lambda f: f),
      patch("openpilot.system.ui.lib.wrap_text.measure_text_cached",
            side_effect=lambda font, text, size, spacing=0: rl.Vector2(len(text) * size * 0.5, size)),
    ):
      alert = UpdateAlert()
      assert alert.refresh() is True

      alert.content_rect = rl.Rectangle(0, 0, 1200, 800)
      wide_height = alert.get_content_height()
      expected_wide = alert._html_renderer.get_total_height(1200 - 60) + 60
      assert wide_height == expected_wide
      assert wide_height > 400

      alert.content_rect = rl.Rectangle(0, 0, 600, 800)
      narrow_height = alert.get_content_height()
      expected_narrow = alert._html_renderer.get_total_height(600 - 60) + 60
      assert narrow_height == expected_narrow
      assert narrow_height > wide_height

  def test_offroad_alert_wraps_text_inside_alert_rect(self):
    mock_params = MagicMock()
    with (
      patch("openpilot.selfdrive.ui.widgets.offroad_alerts.Params", return_value=mock_params),
      patch("openpilot.selfdrive.ui.widgets.offroad_alerts.gui_app.font", side_effect=lambda *a, **kw: _fake_font()),
    ):
      alert = OffroadAlert()

    alert.sorted_alerts = [AlertData(key="Offroad_Test", text="Sample alert text for width check", severity=1, visible=True)]
    alert.content_rect = rl.Rectangle(50, 50, 1000, 700)
    expected_wrap_width = int((1000 - 30) - (AlertConstants.ALERT_INSET * 2))

    wrap_widths_height: list[int] = []
    wrap_widths_render: list[int] = []

    def record_height_wrap(font, text, size, width):
      wrap_widths_height.append(width)
      return [text]

    def record_render_wrap(font, text, size, width):
      wrap_widths_render.append(width)
      return [text]

    with (
      patch("openpilot.selfdrive.ui.widgets.offroad_alerts.gui_app.font", side_effect=lambda *a, **kw: _fake_font()),
      patch("openpilot.selfdrive.ui.widgets.offroad_alerts.wrap_text", side_effect=record_height_wrap),
    ):
      alert.get_content_height()

    with (
      patch("openpilot.selfdrive.ui.widgets.offroad_alerts.gui_app.font", side_effect=lambda *a, **kw: _fake_font()),
      patch("openpilot.selfdrive.ui.widgets.offroad_alerts.wrap_text", side_effect=record_render_wrap),
      patch("openpilot.selfdrive.ui.widgets.offroad_alerts.rl.draw_rectangle_rounded"),
      patch("openpilot.selfdrive.ui.widgets.offroad_alerts.rl.draw_text_ex"),
    ):
      alert._render_content(alert.content_rect)

    assert wrap_widths_height == [expected_wrap_width]
    assert wrap_widths_render == [expected_wrap_width]


class TestTiciSidebar(unittest.TestCase):
  def test_panda_status_shows_vehicle_offline_when_unknown(self):
    with (
      patch("openpilot.selfdrive.ui.layouts.sidebar.gui_app.texture", side_effect=lambda *a, **kw: _fake_texture()),
      patch("openpilot.selfdrive.ui.layouts.sidebar.gui_app.font", side_effect=lambda *a, **kw: _fake_font()),
    ):
      sidebar = Sidebar()

    with patch("openpilot.selfdrive.ui.layouts.sidebar.ui_state") as mock_ui_state:
      mock_ui_state.panda_type = log.PandaState.PandaType.unknown
      sidebar._update_panda_status()
      assert sidebar._panda_status.label == "VEHICLE"
      assert sidebar._panda_status.value == "OFFLINE"
      assert sidebar._panda_status.color == Colors.DANGER

      mock_ui_state.panda_type = log.PandaState.PandaType.dos
      sidebar._update_panda_status()
      assert sidebar._panda_status.label == "VEHICLE"
      assert sidebar._panda_status.value == "ONLINE"
      assert sidebar._panda_status.color == Colors.GOOD


if __name__ == "__main__":
  unittest.main()
