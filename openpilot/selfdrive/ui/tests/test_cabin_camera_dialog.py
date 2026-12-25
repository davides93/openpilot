import gc
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.cereal import log
from openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog import (
  ALERT_SOUNDS,
  DM_ALERTS,
  BaseCabinCameraDialog,
  CabinCameraDialog as MiciCabinCameraDialog,
  dm_alert,
)
from openpilot.selfdrive.ui.onroad.cabin_camera_dialog import CabinCameraDialog as TiciCabinCameraDialog

AlertLevel = log.DriverMonitoringState.AlertLevel
AudibleAlert = log.SelfdriveState.AudibleAlert
MonitoringPolicy = log.DriverMonitoringState.MonitoringPolicy


def _make_mici_base_dialog(cls=BaseCabinCameraDialog):
  dialog = cls.__new__(cls)
  dialog._children = []
  dialog._is_visible = False
  dialog._enabled = True
  dialog._camera_view = MagicMock()
  dialog._camera_view.frame = None
  dialog._alert_renderer = MagicMock()
  dialog.driver_state_renderer = MagicMock()
  dialog._pm = None
  dialog._status_label = MagicMock()
  dialog._status_label.text = ""
  dialog._eye_visible_filter = MagicMock()
  dialog._eye_open_filter = MagicMock()
  dialog._phone_prob_filter = MagicMock()
  dialog._phone_detected_filter = MagicMock()
  dialog._status_alpha_filter = MagicMock()
  dialog._status_changed_time = 0.0
  return dialog


def _make_tici_dialog():
  dialog = TiciCabinCameraDialog.__new__(TiciCabinCameraDialog)
  dialog._children = []
  dialog._is_visible = True
  dialog._enabled = True
  dialog.frame = None
  dialog.client = None
  dialog._clients = {}
  dialog._target_client = None
  dialog.available_streams = set()
  dialog._switching = False
  dialog.driver_state_renderer = MagicMock()
  return dialog


