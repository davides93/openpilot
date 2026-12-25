import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import raylib_nb as rl

from openpilot.cereal import log
from openpilot.common.transformations.camera import DEVICE_CAMERAS, view_frame_from_device_frame
from openpilot.common.transformations.orientation import rot_from_euler
from openpilot.selfdrive.ui.mici.onroad.augmented_road_view import (
  AugmentedRoadView as MiciAugmentedRoadView,
  BookmarkIcon,
)
from openpilot.selfdrive.ui.mici.onroad.cameraview import CameraView as MiciCameraView
from openpilot.selfdrive.ui.onroad import augmented_road_view as standard_arv
from openpilot.selfdrive.ui.onroad.alert_renderer import Alert
from openpilot.selfdrive.ui.onroad.augmented_road_view import (
  AugmentedRoadView as StandardAugmentedRoadView,
  BOOKMARK_CONFIRM_DURATION,
  BaseAugmentedRoadView,
  CALIBRATED,
  DEFAULT_DEVICE_CAMERA,
  INF_POINT,
  NARROW_ROAD_CAM,
  WIDE_CAM,
)
from openpilot.selfdrive.ui.onroad.cameraview import CameraView as BaseCameraView
from openpilot.selfdrive.ui.onroad.hud_renderer import COLORS as HUD_COLORS, UI_CONFIG as HUD_UI_CONFIG
from openpilot.system.ui.lib.application import MousePos


def _make_sm(
  *,
  v_ego: float = 0.0,
  openpilot_long: bool = True,
  calib_frame: int = 1,
  calib_updated: bool = False,
  calib_valid: bool = True,
  rpy_calib: list[float] | None = None,
  cal_status=CALIBRATED,
  wide_from_device_euler: list[float] | None = None,
  device_type: str = "tici",
  sensor: str = "ar0231",
  seen_camera: bool = False,
  seen_device: bool = False,
):
  calib = SimpleNamespace(
    rpyCalib=rpy_calib if rpy_calib is not None else [0.0, 0.0, 0.0],
    calStatus=cal_status,
  )
  if wide_from_device_euler is not None:
    calib.wideFromDeviceEuler = wide_from_device_euler

  data = {
    'carParams': SimpleNamespace(openpilotLongitudinalControl=openpilot_long),
    'carState': SimpleNamespace(vEgo=v_ego),
    'extrinsicsCalibration': calib,
    'deviceState': SimpleNamespace(deviceType=device_type),
    'narrowRoadCameraState': SimpleNamespace(sensor=sensor),
  }

  sm = MagicMock()
  sm.__getitem__.side_effect = lambda key: data[key]
  sm.recv_frame = {'extrinsicsCalibration': calib_frame}
  sm.updated = {'extrinsicsCalibration': calib_updated}
  sm.valid = {'extrinsicsCalibration': calib_valid}
  sm.seen = {'narrowRoadCameraState': seen_camera, 'deviceState': seen_device}
  return sm


