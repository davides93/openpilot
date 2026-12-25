import math
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.version import terms_version
from openpilot.selfdrive.ui.layouts.onboarding import OnboardingState, OnboardingWindow as TiciOnboardingWindow, TERMS_URL, TermsPage as TiciTermsPage
from openpilot.selfdrive.ui.layouts.training_guide import (
  BACK_RECT,
  LEAD_RECT,
  PATH_RECT,
  SET_RECT,
  STEP_RECTS,
  PhotoStep,
  TapArea,
  TrainingGuide as TiciTrainingGuide,
)
from openpilot.selfdrive.ui.mici.layouts.onboarding import (
  DMGazeStatus,
  OnboardingWindow as MiciOnboardingWindow,
  TrainingGuide as MiciTrainingGuide,
  TrainingGuideBookmark,
  TrainingGuideDMTutorial,
  _draw_step_progress,
)
from openpilot.system.ui.lib.application import MousePos, TextAlignmentVertical


class TestTiciTrainingGuide(unittest.TestCase):
  def test_step_rects_preserved(self):
    self.assertEqual(len(STEP_RECTS), 19)
    self.assertEqual((LEAD_RECT.x, LEAD_RECT.y, LEAD_RECT.width, LEAD_RECT.height), (1643, 441, 217, 223))
    self.assertEqual((SET_RECT.x, SET_RECT.y, SET_RECT.width, SET_RECT.height), (1786, 591, 267, 236))

  def test_tap_area_renders_highlight_and_pulses(self):
    tap = TapArea(lambda: None)
    with patch("openpilot.selfdrive.ui.layouts.training_guide.rl.get_time", return_value=1.0), \
         patch("openpilot.selfdrive.ui.layouts.training_guide.rl.draw_rectangle_rounded") as draw_fill, \
         patch("openpilot.selfdrive.ui.layouts.training_guide.rl.draw_rectangle_rounded_lines_ex") as draw_lines:
      self.assertEqual(tap.hint_pulse_strength, 0.0)
      tap._render(LEAD_RECT)
      draw_fill.assert_called_once()
      draw_lines.assert_called_once()
      base_thick = draw_lines.call_args.args[3]

      tap.trigger_hint_pulse(duration=0.5)
      self.assertAlmostEqual(tap.hint_pulse_strength, 1.0)
      draw_lines.reset_mock()
      tap._render(LEAD_RECT)
      boosted_thick = draw_lines.call_args.args[3]
      self.assertGreater(boosted_thick, base_thick)

    with patch("openpilot.selfdrive.ui.layouts.training_guide.rl.get_time", return_value=2.0):
      self.assertEqual(tap.hint_pulse_strength, 0.0)

  def test_photo_step_missed_tap_triggers_pulse_and_ignores_target_or_back(self):
    loader = MagicMock()
    step = PhotoStep("lead", "Title", ("Body",), "Tap the lead car indicator", "lead",
                     (rl.BLACK, rl.WHITE), loader, LEAD_RECT, lambda: None)
    step.set_rect(rl.Rectangle(0, 0, 2160, 1080))
    assert step._tap_area is not None
    step._tap_area.set_rect(LEAD_RECT)

    with patch("openpilot.selfdrive.ui.layouts.training_guide.rl.get_time", return_value=10.0):
      # Tap inside target does not trigger missed-tap pulse
      step._handle_mouse_press(MousePos(LEAD_RECT.x + 10, LEAD_RECT.y + 10))
      self.assertEqual(step._tap_area.hint_pulse_strength, 0.0)

      # Tap inside Back button does not trigger missed-tap pulse
      step._handle_mouse_press(MousePos(BACK_RECT.x + 10, BACK_RECT.y + 10))
      self.assertEqual(step._tap_area.hint_pulse_strength, 0.0)

      # Tap outside both triggers missed-tap pulse
      step._handle_mouse_press(MousePos(500, 500))
      self.assertGreater(step._tap_area.hint_pulse_strength, 0.9)

      # show_event resets pulse
      step.show_event()
      self.assertEqual(step._tap_area.hint_pulse_strength, 0.0)

  def test_lead_step_uses_shared_bottom_prompt(self):
    with patch("openpilot.selfdrive.ui.layouts.training_guide.TextureLoader.queue"), \
         patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=MagicMock()):
      guide = TiciTrainingGuide()

    lead_step = guide._steps[4]
    self.assertIsInstance(lead_step, PhotoStep)
    assert isinstance(lead_step, PhotoStep)
    self.assertEqual(lead_step._prompt, "Tap the lead car indicator")
    body_text = " ".join(str(part) for para in lead_step._body for part in (para if isinstance(para, tuple) else (para,)))
    self.assertNotIn("Tap the lead car indicator", body_text)

    # All 8 interactive PhotoSteps have a TapArea and a prompt
    interactive_photo_steps = [s for s in guide._steps if isinstance(s, PhotoStep) and s._tap_area is not None]
    self.assertEqual(len(interactive_photo_steps), 8)
    for step in interactive_photo_steps:
      self.assertIsNotNone(step._prompt)
    self.assertEqual(PATH_RECT.width, 427)