class TestMiciCabinCameraDialog(unittest.TestCase):
  def tearDown(self):
    with patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.ui_state"), \
         patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.device"):
      gc.collect()

  def test_show_event_creates_pubmaster_before_silencing_alert_sound(self):
    dialog = _make_mici_base_dialog()
    fake_pm = MagicMock()
    events: list[str] = []

    def make_pm(services):
      self.assertEqual(services, ['selfdriveState'])
      events.append("create_pm")
      return fake_pm

    def send_msg(service, msg):
      self.assertEqual(service, 'selfdriveState')
      self.assertEqual(msg.selfdriveState.alertSound, AudibleAlert.none)
      events.append("send_none")

    fake_pm.send.side_effect = send_msg

    with patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.messaging.PubMaster", side_effect=make_pm), \
         patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.ui_state") as mock_ui_state, \
         patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.device") as mock_device:
      dialog.show_event()

    self.assertEqual(events, ["create_pm", "send_none"])
    self.assertIs(dialog._pm, fake_pm)
    mock_ui_state.params.put_bool.assert_called_once_with("IsDriverViewEnabled", True)
    mock_ui_state.params.remove.assert_called_once_with("DriverTooDistracted")
    mock_device.set_override_interactive_timeout.assert_called_once_with(300)

  def test_hide_event_and_close_silence_sound_release_pm_and_are_idempotent(self):
    dialog = _make_mici_base_dialog()
    fake_pm = MagicMock()
    dialog._pm = fake_pm

    with patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.ui_state") as mock_ui_state, \
         patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.device") as mock_device:
      dialog.hide_event()

      self.assertIsNone(dialog._pm)
      fake_pm.send.assert_called_once()
      sent_service, sent_msg = fake_pm.send.call_args.args
      self.assertEqual(sent_service, "selfdriveState")
      self.assertEqual(sent_msg.selfdriveState.alertSound, AudibleAlert.none)
      mock_ui_state.params.put_bool.assert_called_with("IsDriverViewEnabled", False)
      mock_device.set_override_interactive_timeout.assert_called_with(None)

      # Subsequent close() and __del__() must be idempotent without sending again
      fake_pm.send.reset_mock()
      dialog.close()
      dialog.__del__()
      fake_pm.send.assert_not_called()
      self.assertIsNone(dialog._pm)

  def test_direct_close_silences_sound_and_clears_driver_view_and_timeout(self):
    dialog = _make_mici_base_dialog()
    fake_pm = MagicMock()
    dialog._pm = fake_pm

    with patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.ui_state") as mock_ui_state, \
         patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.device") as mock_device:
      dialog.close()

    self.assertIsNone(dialog._pm)
    fake_pm.send.assert_called_once()
    _, sent_msg = fake_pm.send.call_args.args
    self.assertEqual(sent_msg.selfdriveState.alertSound, AudibleAlert.none)
    mock_ui_state.params.put_bool.assert_called_once_with("IsDriverViewEnabled", False)
    mock_device.set_override_interactive_timeout.assert_called_once_with(None)
    dialog._camera_view.close.assert_called_once()

  def test_mici_cabin_camera_dialog_dismisses_on_ignition_only_when_active(self):
    dialog = _make_mici_base_dialog(MiciCabinCameraDialog)
    fake_pm = MagicMock()
    dialog._pm = fake_pm

    with patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.ui_state") as mock_ui_state, \
         patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.gui_app") as mock_gui, \
         patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.NavWidget._update_state") as mock_nav_update:
      # Ignition off: stays open
      mock_ui_state.ignition = False
      mock_gui.get_active_widget.return_value = dialog
      dialog._update_state()
      mock_gui.pop_widget.assert_not_called()
      mock_nav_update.assert_called_once()

      # Ignition on, not active widget: does not pop
      mock_nav_update.reset_mock()
      mock_ui_state.ignition = True
      mock_gui.get_active_widget.return_value = object()
      dialog._update_state()
      mock_gui.pop_widget.assert_not_called()
      mock_nav_update.assert_called_once()

      # Ignition on and active widget: pops immediately
      mock_nav_update.reset_mock()
      mock_gui.get_active_widget.return_value = dialog
      dialog._update_state()
      mock_gui.pop_widget.assert_called_once()
      mock_nav_update.assert_not_called()

  def test_mici_cabin_camera_dialog_opened_with_ignition_on_cleans_up_on_pop(self):
    dialog = _make_mici_base_dialog(MiciCabinCameraDialog)
    fake_pm = MagicMock()

    with patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.messaging.PubMaster", return_value=fake_pm), \
         patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.ui_state") as mock_ui_state, \
         patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.device") as mock_device, \
         patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.gui_app") as mock_gui, \
         patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.NavWidget.show_event",
               side_effect=lambda: BaseCabinCameraDialog.show_event(dialog)):
      mock_ui_state.ignition = True
      mock_gui.get_active_widget.return_value = dialog
      mock_gui.pop_widget.side_effect = dialog.hide_event

      dialog.show_event()
      dialog._update_state()

    mock_gui.pop_widget.assert_called_once()
    self.assertIsNone(dialog._pm)
    mock_ui_state.params.put_bool.assert_called_with("IsDriverViewEnabled", False)
    mock_device.set_override_interactive_timeout.assert_called_with(None)
    mock_device.remove_interactive_timeout_callback.assert_called_with(dialog._on_interactive_timeout)

  def test_base_cabin_camera_dialog_does_not_dismiss_on_ignition(self):
    dialog = _make_mici_base_dialog(BaseCabinCameraDialog)
    dd = SimpleNamespace(sunglassesProb=0.0, leftBlinkProb=0.0, rightBlinkProb=0.0,
                         leftEyeProb=1.0, rightEyeProb=1.0, phoneProb=0.0)
    dialog.driver_state_renderer.get_driver_data.return_value = dd
    dm_state = SimpleNamespace(visionPolicyState=SimpleNamespace(faceDetected=True))

    with patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.ui_state") as mock_ui_state, \
         patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.gui_app") as mock_gui, \
         patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.rl.get_time", return_value=1.0):
      mock_ui_state.ignition = True
      mock_ui_state.sm = {"driverMonitoringState": dm_state}
      mock_gui.get_active_widget.return_value = dialog
      dialog._update_state()

    mock_gui.pop_widget.assert_not_called()

  def test_dm_alert_translates_all_entries_at_lookup_time(self):
    for (vision_active, level), raw_alert in DM_ALERTS.items():
      policy = MonitoringPolicy.vision if vision_active else MonitoringPolicy.wheeltouch
      dm_state = SimpleNamespace(activePolicy=policy, alertLevel=SimpleNamespace(raw=level))
      with patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.ui_state") as mock_ui_state, \
           patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.tr", side_effect=lambda s: f"TR:{s}" if s else ""):
        mock_ui_state.sm = {"driverMonitoringState": dm_state}
        translated = dm_alert()

      self.assertIsNotNone(translated)
      assert translated is not None
      self.assertEqual(translated.text1, f"TR:{raw_alert.text1}")
      self.assertEqual(translated.text2, f"TR:{raw_alert.text2}" if raw_alert.text2 else "")
      # Original static DM_ALERTS entry remains unmodified
      self.assertFalse(raw_alert.text1.startswith("TR:"))

    # AlertLevel.none returns None
    dm_none = SimpleNamespace(activePolicy=MonitoringPolicy.vision, alertLevel=SimpleNamespace(raw=AlertLevel.none))
    with patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.ui_state") as mock_ui_state:
      mock_ui_state.sm = {"driverMonitoringState": dm_none}
      self.assertIsNone(dm_alert())

    # Sanity check ALERT_SOUNDS covers levels 1-3
    self.assertEqual(set(ALERT_SOUNDS.keys()), {AlertLevel.one, AlertLevel.two, AlertLevel.three})