def _reference_frame_and_model_matrices(
  *,
  is_mici: bool,
  is_wide_camera: bool,
  v_ego: float,
  content_rect: rl.Rectangle,
  view_from_calib: np.ndarray,
  view_from_wide_calib: np.ndarray,
  device_camera=DEFAULT_DEVICE_CAMERA,
) -> tuple[np.ndarray, np.ndarray]:
  intrinsic = device_camera.wide_road.intrinsics if is_wide_camera else device_camera.narrow_road.intrinsics
  calibration = view_from_wide_calib if is_wide_camera else view_from_calib

  if is_mici:
    zoom = 0.7 * 1.5 if is_wide_camera else np.interp(v_ego, [10, 30], [0.8, 1.0])
    y_bias = 20.0
    origin_x, origin_y = 0.0, 0.0
  else:
    zoom = 2.0 if is_wide_camera else 1.1
    y_bias = 0.0
    origin_x, origin_y = content_rect.x, content_rect.y

  calib_transform = intrinsic @ calibration
  kep = calib_transform @ INF_POINT

  w, h = content_rect.width, content_rect.height
  cx, cy = intrinsic[0, 2], intrinsic[1, 2]
  zoom = max(zoom, w / (2 * cx), h / (2 * cy))

  margin = 5
  max_x_offset = max(0.0, cx * zoom - w / 2 - margin)
  max_y_offset = max(0.0, cy * zoom - h / 2 - margin)

  if abs(kep[2]) > 1e-6:
    x_offset = np.clip((kep[0] / kep[2] - cx) * zoom, -max_x_offset, max_x_offset)
    y_offset = np.clip((kep[1] / kep[2] - cy) * zoom + y_bias, -max_y_offset, max_y_offset)
  else:
    x_offset, y_offset = 0, 0

  frame_matrix = np.array([
    [zoom * 2 * cx / w, 0, -x_offset / w * 2],
    [0, zoom * 2 * cy / h, -y_offset / h * 2],
    [0, 0, 1.0],
  ])
  video_transform = np.array([
    [zoom, 0.0, (w / 2 + origin_x - x_offset) - (cx * zoom)],
    [0.0, zoom, (h / 2 + origin_y - y_offset) - (cy * zoom)],
    [0.0, 0.0, 1.0],
  ])
  return frame_matrix, video_transform @ calib_transform


def _make_standard_view(stream_type=NARROW_ROAD_CAM) -> tuple[StandardAugmentedRoadView, MagicMock, MagicMock]:
  view = object.__new__(StandardAugmentedRoadView)
  view._clients = {}
  view._stream_type = stream_type
  view.available_streams = {NARROW_ROAD_CAM, WIDE_CAM}
  view.device_camera = None
  view.view_from_calib = view_frame_from_device_frame.copy()
  view.view_from_wide_calib = view_frame_from_device_frame.copy()
  view._matrix_cache_key = None
  view._cached_matrix = None
  view._content_rect = rl.Rectangle(30.0, 30.0, 2100.0, 1020.0)
  renderer_mock = MagicMock()
  switch_mock = MagicMock()
  view.model_renderer = renderer_mock
  view.switch_stream = switch_mock
  return view, switch_mock, renderer_mock


def _make_mici_view(stream_type=NARROW_ROAD_CAM) -> tuple[MiciAugmentedRoadView, MagicMock, MagicMock]:
  view = object.__new__(MiciAugmentedRoadView)
  view._clients = {}
  view._navigation = MagicMock()
  view._stream_type = stream_type
  view.available_streams = {NARROW_ROAD_CAM, WIDE_CAM}
  view.device_camera = None
  view.view_from_calib = view_frame_from_device_frame.copy()
  view.view_from_wide_calib = view_frame_from_device_frame.copy()
  view._matrix_cache_key = None
  view._cached_matrix = None
  view._content_rect = rl.Rectangle(92.0, 10.0, 444.0, 240.0)
  renderer_mock = MagicMock()
  switch_mock = MagicMock()
  view._model_renderer = renderer_mock
  view.switch_stream = switch_mock
  return view, switch_mock, renderer_mock


