import gc
import time
import unittest
import weakref
from unittest.mock import MagicMock, patch

from openpilot.cereal.visionipc import VisionStreamType
from openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog import (
  BaseCabinCameraDialog,
  CabinCameraDialog as MiciCabinCameraDialog,
)
from openpilot.selfdrive.ui.onroad.cabin_camera_dialog import CabinCameraDialog as TiciCabinCameraDialog
from openpilot.selfdrive.ui.onroad.cameraview import CameraView
from openpilot.selfdrive.ui.ui_state import device, ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets import Widget


class _DummyWidget(Widget):
  def _render(self, _):
    pass


def _trigger_interactive_timeout() -> None:
  device._prev_timed_out = False
  device._interaction_time = time.monotonic() - 1.0
  with (
    patch("openpilot.selfdrive.ui.ui_state.HARDWARE.set_display_power"),
    patch.object(gui_app, "set_should_render"),
  ):
    device._update_wakefulness()


class TestCallbackRegistration(unittest.TestCase):
  def setUp(self):
    self._orig_timeout_callbacks = list(device._interactive_timeout_callbacks)
    self._orig_offroad_callbacks = list(ui_state._offroad_transition_callbacks)
    self._orig_prev_timed_out = device._prev_timed_out
    self._orig_interaction_time = device._interaction_time
    self._orig_started = ui_state.started
    self._orig_started_prev = ui_state._started_prev

  def tearDown(self):
    device._interactive_timeout_callbacks[:] = self._orig_timeout_callbacks
    ui_state._offroad_transition_callbacks[:] = self._orig_offroad_callbacks
    device._prev_timed_out = self._orig_prev_timed_out
    device._interaction_time = self._orig_interaction_time
    ui_state.started = self._orig_started
    ui_state._started_prev = self._orig_started_prev

  def test_device_timeout_callback_removal_is_idempotent(self):
    cb = MagicMock()
    device.add_interactive_timeout_callback(cb)
    device.add_interactive_timeout_callback(cb)
    assert device._interactive_timeout_callbacks.count(cb) == 1

    device.remove_interactive_timeout_callback(cb)
    assert cb not in device._interactive_timeout_callbacks

    # Removing again or removing an unregistered callback is a safe no-op
    device.remove_interactive_timeout_callback(cb)
    device.remove_interactive_timeout_callback(MagicMock())

  def test_ui_state_offroad_callback_removal_is_idempotent(self):
    cb = MagicMock()
    ui_state.add_offroad_transition_callback(cb)
    ui_state.add_offroad_transition_callback(cb)
    assert ui_state._offroad_transition_callbacks.count(cb) == 1

    ui_state.remove_offroad_transition_callback(cb)
    assert cb not in ui_state._offroad_transition_callbacks

    # Removing again or removing an unregistered callback is a safe no-op
    ui_state.remove_offroad_transition_callback(cb)
    ui_state.remove_offroad_transition_callback(MagicMock())

  def test_device_timeout_dispatch_allows_self_removal(self):
    called: list[str] = []

    def cb1():
      called.append("cb1")
      device.remove_interactive_timeout_callback(cb1)

    def cb2():
      called.append("cb2")

    device._interactive_timeout_callbacks.clear()
    device.add_interactive_timeout_callback(cb1)
    device.add_interactive_timeout_callback(cb2)

    _trigger_interactive_timeout()

    assert called == ["cb1", "cb2"]
    assert cb1 not in device._interactive_timeout_callbacks
    assert cb2 in device._interactive_timeout_callbacks

  def test_ui_state_offroad_dispatch_allows_self_removal(self):
    called: list[str] = []

    def cb1():
      called.append("cb1")
      ui_state.remove_offroad_transition_callback(cb1)

    def cb2():
      called.append("cb2")

    ui_state._offroad_transition_callbacks.clear()
    ui_state.add_offroad_transition_callback(cb1)
    ui_state.add_offroad_transition_callback(cb2)

    ui_state._started_prev = False
    ui_state.started = True
    ui_state._update_status()

    assert called == ["cb1", "cb2"]
    assert cb1 not in ui_state._offroad_transition_callbacks
    assert cb2 in ui_state._offroad_transition_callbacks