class TestTiciCabinCameraDialog(unittest.TestCase):
  def tearDown(self):
    with patch("openpilot.selfdrive.ui.onroad.cabin_camera_dialog.ui_state"), \
         patch("openpilot.selfdrive.ui.onroad.cabin_camera_dialog.device"):
      gc.collect()

  def test_close_clears_driver_view_enabled_and_removes_timeout_callback(self):
    dialog = _make_tici_dialog()
    with patch("openpilot.selfdrive.ui.onroad.cabin_camera_dialog.ui_state") as mock_ui_state, \
         patch("openpilot.selfdrive.ui.onroad.cabin_camera_dialog.device") as mock_device, \
         patch("openpilot.selfdrive.ui.onroad.cabin_camera_dialog.CameraView.close") as mock_super_close:
      dialog.close()

    mock_device.remove_interactive_timeout_callback.assert_called_once_with(dialog._on_interactive_timeout)
    mock_ui_state.params.put_bool.assert_called_once_with("IsDriverViewEnabled", False, block=True)
    mock_super_close.assert_called_once()

  def test_tici_cabin_camera_dialog_dismisses_on_ignition_only_when_active(self):
    dialog = _make_tici_dialog()
    with patch("openpilot.selfdrive.ui.onroad.cabin_camera_dialog.ui_state") as mock_ui_state, \
         patch("openpilot.selfdrive.ui.onroad.cabin_camera_dialog.gui_app") as mock_gui, \
         patch("openpilot.selfdrive.ui.onroad.cabin_camera_dialog.CameraView._update_state") as mock_super_update:
      mock_ui_state.ignition = False
      mock_gui.get_active_widget.return_value = dialog
      dialog._update_state()
      mock_gui.pop_widget.assert_not_called()
      mock_super_update.assert_called_once()

      mock_super_update.reset_mock()
      mock_ui_state.ignition = True
      mock_gui.get_active_widget.return_value = object()
      dialog._update_state()
      mock_gui.pop_widget.assert_not_called()
      mock_super_update.assert_called_once()

      mock_super_update.reset_mock()
      mock_gui.get_active_widget.return_value = dialog
      dialog._update_state()
      mock_gui.pop_widget.assert_called_once()
      mock_super_update.assert_not_called()

  def test_tici_cabin_camera_dialog_renders_exit_hint_pill(self):
    dialog = _make_tici_dialog()
    rect = rl.Rectangle(0, 0, 2160, 1080)

    for has_frame in (False, True):
      dialog.frame = object() if has_frame else None
      labels: list[str] = []
      with patch("openpilot.selfdrive.ui.onroad.cabin_camera_dialog.CameraView._render"), \
           patch.object(dialog, "_draw_face_detection"), \
           patch("openpilot.selfdrive.ui.onroad.cabin_camera_dialog.gui_app.font", return_value=MagicMock()), \
           patch("openpilot.selfdrive.ui.onroad.cabin_camera_dialog.measure_text_cached", return_value=rl.Vector2(380, 40)), \
           patch("openpilot.selfdrive.ui.onroad.cabin_camera_dialog.rl.draw_rectangle_rounded") as mock_pill, \
           patch("openpilot.selfdrive.ui.onroad.cabin_camera_dialog.gui_label",
                 side_effect=lambda _r, txt, out=labels, **_kw: out.append(txt)):
        dialog._render(rect)

      mock_pill.assert_called_once()
      assert "Tap anywhere to exit" in labels


if __name__ == "__main__":
  unittest.main()