class TestBaseAugmentedRoadView(unittest.TestCase):
  def test_inheritance_and_mro(self):
    assert issubclass(StandardAugmentedRoadView, BaseAugmentedRoadView)
    assert issubclass(MiciAugmentedRoadView, BaseAugmentedRoadView)
    assert issubclass(MiciAugmentedRoadView, MiciCameraView)

    mici_mro = MiciAugmentedRoadView.__mro__
    assert mici_mro.index(MiciCameraView) < mici_mro.index(BaseAugmentedRoadView) < mici_mro.index(BaseCameraView)
    assert MiciAugmentedRoadView._frame_color is MiciCameraView._frame_color

    for method_name in ("_switch_stream_if_needed", "_update_calibration", "_calc_frame_matrix"):
      assert getattr(StandardAugmentedRoadView, method_name) is getattr(BaseAugmentedRoadView, method_name)
      assert getattr(MiciAugmentedRoadView, method_name) is getattr(BaseAugmentedRoadView, method_name)

  def test_mici_cooperative_init_calls_each_parent_once(self):
    init_calls: list[str] = []

    orig_mici_cam_init = MiciCameraView.__init__
    orig_base_arv_init = BaseAugmentedRoadView.__init__
    orig_base_cam_init = BaseCameraView.__init__

    def tracked_mici_cam_init(self, name, stream_type):
      init_calls.append("MiciCameraView")
      orig_mici_cam_init(self, name, stream_type)

    def tracked_base_arv_init(self, name, stream_type):
      init_calls.append("BaseAugmentedRoadView")
      orig_base_arv_init(self, name, stream_type)

    def tracked_base_cam_init(self, name, stream_type):
      init_calls.append("BaseCameraView")
      orig_base_cam_init(self, name, stream_type)

    with (
      patch.object(MiciCameraView, "__init__", tracked_mici_cam_init),
      patch.object(BaseAugmentedRoadView, "__init__", tracked_base_arv_init),
      patch.object(BaseCameraView, "__init__", tracked_base_cam_init),
      patch("openpilot.selfdrive.ui.onroad.cameraview.VisionIpcClient", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.onroad.cameraview.ui_state.add_offroad_transition_callback"),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.BookmarkIcon", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.NavigationPanel", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.ModelRenderer", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.HudRenderer", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.LongIndicator", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.AlertRenderer", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.DriverStateRenderer", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.StatusFade", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.ConfidenceBall", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.UnifiedLabel", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.gui_app.texture", return_value=MagicMock()),
    ):
      view = MiciAugmentedRoadView(bookmark_callback=lambda: None)
      try:
        assert init_calls == ["MiciCameraView", "BaseAugmentedRoadView", "BaseCameraView"]
        assert view._enhance_driver is False
        assert view.device_camera is None
        assert view._matrix_cache_key is None
        assert view._cached_matrix is None
      finally:
        view.close()

  def test_switch_stream_if_needed_hysteresis(self):
    for factory in (_make_standard_view, _make_mici_view):
      view, switch_mock, _ = factory(NARROW_ROAD_CAM)
      # Below WIDE_CAM_MAX_SPEED (5.0): switch to wide
      view._switch_stream_if_needed(_make_sm(v_ego=4.9, openpilot_long=True))
      switch_mock.assert_called_once_with(WIDE_CAM)

      # Hysteresis zone [5.0, 10.0]: keep current stream
      for v_ego in (5.0, 7.5, 10.0):
        switch_mock.reset_mock()
        view._stream_type = WIDE_CAM
        view._switch_stream_if_needed(_make_sm(v_ego=v_ego, openpilot_long=True))
        switch_mock.assert_not_called()

        view._stream_type = NARROW_ROAD_CAM
        view._switch_stream_if_needed(_make_sm(v_ego=v_ego, openpilot_long=True))
        switch_mock.assert_not_called()

      # Above ROAD_CAM_MIN_SPEED (10.0): switch to narrow
      switch_mock.reset_mock()
      view._stream_type = WIDE_CAM
      view._switch_stream_if_needed(_make_sm(v_ego=10.1, openpilot_long=True))
      switch_mock.assert_called_once_with(NARROW_ROAD_CAM)

      # Without openpilot longitudinal control: force narrow
      switch_mock.reset_mock()
      view._stream_type = WIDE_CAM
      view._switch_stream_if_needed(_make_sm(v_ego=0.0, openpilot_long=False))
      switch_mock.assert_called_once_with(NARROW_ROAD_CAM)

      # Without wide stream available: force narrow
      switch_mock.reset_mock()
      view._stream_type = WIDE_CAM
      view.available_streams = {NARROW_ROAD_CAM}
      view._switch_stream_if_needed(_make_sm(v_ego=0.0, openpilot_long=True))
      switch_mock.assert_called_once_with(NARROW_ROAD_CAM)

  def test_update_calibration(self):
    for factory in (_make_standard_view, _make_mici_view):
      view, _, _ = factory()

      # Invalid or uncalibrated input should not modify calibration matrices
      initial_calib = view.view_from_calib.copy()
      sm_uncalibrated = _make_sm(
        calib_updated=True,
        calib_valid=True,
        rpy_calib=[0.1, 0.2, 0.3],
        cal_status=0,
      )
      with patch.object(standard_arv, "ui_state", SimpleNamespace(sm=sm_uncalibrated)):
        view._update_calibration()
      np.testing.assert_array_equal(view.view_from_calib, initial_calib)

      # Malformed rpyCalib length should be ignored
      sm_bad_len = _make_sm(
        calib_updated=True,
        calib_valid=True,
        rpy_calib=[0.1, 0.2],
        cal_status=CALIBRATED,
      )
      with patch.object(standard_arv, "ui_state", SimpleNamespace(sm=sm_bad_len)):
        view._update_calibration()
      np.testing.assert_array_equal(view.view_from_calib, initial_calib)

      # Valid calibration + device camera discovery + wideFromDeviceEuler
      rpy = [0.01, -0.02, 0.03]
      wide_euler = [0.005, -0.01, 0.015]
      sm_valid = _make_sm(
        calib_updated=True,
        calib_valid=True,
        rpy_calib=rpy,
        cal_status=CALIBRATED,
        wide_from_device_euler=wide_euler,
        seen_camera=True,
        seen_device=True,
        device_type="tici",
        sensor="ar0231",
      )
      with patch.object(standard_arv, "ui_state", SimpleNamespace(sm=sm_valid)):
        view._update_calibration()

      assert view.device_camera == DEVICE_CAMERAS[("tici", "ar0231")]
      expected_device_from_calib = rot_from_euler(rpy)
      expected_calib = view_frame_from_device_frame @ expected_device_from_calib
      expected_wide = view_frame_from_device_frame @ rot_from_euler(wide_euler) @ expected_device_from_calib
      np.testing.assert_allclose(view.view_from_calib, expected_calib, rtol=0, atol=1e-12)
      np.testing.assert_allclose(view.view_from_wide_calib, expected_wide, rtol=0, atol=1e-12)

  def test_standard_calc_frame_matrix_matches_reference(self):
    rect = rl.Rectangle(30.0, 30.0, 2100.0, 1020.0)
    for stream_type in (NARROW_ROAD_CAM, WIDE_CAM):
      for v_ego in (0.0, 5.0, 10.0, 20.0, 30.0, 50.0):
        for rpy in ((0.0, 0.0, 0.0), (0.01, -0.02, 0.03), (0.0, 0.4, -0.4)):
          view, _, renderer_mock = _make_standard_view(stream_type)
          view._content_rect = rect
          calib = view_frame_from_device_frame @ rot_from_euler(rpy)
          view.view_from_calib = calib
          view.view_from_wide_calib = calib

          sm = _make_sm(v_ego=v_ego, calib_frame=7)
          with patch.object(standard_arv, "ui_state", SimpleNamespace(sm=sm)):
            frame_matrix = view._calc_frame_matrix(rect)

          expected_frame, expected_model = _reference_frame_and_model_matrices(
            is_mici=False,
            is_wide_camera=(stream_type == WIDE_CAM),
            v_ego=v_ego,
            content_rect=rect,
            view_from_calib=calib,
            view_from_wide_calib=calib,
          )
          np.testing.assert_allclose(frame_matrix, expected_frame, rtol=0, atol=1e-12)
          renderer_mock.set_transform.assert_called_once()
          actual_model = renderer_mock.set_transform.call_args[0][0]
          np.testing.assert_allclose(actual_model, expected_model, rtol=0, atol=1e-12)

  def test_mici_calc_frame_matrix_matches_reference(self):
    rect = rl.Rectangle(92.0, 10.0, 444.0, 240.0)
    for stream_type in (NARROW_ROAD_CAM, WIDE_CAM):
      for v_ego in (0.0, 5.0, 10.0, 15.0, 20.0, 30.0, 45.0):
        for rpy in ((0.0, 0.0, 0.0), (0.01, -0.02, 0.03), (0.0, 0.4, -0.4)):
          view, _, renderer_mock = _make_mici_view(stream_type)
          view._content_rect = rect
          calib = view_frame_from_device_frame @ rot_from_euler(rpy)
          view.view_from_calib = calib
          view.view_from_wide_calib = calib

          sm = _make_sm(v_ego=v_ego, calib_frame=11)
          with (
            patch.object(standard_arv, "ui_state", SimpleNamespace(sm=sm)),
            patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.ui_state", SimpleNamespace(sm=sm)),
          ):
            frame_matrix = view._calc_frame_matrix(rect)

          expected_frame, expected_model = _reference_frame_and_model_matrices(
            is_mici=True,
            is_wide_camera=(stream_type == WIDE_CAM),
            v_ego=v_ego,
            content_rect=rect,
            view_from_calib=calib,
            view_from_wide_calib=calib,
          )
          np.testing.assert_allclose(frame_matrix, expected_frame, rtol=0, atol=1e-12)
          renderer_mock.set_transform.assert_called_once()
          actual_model = renderer_mock.set_transform.call_args[0][0]
          np.testing.assert_allclose(actual_model, expected_model, rtol=0, atol=1e-12)

  def test_invalid_calibration_degenerate_vanishing_point(self):
    degenerate_calib = np.zeros((3, 3))
    for is_mici, factory in ((False, _make_standard_view), (True, _make_mici_view)):
      for stream_type in (NARROW_ROAD_CAM, WIDE_CAM):
        view, _, renderer_mock = factory(stream_type)
        view.view_from_calib = degenerate_calib
        view.view_from_wide_calib = degenerate_calib
        sm = _make_sm(v_ego=15.0, calib_frame=3)
        with (
          patch.object(standard_arv, "ui_state", SimpleNamespace(sm=sm)),
          patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.ui_state", SimpleNamespace(sm=sm)),
        ):
          frame_matrix = view._calc_frame_matrix(view._content_rect)

        expected_frame, expected_model = _reference_frame_and_model_matrices(
          is_mici=is_mici,
          is_wide_camera=(stream_type == WIDE_CAM),
          v_ego=15.0,
          content_rect=view._content_rect,
          view_from_calib=degenerate_calib,
          view_from_wide_calib=degenerate_calib,
        )
        np.testing.assert_allclose(frame_matrix, expected_frame, rtol=0, atol=1e-12)
        actual_model = renderer_mock.set_transform.call_args[0][0]
        np.testing.assert_allclose(actual_model, expected_model, rtol=0, atol=1e-12)

  def test_matrix_caching_behavior(self):
    # Standard view: cache is independent of vEgo
    std_view, _, std_renderer = _make_standard_view(NARROW_ROAD_CAM)
    sm1 = _make_sm(v_ego=10.0, calib_frame=1)
    sm2 = _make_sm(v_ego=25.0, calib_frame=1)
    with patch.object(standard_arv, "ui_state", SimpleNamespace(sm=sm1)):
      m1 = std_view._calc_frame_matrix(std_view._content_rect)
    with patch.object(standard_arv, "ui_state", SimpleNamespace(sm=sm2)):
      m2 = std_view._calc_frame_matrix(std_view._content_rect)
    assert m1 is m2
    assert std_renderer.set_transform.call_count == 1

    # Mici view: cache stays hot during scroll (x/y change) and within 0.1 vEgo bucket, misses on speed change
    mici_view, _, mici_renderer = _make_mici_view(NARROW_ROAD_CAM)
    sm_a = _make_sm(v_ego=15.01, calib_frame=1)
    sm_b = _make_sm(v_ego=15.04, calib_frame=1)
    sm_c = _make_sm(v_ego=20.0, calib_frame=1)
    with (
      patch.object(standard_arv, "ui_state", SimpleNamespace(sm=sm_a)),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.ui_state", SimpleNamespace(sm=sm_a)),
    ):
      ma = mici_view._calc_frame_matrix(mici_view._content_rect)
    mici_view._content_rect = rl.Rectangle(150.0, 25.0, 444.0, 240.0)
    with (
      patch.object(standard_arv, "ui_state", SimpleNamespace(sm=sm_b)),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.ui_state", SimpleNamespace(sm=sm_b)),
    ):
      mb = mici_view._calc_frame_matrix(mici_view._content_rect)
    assert ma is mb
    assert mici_renderer.set_transform.call_count == 1

    with (
      patch.object(standard_arv, "ui_state", SimpleNamespace(sm=sm_c)),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.ui_state", SimpleNamespace(sm=sm_c)),
    ):
      mc = mici_view._calc_frame_matrix(mici_view._content_rect)
    assert mc is not ma
    assert mici_renderer.set_transform.call_count == 2