class TestTiciOnboarding(unittest.TestCase):
  def test_terms_page_top_aligned_qr_and_cleanup(self):
    fake_tex = SimpleNamespace(id=42, width=330, height=330)
    with patch("openpilot.selfdrive.ui.layouts.onboarding.make_texture", return_value=fake_tex) as mock_make, \
         patch("openpilot.selfdrive.ui.layouts.onboarding.rl.draw_texture_pro") as mock_draw_tex, \
         patch("openpilot.selfdrive.ui.layouts.onboarding.rl.unload_texture") as mock_unload, \
         patch("openpilot.selfdrive.ui.layouts.onboarding.gui_label"), \
         patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=MagicMock()):
      page = TiciTermsPage()
      self.assertEqual(page._desc._text_alignment_vertical, TextAlignmentVertical.TOP)

      page._title = MagicMock()
      page._desc = MagicMock()
      page._decline_btn = MagicMock()
      page._accept_btn = MagicMock()
      page.set_rect(rl.Rectangle(0, 0, 2160, 1080))
      page._render(page.rect)

      mock_make.assert_called_once_with(TERMS_URL)
      mock_draw_tex.assert_called_once()

      # Title and desc have symmetric 165px margins and desc starts below title
      title_rect = page._title.render.call_args.args[0]
      desc_rect = page._desc.render.call_args.args[0]
      qr_rect = mock_draw_tex.call_args.args[2]
      self.assertEqual(title_rect.x, 165)
      self.assertEqual(title_rect.x + title_rect.width, 2160 - 165)
      self.assertEqual(qr_rect.x + qr_rect.width, 2160 - 165)
      self.assertGreater(desc_rect.y, title_rect.y + title_rect.height)
      self.assertLess(desc_rect.x + desc_rect.width, qr_rect.x)

      # Unloads cleanly on hide_event and does not double-unload on __del__
      page.hide_event()
      mock_unload.assert_called_once_with(fake_tex)
      page.__del__()
      mock_unload.assert_called_once()

  def test_onboarding_window_renders_single_page_on_terms_accept(self):
    win = TiciOnboardingWindow.__new__(TiciOnboardingWindow)
    win._rect = rl.Rectangle(0, 0, 2160, 1080)
    win._state = OnboardingState.TERMS
    win._terms = MagicMock()
    win._training_guide = MagicMock()
    win._decline_page = MagicMock()

    def accept_during_render(_rect):
      win._state = OnboardingState.ONBOARDING

    win._terms.render.side_effect = accept_during_render
    win._render(win._rect)

    win._terms.render.assert_called_once()
    win._training_guide.render.assert_not_called()

    # Next frame renders TrainingGuide only
    win._render(win._rect)
    win._training_guide.render.assert_called_once()