class TestCameraViewAndCabinCameraDialogCallbacks(unittest.TestCase):
  def setUp(self):
    self._orig_timeout_callbacks = list(device._interactive_timeout_callbacks)
    self._orig_offroad_callbacks = list(ui_state._offroad_transition_callbacks)
    self._orig_nav_stack = list(gui_app._nav_stack)
    self._orig_override_timeout = device._override_interactive_timeout
    self._orig_prev_timed_out = device._prev_timed_out
    self._orig_interaction_time = device._interaction_time

    device._interactive_timeout_callbacks.clear()
    ui_state._offroad_transition_callbacks.clear()
    gui_app._nav_stack.clear()

  def tearDown(self):
    gui_app._nav_stack[:] = self._orig_nav_stack
    device._interactive_timeout_callbacks[:] = self._orig_timeout_callbacks
    ui_state._offroad_transition_callbacks[:] = self._orig_offroad_callbacks
    device._override_interactive_timeout = self._orig_override_timeout
    device._prev_timed_out = self._orig_prev_timed_out
    device._interaction_time = self._orig_interaction_time

  def test_camera_view_unregisters_offroad_callback_on_close(self):
    with patch("openpilot.selfdrive.ui.onroad.cameraview.VisionIpcClient", side_effect=lambda *args, **kwargs: MagicMock()):
      view = CameraView("camerad", VisionStreamType.VISION_STREAM_CABIN)
      assert view._offroad_transition in ui_state._offroad_transition_callbacks

      view.close()
      assert view._offroad_transition not in ui_state._offroad_transition_callbacks

      # Calling close() repeatedly is safe
      view.close()

      ref = weakref.ref(view)
      del view
      gc.collect()
      assert ref() is None

  def test_tici_cabin_camera_dialog_timeout_scoping_and_gc(self):
    base = _DummyWidget()
    gui_app.push_widget(base)

    with (
      patch("openpilot.selfdrive.ui.onroad.cameraview.VisionIpcClient", side_effect=lambda *args, **kwargs: MagicMock()),
      patch.object(gui_app, "texture", return_value=MagicMock()),
      patch.object(ui_state.params, "put_bool"),
    ):
      for _ in range(3):
        dialog = TiciCabinCameraDialog()
        assert dialog._on_interactive_timeout not in device._interactive_timeout_callbacks

        gui_app.push_widget(dialog)
        assert dialog._on_interactive_timeout in device._interactive_timeout_callbacks
        assert dialog._offroad_transition in ui_state._offroad_transition_callbacks

        # Timeout while another widget is active must not pop that unrelated widget
        overlay = _DummyWidget()
        gui_app.push_widget(overlay)
        _trigger_interactive_timeout()
        assert gui_app.get_active_widget() is overlay

        gui_app.pop_widget()
        assert gui_app.get_active_widget() is dialog

        # Timeout while dialog is active pops the dialog and cleans up callbacks
        _trigger_interactive_timeout()
        assert gui_app.get_active_widget() is base
        assert len(device._interactive_timeout_callbacks) == 0
        assert len(ui_state._offroad_transition_callbacks) == 0

        ref = weakref.ref(dialog)
        del dialog
        gc.collect()
        assert ref() is None

      # Subsequent timeout with an unrelated screen active does not pop it
      unrelated = _DummyWidget()
      gui_app.push_widget(unrelated)
      _trigger_interactive_timeout()
      assert gui_app.get_active_widget() is unrelated

  def test_mici_cabin_camera_dialog_timeout_scoping_and_gc(self):
    base = _DummyWidget()
    gui_app.push_widget(base)

    with (
      patch("openpilot.selfdrive.ui.onroad.cameraview.VisionIpcClient", side_effect=lambda *args, **kwargs: MagicMock()),
      patch.object(gui_app, "texture", return_value=MagicMock()),
      patch.object(gui_app, "font", return_value=MagicMock()),
      patch.object(ui_state.params, "put_bool"),
      patch.object(ui_state.params, "remove"),
      patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.messaging.PubMaster", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.onroad.driver_state.glow_highlight_texture", return_value=MagicMock()),
    ):
      for _ in range(3):
        dialog = MiciCabinCameraDialog()
        assert dialog._on_interactive_timeout not in device._interactive_timeout_callbacks

        gui_app.push_widget(dialog)
        assert dialog._on_interactive_timeout in device._interactive_timeout_callbacks
        assert dialog._camera_view._offroad_transition in ui_state._offroad_transition_callbacks

        # Timeout while another widget is active must not pop that unrelated widget
        overlay = _DummyWidget()
        gui_app.push_widget(overlay)
        _trigger_interactive_timeout()
        assert gui_app.get_active_widget() is overlay

        gui_app.pop_widget()
        assert gui_app.get_active_widget() is dialog

        # Timeout while dialog is active pops the dialog and releases its camera view
        _trigger_interactive_timeout()
        assert gui_app.get_active_widget() is base
        assert len(device._interactive_timeout_callbacks) == 0
        assert len(ui_state._offroad_transition_callbacks) == 0

        dialog_ref = weakref.ref(dialog)
        camera_ref = weakref.ref(dialog._camera_view)
        del dialog
        gc.collect()
        assert dialog_ref() is None
        assert camera_ref() is None

      # Subsequent timeout with an unrelated screen active does not pop it
      unrelated = _DummyWidget()
      gui_app.push_widget(unrelated)
      _trigger_interactive_timeout()
      assert gui_app.get_active_widget() is unrelated

  def test_direct_close_without_hide_event_is_idempotent(self):
    with (
      patch("openpilot.selfdrive.ui.onroad.cameraview.VisionIpcClient", side_effect=lambda *args, **kwargs: MagicMock()),
      patch.object(gui_app, "texture", return_value=MagicMock()),
      patch.object(gui_app, "font", return_value=MagicMock()),
      patch.object(ui_state.params, "put_bool"),
      patch.object(ui_state.params, "remove"),
      patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.messaging.PubMaster", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.onroad.driver_state.glow_highlight_texture", return_value=MagicMock()),
    ):
      for dialog_cls in (TiciCabinCameraDialog, MiciCabinCameraDialog):
        dialog = dialog_cls()
        dialog.show_event()
        assert len(device._interactive_timeout_callbacks) == 1
        assert len(ui_state._offroad_transition_callbacks) == 1

        dialog.close()
        dialog.close()
        assert len(device._interactive_timeout_callbacks) == 0
        assert len(ui_state._offroad_transition_callbacks) == 0

  def test_mici_base_dialog_hide_event_preserves_camera_view(self):
    with (
      patch("openpilot.selfdrive.ui.onroad.cameraview.VisionIpcClient", side_effect=lambda *args, **kwargs: MagicMock()),
      patch.object(gui_app, "texture", return_value=MagicMock()),
      patch.object(gui_app, "font", return_value=MagicMock()),
      patch.object(ui_state.params, "put_bool"),
      patch.object(ui_state.params, "remove"),
      patch("openpilot.selfdrive.ui.mici.onroad.cabin_camera_dialog.messaging.PubMaster", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.onroad.driver_state.glow_highlight_texture", return_value=MagicMock()),
    ):
      dialog = BaseCabinCameraDialog()
      dialog.show_event()
      dialog.hide_event()

      # BaseCabinCameraDialog must not close its camera view on hide_event (reused in onboarding)
      assert dialog._camera_view._offroad_transition in ui_state._offroad_transition_callbacks
      assert dialog._camera_view.client is not None

      dialog.close()
      assert len(ui_state._offroad_transition_callbacks) == 0