class TestStandardBookmarkButton(unittest.TestCase):
  def _make_view_with_bookmark(self, bookmark_cb: MagicMock | None = None) -> tuple[StandardAugmentedRoadView, MagicMock, MagicMock]:
    cb = bookmark_cb if bookmark_cb is not None else MagicMock()
    click_cb = MagicMock()
    hud_mock = MagicMock(personality_rect=None)
    hud_mock.handle_personality_tap.return_value = False
    fake_tex = SimpleNamespace(width=HUD_UI_CONFIG.readiness_icon_size, height=HUD_UI_CONFIG.readiness_icon_size)
    with (
      patch("openpilot.selfdrive.ui.onroad.cameraview.VisionIpcClient", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.onroad.cameraview.ui_state.add_offroad_transition_callback"),
      patch("openpilot.selfdrive.ui.onroad.augmented_road_view.ModelRenderer", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.onroad.augmented_road_view.HudRenderer", return_value=hud_mock),
      patch("openpilot.selfdrive.ui.onroad.augmented_road_view.AlertRenderer", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.onroad.augmented_road_view.DriverStateRenderer", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.onroad.augmented_road_view.gui_app.texture", return_value=fake_tex),
    ):
      view = StandardAugmentedRoadView(bookmark_callback=cb)
    view._hud_renderer.handle_personality_tap.return_value = False
    view.set_click_callback(click_cb)
    view._content_rect = rl.Rectangle(30.0, 30.0, 2100.0, 1020.0)
    return view, cb, click_cb

  def test_tap_inside_bookmark_button_invokes_callback_and_debounces(self):
    view, bookmark_cb, click_cb = self._make_view_with_bookmark()
    btn_rect = view._get_bookmark_button_rect(view._content_rect)
    tap_pos = MousePos(btn_rect.x + btn_rect.width / 2, btn_rect.y + btn_rect.height / 2)

    now = 10.0
    fake_ui_state = SimpleNamespace(started=True, sm=_make_sm())
    with (
      patch.object(standard_arv, "ui_state", fake_ui_state),
      patch.object(standard_arv, "get_alert", return_value=None),
      patch("openpilot.selfdrive.ui.onroad.augmented_road_view.rl.get_time", side_effect=lambda: now),
    ):
      # First tap triggers bookmark without toggling sidebar
      view._handle_mouse_press(tap_pos)
      bookmark_cb.assert_called_once()
      click_cb.assert_not_called()
      assert view._is_bookmark_confirmed()

      # Tap inside 1.5s confirmation window is debounced and still does not toggle sidebar
      now = 10.0 + BOOKMARK_CONFIRM_DURATION - 0.1
      view._handle_mouse_press(tap_pos)
      bookmark_cb.assert_called_once()
      click_cb.assert_not_called()
      assert view._is_bookmark_confirmed()

      # After 1.5s expires, confirmation clears and next tap triggers bookmark again
      now = 10.0 + BOOKMARK_CONFIRM_DURATION
      assert not view._is_bookmark_confirmed()
      view._handle_mouse_press(tap_pos)
      assert bookmark_cb.call_count == 2
      click_cb.assert_not_called()

  def test_tap_outside_bookmark_button_still_toggles_sidebar(self):
    view, bookmark_cb, click_cb = self._make_view_with_bookmark()
    fake_ui_state = SimpleNamespace(started=True, sm=_make_sm())
    with (
      patch.object(standard_arv, "ui_state", fake_ui_state),
      patch.object(standard_arv, "get_alert", return_value=None),
    ):
      view._handle_mouse_press(MousePos(500.0, 500.0))
      bookmark_cb.assert_not_called()
      click_cb.assert_called_once()

  def test_full_screen_alert_hides_and_disables_bookmark_button(self):
    view, bookmark_cb, click_cb = self._make_view_with_bookmark()
    btn_rect = view._get_bookmark_button_rect(view._content_rect)
    tap_pos = MousePos(btn_rect.x + btn_rect.width / 2, btn_rect.y + btn_rect.height / 2)
    fake_ui_state = SimpleNamespace(started=True, sm=_make_sm())

    full_alert = Alert(size=int(log.SelfdriveState.AlertSize.full))
    with (
      patch.object(standard_arv, "ui_state", fake_ui_state),
      patch.object(standard_arv, "get_alert", return_value=full_alert),
    ):
      assert not view._is_bookmark_button_visible()
      view._handle_mouse_press(tap_pos)
      bookmark_cb.assert_not_called()
      click_cb.assert_called_once()

    # Mid-size bottom alerts do not hide the top-right bookmark button
    mid_alert = Alert(size=int(log.SelfdriveState.AlertSize.mid))
    with (
      patch.object(standard_arv, "ui_state", fake_ui_state),
      patch.object(standard_arv, "get_alert", return_value=mid_alert),
    ):
      assert view._is_bookmark_button_visible()

  def test_bookmark_button_does_not_overlap_personality_pill(self):
    view, bookmark_cb, click_cb = self._make_view_with_bookmark()
    content_rect = view._content_rect
    default_rect = view._get_bookmark_button_rect(content_rect)

    pill = rl.Rectangle(content_rect.x + content_rect.width - 60 - 320, default_rect.y - 12, 320, 160)
    view._hud_renderer.personality_rect = pill
    view._hud_renderer.handle_personality_tap.return_value = True
    btn_rect = view._get_bookmark_button_rect(content_rect)
    assert btn_rect.x + btn_rect.width < pill.x
    assert btn_rect.y == default_rect.y

    fake_ui_state = SimpleNamespace(started=True, sm=_make_sm())
    with (
      patch.object(standard_arv, "ui_state", fake_ui_state),
      patch.object(standard_arv, "get_alert", return_value=None),
      patch("openpilot.selfdrive.ui.onroad.augmented_road_view.rl.get_time", return_value=30.0),
    ):
      view._handle_mouse_press(MousePos(pill.x + pill.width / 2, pill.y + pill.height / 2))
      bookmark_cb.assert_not_called()
      view._hud_renderer.handle_personality_tap.assert_called_once()

      view._handle_mouse_press(MousePos(btn_rect.x + btn_rect.width / 2, btn_rect.y + btn_rect.height / 2))
      bookmark_cb.assert_called_once()
      view._hud_renderer.handle_personality_tap.assert_called_once()
      click_cb.assert_not_called()

  def test_bookmark_button_bounds_and_confirmation_ring_color(self):
    view, _, _ = self._make_view_with_bookmark()
    # Both sidebar closed and sidebar open rects keep button inside _content_rect and aligned with readiness badge
    for content_rect in (rl.Rectangle(30.0, 30.0, 2100.0, 1020.0), rl.Rectangle(330.0, 30.0, 1800.0, 1020.0)):
      btn_rect = view._get_bookmark_button_rect(content_rect)
      assert btn_rect.x >= content_rect.x
      assert btn_rect.x + btn_rect.width <= content_rect.x + content_rect.width
      assert btn_rect.y >= content_rect.y
      expected_center_y = content_rect.y + 45 + HUD_UI_CONFIG.set_speed_height / 2
      assert btn_rect.y + btn_rect.height / 2 == expected_center_y

    now = 20.0
    with (
      patch("openpilot.selfdrive.ui.onroad.augmented_road_view.rl.get_time", side_effect=lambda: now),
      patch("openpilot.selfdrive.ui.onroad.augmented_road_view.rl.draw_circle"),
      patch("openpilot.selfdrive.ui.onroad.augmented_road_view.rl.draw_ring") as draw_ring,
      patch("openpilot.selfdrive.ui.onroad.augmented_road_view.rl.draw_texture_v"),
    ):
      # Idle state uses translucent border
      view._draw_bookmark_button(view._content_rect)
      assert draw_ring.call_args.args[-1] == HUD_COLORS.BORDER_TRANSLUCENT

      # Confirmed state uses green ring
      view._bookmark_triggered_time = now
      view._draw_bookmark_button(view._content_rect)
      assert draw_ring.call_args.args[-1] == HUD_COLORS.ENGAGED

      # After 1.5s reverts to idle translucent border
      now = 20.0 + BOOKMARK_CONFIRM_DURATION
      view._draw_bookmark_button(view._content_rect)
      assert draw_ring.call_args.args[-1] == HUD_COLORS.BORDER_TRANSLUCENT

  def test_bookmark_button_shifts_left_of_personality_badge(self):
    view, bookmark_cb, click_cb = self._make_view_with_bookmark()
    hud_mock = MagicMock(personality_rect=rl.Rectangle(1750.0, 97.0, 320.0, 160.0))
    view._hud_renderer = hud_mock
    personality_rect = hud_mock.personality_rect

    btn_rect = view._get_bookmark_button_rect(view._content_rect)
    assert btn_rect.x + btn_rect.width == personality_rect.x - HUD_UI_CONFIG.readiness_badge_gap
    assert btn_rect.x >= view._content_rect.x

    # Tapping personality badge falls through to HudRenderer.handle_personality_tap without triggering bookmark or sidebar
    hud_mock.handle_personality_tap.return_value = True
    fake_ui_state = SimpleNamespace(started=True, sm=_make_sm())
    with (
      patch.object(standard_arv, "ui_state", fake_ui_state),
      patch.object(standard_arv, "get_alert", return_value=None),
    ):
      view._handle_mouse_press(MousePos(personality_rect.x + 50.0, personality_rect.y + 50.0))
      bookmark_cb.assert_not_called()
      click_cb.assert_not_called()
      hud_mock.handle_personality_tap.assert_called_once()


class TestMiciBookmarkEdgeCue(unittest.TestCase):
  def test_edge_cue_visibility_and_suppression(self):
    fake_tex = SimpleNamespace(width=180, height=180)
    with patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.gui_app.texture", return_value=fake_tex):
      icon = BookmarkIcon(lambda: None)
    icon.set_rect(rl.Rectangle(0, 0, 536, 240))
    icon._offset_filter.x = -50.0

    with (
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.ui_state", SimpleNamespace(started=True)),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.rl.draw_rectangle_rounded") as draw_rounded,
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.rl.draw_texture_ex") as draw_tex,
    ):
      # Started & unblocked -> renders right-edge pull indicator
      icon.set_show_edge_cue(True)
      icon._render(icon.rect)
      draw_rounded.assert_called_once()
      draw_tex.assert_not_called()

      # Hidden when navigation or critical alert covers the right edge
      draw_rounded.reset_mock()
      icon.set_show_edge_cue(False)
      icon._render(icon.rect)
      draw_rounded.assert_not_called()

      # Hidden once user starts dragging the bookmark icon onscreen
      icon.set_show_edge_cue(True)
      icon._offset_filter.x = 40.0
      icon._render(icon.rect)
      draw_rounded.assert_not_called()
      assert draw_tex.call_count == 2

    # Offroad -> edge cue not rendered
    icon._offset_filter.x = -50.0
    with (
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.ui_state", SimpleNamespace(started=False)),
      patch("openpilot.selfdrive.ui.mici.onroad.augmented_road_view.rl.draw_rectangle_rounded") as draw_rounded,
    ):
      icon._render(icon.rect)
      draw_rounded.assert_not_called()