class TestMiciOnboarding(unittest.TestCase):
  def _make_dm_tutorial(self):
    dm = TrainingGuideDMTutorial.__new__(TrainingGuideDMTutorial)
    dm._enabled = True
    dm._is_visible = True
    dm._drag_start_pos = None
    dm._dragging_down = False
    dm._playing_dismiss_animation = False
    dm._back_button = MagicMock()
    dm._back_button.rect = rl.Rectangle(0, 0, 100, 100)
    dm._good_button = MagicMock()
    dm._good_button.rect = rl.Rectangle(0, 0, 100, 100)
    dm._progress = FirstOrderFilter(0.0, 0.5, 1 / 60.0)
    dm._dialog = MagicMock()
    dm._dialog._camera_view.frame = object()
    dm._dialog.driver_state_renderer._is_rhd = False
    dm._bad_face_page = MagicMock()
    dm._gaze_status = DMGazeStatus.CAMERA_STARTING
    dm._step_progress = (5, 7)
    dm._rect = rl.Rectangle(0, 0, 536, 240)
    return dm

  def test_dm_tutorial_status_prompts_for_all_states(self):
    dm = self._make_dm_tutorial()
    fake_ui_state = MagicMock()
    fake_device = SimpleNamespace(awake=True)

    with patch("openpilot.selfdrive.ui.mici.layouts.onboarding.NavWidget._update_state"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.ui_state", fake_ui_state), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.device", fake_device), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.gui_app") as mock_gui:
      mock_gui.target_fps = 60
      mock_gui.get_active_widget.return_value = dm

      # 1. Camera startup (no driverMonitoringState yet)
      fake_ui_state.received_since_started.return_value = False
      dm._update_state()
      self.assertEqual(dm._gaze_status, DMGazeStatus.CAMERA_STARTING)
      self.assertEqual(dm._get_status_prompt()[0], "Camera starting...")

      # 2. Missing face
      fake_ui_state.received_since_started.return_value = True
      fake_ui_state.sm = {"driverMonitoringState": SimpleNamespace(visionPolicyState=SimpleNamespace(faceDetected=False))}
      dm._dialog.driver_state_renderer.get_driver_data.return_value = SimpleNamespace(faceOrientation=[0.0, 0.0, 0.0])
      dm._update_state()
      self.assertEqual(dm._gaze_status, DMGazeStatus.NO_FACE)
      self.assertEqual(dm._get_status_prompt()[0], "Face not detected")

      # 3. Off-center gaze (> 30 deg)
      fake_ui_state.sm = {"driverMonitoringState": SimpleNamespace(visionPolicyState=SimpleNamespace(faceDetected=True))}
      dm._dialog.driver_state_renderer.get_driver_data.return_value = SimpleNamespace(faceOrientation=[0.0, math.radians(35.0), 0.0])
      dm._update_state()
      self.assertEqual(dm._gaze_status, DMGazeStatus.LOOK_AHEAD)
      self.assertEqual(dm._get_status_prompt()[0], "Look straight ahead")

      # 4. Active gaze hold (< 30 deg)
      dm._dialog.driver_state_renderer.get_driver_data.return_value = SimpleNamespace(faceOrientation=[0.0, math.radians(5.0), 0.0])
      dm._update_state()
      self.assertEqual(dm._gaze_status, DMGazeStatus.HOLD_STEADY)
      self.assertEqual(dm._get_status_prompt()[0], "Hold steady...")
      self.assertGreater(dm._progress.x, 0.0)

      # 5. Completion
      dm._progress.x = 1.0
      dm._update_state()
      self.assertEqual(dm._gaze_status, DMGazeStatus.COMPLETE)
      self.assertEqual(dm._get_status_prompt()[0], "Done! Tap check")
      dm._good_button.set_enabled.assert_called_with(True)

  def test_dm_tutorial_renders_help_label_and_status(self):
    dm = self._make_dm_tutorial()
    dm._gaze_status = DMGazeStatus.HOLD_STEADY
    labels = []
    with patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.draw_rectangle_gradient_v"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.draw_ring"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.draw_rectangle_rounded"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.draw_rectangle_rounded_lines_ex"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.begin_scissor_mode"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.end_scissor_mode"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.gui_label", side_effect=lambda _r, txt, **_kw: labels.append(txt)):
      dm._render(dm._rect)
    assert "Help" in labels
    assert "Hold steady..." in labels

  def test_step_progress_counts_for_skip_dm_modes(self):
    with patch("openpilot.selfdrive.ui.mici.layouts.onboarding.TrainingGuideAttentionNotice") as s0, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.TrainingGuideEngage") as s1, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.TrainingGuideMaxSpeed") as s2, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.TrainingGuideLaneChange") as s3, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.TrainingGuideBookmark") as s4, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.TrainingGuidePreDMTutorial") as s5, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.TrainingGuideDMTutorial") as s6, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.TrainingGuideRecordFront") as s7, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.NavWidget.__init__", return_value=None):
      from openpilot.selfdrive.ui.mici.layouts.onboarding import _StepProgressMixin

      class DummyStep(_StepProgressMixin):
        def __init__(self, continue_callback):
          self.continue_callback = continue_callback
          self.enabled_cb = None

        def set_enabled(self, cb):
          self.enabled_cb = cb

      for mock_cls in (s0, s1, s2, s3, s4, s5, s6, s7):
        mock_cls.side_effect = DummyStep

      with patch.object(MiciTrainingGuide, "_child", side_effect=lambda w: w):
        guide_full = MiciTrainingGuide(lambda: None, skip_dm=False)
        self.assertEqual(len(guide_full._steps), 8)
        self.assertEqual([getattr(w, "_step_progress", None) for w in guide_full._steps], [(i, 8) for i in range(8)])
        s4.assert_called()

        guide_short = MiciTrainingGuide(lambda: None, skip_dm=True)
        self.assertEqual(len(guide_short._steps), 5)
        self.assertEqual([getattr(w, "_step_progress", None) for w in guide_short._steps], [(i, 5) for i in range(5)])

    with patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.draw_rectangle_rounded") as draw_rounded:
      _draw_step_progress(rl.Rectangle(0, 0, 536, 240), 2, 8)
      # 1 background pill + 8 step dots
      self.assertEqual(draw_rounded.call_count, 9)

  def test_training_guide_bookmark_step_uses_bookmark_icon(self):
    fake_tex = MagicMock()
    continue_cb = MagicMock()
    with patch("openpilot.selfdrive.ui.mici.layouts.onboarding.gui_app.texture", return_value=fake_tex) as mock_tex, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.GreyBigButton", side_effect=lambda *a, **kw: MagicMock()) as mock_btn, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.BigPillButton", return_value=MagicMock()) as mock_pill, \
         patch("openpilot.system.ui.widgets.scroller.NavScroller.__init__", return_value=None):
      step = TrainingGuideBookmark.__new__(TrainingGuideBookmark)
      step._scroller = MagicMock()
      with patch("openpilot.selfdrive.ui.mici.layouts.onboarding.NavScroller.__init__", return_value=None):
        step.__init__(continue_cb)

      mock_tex.assert_called_once_with("icons_mici/onroad/bookmark.png", 64, 64)
      mock_pill.return_value.set_click_callback.assert_called_once_with(continue_cb)
      self.assertEqual(mock_btn.call_count, 3)
      step._scroller.add_widgets.assert_called_once()

  def test_mici_on_uninstall_shows_feedback_and_requests_close(self):
    win = MiciOnboardingWindow.__new__(MiciOnboardingWindow)
    win._rect = rl.Rectangle(0, 0, 536, 240)
    win._first_page = MagicMock()
    win._uninstalling = False

    with patch("openpilot.selfdrive.ui.mici.layouts.onboarding.BigDialog") as mock_dialog, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.ui_state") as mock_ui_state, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.gui_app") as mock_gui_app, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.draw_rectangle_rec"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.gui_label") as mock_label:
      win._on_uninstall()
      self.assertTrue(win._uninstalling)
      mock_dialog.assert_called_once()
      mock_gui_app.push_widget.assert_called_once_with(mock_dialog.return_value)
      mock_ui_state.params.put_bool.assert_called_once_with("DoUninstall", True, block=True)
      mock_gui_app.request_close.assert_called_once()

      win._render(win._rect)
      mock_label.assert_called_once()
      win._first_page.render.assert_not_called()

  def test_mici_on_terms_accepted_skips_training_when_done(self):
    win = MiciOnboardingWindow.__new__(MiciOnboardingWindow)
    win._accepted_terms = False
    win._training_done = True
    win._completed_callback = MagicMock()
    win._training_guide = MagicMock()

    with patch("openpilot.selfdrive.ui.mici.layouts.onboarding.ui_state") as mock_ui_state, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.gui_app") as mock_gui_app:
      win._on_terms_accepted()
      mock_ui_state.params.put.assert_called_once_with("HasAcceptedTerms", terms_version, block=True)
      self.assertTrue(win._accepted_terms)
      self.assertTrue(win.completed)
      mock_ui_state.params.put_bool.assert_called_once_with("IsDriverViewEnabled", False)
      win._completed_callback.assert_called_once()
      mock_gui_app.push_widget.assert_not_called()

  def test_mici_on_terms_accepted_pushes_training_when_not_done(self):
    win = MiciOnboardingWindow.__new__(MiciOnboardingWindow)
    win._accepted_terms = False
    win._training_done = False
    win._completed_callback = MagicMock()
    win._training_guide = MagicMock()

    with patch("openpilot.selfdrive.ui.mici.layouts.onboarding.ui_state") as mock_ui_state, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.gui_app") as mock_gui_app:
      win._on_terms_accepted()
      mock_ui_state.params.put.assert_called_once_with("HasAcceptedTerms", terms_version, block=True)
      self.assertTrue(win._accepted_terms)
      self.assertFalse(win.completed)
      mock_gui_app.push_widget.assert_called_once_with(win._training_guide)
      win._completed_callback.assert_not_called()

  def test_dm_tutorial_hides_status_pill_while_camera_frame_is_none(self):
    dm = self._make_dm_tutorial()
    dm._dialog._camera_view.frame = None
    dm._gaze_status = DMGazeStatus.CAMERA_STARTING
    labels = []
    with patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.draw_rectangle_gradient_v"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.draw_ring"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.draw_rectangle_rounded"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.draw_rectangle_rounded_lines_ex") as mock_border, \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.begin_scissor_mode"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.end_scissor_mode"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.gui_label", side_effect=lambda _r, txt, **_kw: labels.append(txt)), \
         patch.object(dm, "_render_step_progress") as mock_step_progress:
      dm._render(dm._rect)
    self.assertEqual(labels, [])
    dm._back_button.render.assert_not_called()
    dm._good_button.render.assert_not_called()
    mock_step_progress.assert_called_once_with(dm._rect)
    mock_border.assert_called_once()

    # Once a camera frame is available, status prompt renders even while waiting for DM state
    dm._dialog._camera_view.frame = object()
    with patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.draw_rectangle_gradient_v"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.draw_ring"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.draw_rectangle_rounded"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.draw_rectangle_rounded_lines_ex"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.begin_scissor_mode"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.rl.end_scissor_mode"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.gui_label", side_effect=lambda _r, txt, **_kw: labels.append(txt)):
      dm._render(dm._rect)
    assert "Help" in labels
    assert "Camera starting..." in labels

  def test_dm_tutorial_forwards_hide_event_and_tears_down_on_transitions(self):
    dm = self._make_dm_tutorial()
    continued = []
    dm._continue_callback = lambda: continued.append(True)

    with patch("openpilot.selfdrive.ui.mici.layouts.onboarding.NavWidget.hide_event") as mock_super_hide:
      dm.hide_event()
      mock_super_hide.assert_called_once()
      dm._dialog.hide_event.assert_called_once()

    # Opening DMBadFaceDetected hides dialog before pushing bad face page
    dm._dialog.hide_event.reset_mock()
    with patch("openpilot.selfdrive.ui.mici.layouts.onboarding.gui_app") as mock_gui:
      dm._on_bad_face()
      dm._dialog.hide_event.assert_called_once()
      mock_gui.push_widget.assert_called_once_with(dm._bad_face_page)

    # Advancing onboarding hides dialog before continuing
    dm._dialog.hide_event.reset_mock()
    dm._on_continue()
    dm._dialog.hide_event.assert_called_once()
    self.assertEqual(continued, [True])

    # When not active widget, _update_state does not re-enable IsDriverViewEnabled
    fake_ui_state = MagicMock()
    fake_device = SimpleNamespace(awake=True)
    with patch("openpilot.selfdrive.ui.mici.layouts.onboarding.NavWidget._update_state"), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.ui_state", fake_ui_state), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.device", fake_device), \
         patch("openpilot.selfdrive.ui.mici.layouts.onboarding.gui_app") as mock_gui:
      mock_gui.get_active_widget.return_value = dm._bad_face_page
      dm._update_state()
      fake_ui_state.params.put_bool.assert_not_called()


if __name__ == "__main__":
  unittest.main()
