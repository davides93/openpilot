import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.selfdrive.ui import ui_state as ui_state_module
from openpilot.selfdrive.ui.layouts.home import HomeLayout
from openpilot.selfdrive.ui.lib.trip_stats import (
  CHECKPOINT_INTERVAL_S,
  MIN_TRIP_DISTANCE_M,
  MIN_TRIP_DURATION_S,
  TRIP_STATS_PARAM,
  LifetimeStats,
  TripRecord,
  TripStatsSnapshot,
  TripStatsTracker,
  format_disengagements,
  format_distance,
  format_drives,
  format_duration,
  format_mici_home_summary,
)
from openpilot.selfdrive.ui.mici.layouts.home import MiciHomeLayout
from openpilot.selfdrive.ui.mici.widgets.trip_summary import TripSummaryCardMici
from openpilot.selfdrive.ui.ui_state import UIState
from openpilot.selfdrive.ui.widgets.trip_summary import TripSummaryWidget
from openpilot.system.ui.lib.application import MousePos


class TestTripStatsTracker(unittest.TestCase):
  def setUp(self) -> None:
    self.tmpdir = tempfile.TemporaryDirectory()
    self.params = Params(self.tmpdir.name)

  def tearDown(self) -> None:
    self.tmpdir.cleanup()

  def test_distance_integration_engagement_and_disengagements(self) -> None:
    wall_ts = 1760000000.0
    tracker = TripStatsTracker(self.params, wall_clock=lambda: wall_ts)

    t = 100.0
    tracker.on_drive_start(t)

    # 10s at 20 m/s engaged -> 200 m, 10s engaged
    for _ in range(10):
      t += 1.0
      tracker.update(t, 20.0, True)

    # Disengage (count = 1), 5s at 10 m/s -> 50 m
    for _ in range(5):
      t += 1.0
      tracker.update(t, 10.0, False)

    # Negative and NaN speeds should be clamped to 0.0
    t += 1.0
    tracker.update(t, -5.0, False)
    t += 1.0
    tracker.update(t, math.nan, False)

    # Re-engage for 3s at 10 m/s -> 30 m, then disengage again (count = 2)
    for _ in range(3):
      t += 1.0
      tracker.update(t, 10.0, True)
    t += 1.0
    tracker.update(t, 10.0, False)

    tracker.on_drive_end(t)

    snap = tracker.snapshot()
    assert snap.last_trip is not None
    self.assertAlmostEqual(snap.last_trip.distance_m, 290.0, places=3)
    self.assertAlmostEqual(snap.last_trip.duration_s, 21.0, places=3)
    self.assertAlmostEqual(snap.last_trip.engaged_s, 13.0, places=3)
    self.assertEqual(snap.last_trip.disengagements, 2)
    self.assertEqual(snap.last_trip.engagement_pct, round(100.0 * 13.0 / 21.0))

    self.assertEqual(snap.lifetime.drives, 1)
    self.assertAlmostEqual(snap.lifetime.distance_m, 290.0, places=3)
    self.assertAlmostEqual(snap.lifetime.duration_s, 21.0, places=3)
    self.assertAlmostEqual(snap.lifetime.engaged_s, 13.0, places=3)
    self.assertEqual(snap.lifetime.disengagements, 2)

    # Persisted payload stays compact (<512 bytes) and survives reboot
    raw_bytes = Path(self.params.get_param_path(TRIP_STATS_PARAM)).read_bytes()
    self.assertLess(len(raw_bytes), 512)

    reloaded = TripStatsTracker(self.params)
    reloaded_snap = reloaded.snapshot()
    assert reloaded_snap.last_trip is not None
    self.assertAlmostEqual(reloaded_snap.last_trip.distance_m, 290.0, places=1)
    self.assertEqual(reloaded_snap.last_trip.disengagements, 2)
    self.assertEqual(reloaded_snap.lifetime.drives, 1)

  def test_micro_trip_filtering_preserves_previous_trip(self) -> None:
    tracker = TripStatsTracker(self.params, wall_clock=lambda: 1760000000.0)

    # First, record a valid trip
    t = 0.0
    tracker.on_drive_start(t)
    for _ in range(20):
      t += 1.0
      tracker.update(t, 15.0, True)
    tracker.on_drive_end(t)

    initial_snap = tracker.snapshot()
    assert initial_snap.last_trip is not None
    self.assertAlmostEqual(initial_snap.last_trip.distance_m, 300.0, places=1)
    self.assertEqual(initial_snap.lifetime.drives, 1)

    # Micro-trip 1: too short in duration (<10s) even with high speed (>50m)
    t += 10.0
    tracker.on_drive_start(t)
    for _ in range(int(MIN_TRIP_DURATION_S) - 2):
      t += 1.0
      tracker.update(t, 20.0, True)
    tracker.on_drive_end(t)

    # Micro-trip 2: too short in distance (<50m) even with long duration (>60s)
    t += 10.0
    tracker.on_drive_start(t)
    for _ in range(int(CHECKPOINT_INTERVAL_S) + 5):
      t += 1.0
      tracker.update(t, 0.2, False)  # ~13 m total < 50 m
    tracker.on_drive_end(t)

    after_snap = tracker.snapshot()
    assert after_snap.last_trip is not None
    self.assertAlmostEqual(after_snap.last_trip.distance_m, 300.0, places=1)
    self.assertEqual(after_snap.lifetime.drives, 1)
    self.assertAlmostEqual(after_snap.lifetime.distance_m, 300.0, places=1)

  def test_checkpoint_persists_without_double_counting(self) -> None:
    tracker = TripStatsTracker(self.params, wall_clock=lambda: 1760000000.0)

    t = 0.0
    tracker.on_drive_start(t)
    # Drive 60 seconds at 10 m/s -> triggers first checkpoint (600 m, 60 s)
    for _ in range(60):
      t += 1.0
      tracker.update(t, 10.0, True)

    # Simulate power loss right after checkpoint: reload from Params
    recovered = TripStatsTracker(self.params)
    rec_snap = recovered.snapshot()
    assert rec_snap.last_trip is not None
    self.assertAlmostEqual(rec_snap.last_trip.distance_m, 600.0, places=1)
    self.assertAlmostEqual(rec_snap.last_trip.duration_s, 60.0, places=1)
    self.assertEqual(rec_snap.lifetime.drives, 1)

    # Continue original drive for 30 more seconds at 10 m/s (300 m) and end normally
    for _ in range(30):
      t += 1.0
      tracker.update(t, 10.0, False)
    tracker.on_drive_end(t)

    final_snap = tracker.snapshot()
    assert final_snap.last_trip is not None
    self.assertAlmostEqual(final_snap.last_trip.distance_m, 900.0, places=1)
    self.assertAlmostEqual(final_snap.last_trip.duration_s, 90.0, places=1)
    self.assertAlmostEqual(final_snap.last_trip.engaged_s, 60.0, places=1)
    self.assertEqual(final_snap.last_trip.disengagements, 1)

    # Lifetime must NOT double-count the 600 m / 60 s or increment drives twice
    self.assertEqual(final_snap.lifetime.drives, 1)
    self.assertAlmostEqual(final_snap.lifetime.distance_m, 900.0, places=1)
    self.assertAlmostEqual(final_snap.lifetime.duration_s, 90.0, places=1)
    self.assertAlmostEqual(final_snap.lifetime.engaged_s, 60.0, places=1)
    self.assertEqual(final_snap.lifetime.disengagements, 1)

  def test_corrupt_empty_and_malformed_json_recovery(self) -> None:
    # 1. Missing param
    tracker = TripStatsTracker(self.params)
    assert tracker.snapshot().last_trip is None
    assert tracker.snapshot().lifetime.drives == 0

    # 2. Corrupt raw JSON bytes on disk
    param_path = Path(self.params.get_param_path(TRIP_STATS_PARAM))
    param_path.parent.mkdir(parents=True, exist_ok=True)
    param_path.write_bytes(b"{not-valid-json")
    tracker.reload()
    assert tracker.snapshot().last_trip is None
    assert tracker.snapshot().lifetime.drives == 0

    # 3. Empty file
    param_path.write_bytes(b"")
    tracker.reload()
    assert tracker.snapshot().last_trip is None

    # 4. Wrong top-level JSON type
    param_path.write_text(json.dumps(["unexpected", "list"]))
    tracker.reload()
    assert tracker.snapshot().last_trip is None

    # 5. Malformed nested fields (negative, bool, string)
    self.params.put(TRIP_STATS_PARAM, {
      "last_trip": {"distance_m": -100, "duration_s": "bad", "engaged_s": True, "disengagements": -2},
      "lifetime": {"distance_m": "oops", "duration_s": -5, "engaged_s": None, "drives": True},
    }, block=True)
    tracker.reload()
    assert tracker.snapshot().last_trip is None
    assert tracker.snapshot().lifetime == LifetimeStats()

  def test_formatting_and_metric_conversion(self) -> None:
    dist_m = 16093.44  # exactly 10.0 mi / 16.1 km
    self.assertEqual(format_distance(dist_m, is_metric=False), f"{dist_m * CV.METER_TO_MILE:.1f} mi")
    self.assertEqual(format_distance(dist_m, is_metric=True), "16.1 km")
    self.assertEqual(format_distance(22_981_432.0, is_metric=False), "14,280 mi")

    self.assertEqual(format_duration(45.0), "45 sec")
    self.assertEqual(format_duration(1560.0), "26 min")
    self.assertEqual(format_duration(5400.0), "1 hr 30 min")
    self.assertEqual(format_duration(312 * 3600.0), "312 hr")

    self.assertEqual(format_disengagements(1), "1 disengagement")
    self.assertEqual(format_disengagements(2), "2 disengagements")
    self.assertEqual(format_drives(1), "1 drive")
    self.assertEqual(format_drives(184), "184 drives")

    trip = TripRecord(distance_m=dist_m, duration_s=1560.0, engaged_s=1310.4, disengagements=2)
    self.assertEqual(format_mici_home_summary(trip, is_metric=False), "Last: 10.0 mi · 26 min · 84%")
    self.assertEqual(format_mici_home_summary(trip, is_metric=True), "Last: 16.1 km · 26 min · 84%")
    self.assertEqual(format_mici_home_summary(None, is_metric=False), "")


class TestUIStateTripIntegration(unittest.TestCase):
  def setUp(self) -> None:
    self.tmpdir = tempfile.TemporaryDirectory()
    self.params = Params(self.tmpdir.name)
    with patch.object(ui_state_module, "Params", return_value=self.params):
      self.ui = object.__new__(UIState)
      self.ui._initialize()

  def tearDown(self) -> None:
    self.tmpdir.cleanup()

  def test_ui_state_tracks_and_flushes_drive_on_offroad_transition(self) -> None:
    now = [500.0]
    self.ui.sm = MagicMock()
    self.ui.sm.frame = 2
    self.ui.sm.updated = {"selfdriveState": False}
    self.ui.sm.recv_frame = {"carState": 3, "selfdriveState": 3}

    car_state = MagicMock(vEgo=20.0, brakePressed=False)
    selfdrive_state = MagicMock(enabled=True, active=True, engageable=True)
    device_state = MagicMock(chestnutPresent=False)
    self.ui.sm.__getitem__.side_effect = lambda key: {
      "carState": car_state,
      "selfdriveState": selfdrive_state,
      "deviceState": device_state,
    }[key]

    with patch.object(ui_state_module.time, "monotonic", side_effect=lambda: now[0]):
      # Go onroad
      self.ui.started = True
      self.ui._update_status()

      # Drive 15 seconds at 20 m/s engaged (300 m)
      for _ in range(15):
        now[0] += 1.0
        self.ui._update_status()

      # Disengage for 5 seconds at 10 m/s (50 m)
      selfdrive_state.enabled = False
      selfdrive_state.active = False
      car_state.vEgo = 10.0
      for _ in range(5):
        now[0] += 1.0
        self.ui._update_status()

      # Transition offroad -> flushes to TripStats
      self.ui.started = False
      now[0] += 1.0
      self.ui._update_status()

    snap = self.ui.trip_stats.snapshot()
    assert snap.last_trip is not None
    self.assertGreaterEqual(snap.last_trip.distance_m, MIN_TRIP_DISTANCE_M)
    self.assertAlmostEqual(snap.last_trip.distance_m, 350.0, places=1)
    self.assertAlmostEqual(snap.last_trip.duration_s, 20.0, places=1)
    self.assertAlmostEqual(snap.last_trip.engaged_s, 15.0, places=1)
    self.assertEqual(snap.last_trip.disengagements, 1)
    self.assertEqual(snap.lifetime.drives, 1)


class TestTripSummaryWidgets(unittest.TestCase):
  def _sample_snapshot(self) -> TripStatsSnapshot:
    return TripStatsSnapshot(
      last_trip=TripRecord(distance_m=16093.44, duration_s=1560.0, engaged_s=1310.4, disengagements=2, ended_at=1760000000),
      lifetime=LifetimeStats(distance_m=1609344.0, duration_s=360000.0, engaged_s=288000.0, disengagements=42, drives=120, since=1730000000),
    )

  def test_comma3x_widget_toggle_and_units(self) -> None:
    widget = TripSummaryWidget()
    snap = self._sample_snapshot()
    mock_ui_state = MagicMock()
    mock_ui_state.trip_stats.snapshot.return_value = snap
    mock_ui_state.is_metric = False

    title, dist, duration, eng, footer = widget._get_display_content(snap, is_metric=False)
    self.assertEqual(title, "Last Drive")
    self.assertEqual(dist, "10.0 mi")
    self.assertEqual(duration, "26 min")
    self.assertEqual(eng, "84%")
    assert "2 disengagements" in footer

    # Switch to metric immediately
    _, dist_km, _, _, _ = widget._get_display_content(snap, is_metric=True)
    self.assertEqual(dist_km, "16.1 km")

    # Tapping card toggles to Lifetime and back
    widget._last_drive_tab_rect = rl.Rectangle(400, 30, 120, 42)
    widget._lifetime_tab_rect = rl.Rectangle(520, 30, 120, 42)
    with patch("openpilot.selfdrive.ui.widgets.trip_summary.ui_state", mock_ui_state):
      widget._handle_mouse_release(MousePos(100, 200))
      self.assertTrue(widget.show_lifetime)
      title_life, dist_life, dur_life, eng_life, footer_life = widget._get_display_content(snap, is_metric=False)
      self.assertEqual(title_life, "Lifetime")
      self.assertEqual(dist_life, "1,000 mi")
      self.assertEqual(dur_life, "100 hr")
      self.assertEqual(eng_life, "80%")
      assert "120 drives" in footer_life

      # Tap Last Drive pill explicitly
      widget._handle_mouse_release(MousePos(420, 45))
      self.assertFalse(widget.show_lifetime)

      # Tap Lifetime pill explicitly
      widget._handle_mouse_release(MousePos(540, 45))
      self.assertTrue(widget.show_lifetime)

  def test_comma3x_home_layout_no_overlap_when_unpaired(self) -> None:
    params = MagicMock()
    params.get.return_value = None
    mock_ui_state = MagicMock()
    mock_setup = MagicMock()
    mock_trip = MagicMock()

    with (
      patch("openpilot.selfdrive.ui.layouts.home.Params", return_value=params),
      patch("openpilot.selfdrive.ui.layouts.home.UpdateAlert", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.OffroadAlert", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.PrimeWidget", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.SetupWidget", return_value=mock_setup),
      patch("openpilot.selfdrive.ui.layouts.home.TripSummaryWidget", return_value=mock_trip),
    ):
      layout = HomeLayout()

    layout.right_column_rect = rl.Rectangle(1070, 145, 750, 895)

    # Unpaired -> only SetupWidget renders full height, TripSummaryWidget is skipped
    mock_ui_state.prime_state.is_paired.return_value = False
    with patch("openpilot.selfdrive.ui.layouts.home.ui_state", mock_ui_state):
      layout._render_right_column()
    mock_setup.render.assert_called_once_with(layout.right_column_rect)
    mock_trip.render.assert_not_called()

    # Paired -> SetupWidget gets top 500px, TripSummaryWidget gets remaining space below with no overlap
    mock_setup.reset_mock()
    mock_ui_state.prime_state.is_paired.return_value = True
    with patch("openpilot.selfdrive.ui.layouts.home.ui_state", mock_ui_state):
      layout._render_right_column()
    setup_rect = mock_setup.render.call_args.args[0]
    trip_rect = mock_trip.render.call_args.args[0]
    self.assertEqual(setup_rect.height, 500.0)
    self.assertGreater(trip_rect.y, setup_rect.y + setup_rect.height)
    self.assertAlmostEqual(trip_rect.y + trip_rect.height, layout.right_column_rect.y + layout.right_column_rect.height)

  def test_mici_trip_summary_card_and_home_summary(self) -> None:
    snap = self._sample_snapshot()
    mock_ui_state = MagicMock()
    mock_ui_state.trip_stats.snapshot.return_value = snap
    mock_ui_state.is_metric = False

    with (
      patch("openpilot.selfdrive.ui.mici.widgets.trip_summary.ui_state", mock_ui_state),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=MagicMock()),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(100, 28)),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, _chars: (text, {})),
    ):
      card = TripSummaryCardMici()
      assert "10.0 mi" in card._last_value.text
      assert "84%" in card._last_value.text
      assert "2 disengagements" in card._last_value.text
      assert "1,000 mi" in card._lifetime_value.text
      assert "120 drives" in card._lifetime_value.text

      # Switching IsMetric updates immediately
      mock_ui_state.is_metric = True
      card._update_state()
      assert "16.1 km" in card._last_value.text
      assert "1,609 km" in card._lifetime_value.text

      # Empty state renders cleanly
      mock_ui_state.trip_stats.snapshot.return_value = TripStatsSnapshot()
      card._update_state()
      self.assertEqual(card._last_value.text, "no drives yet")
      self.assertEqual(card._lifetime_value.text, "no drives yet")

  def test_mici_home_layout_hides_summary_when_empty(self) -> None:
    fake_texture = MagicMock(width=48, height=48)
    mock_ui_state = MagicMock()
    mock_ui_state.params.get.return_value = None
    mock_ui_state.trip_stats.snapshot.return_value = TripStatsSnapshot()
    mock_ui_state.is_metric = False
    mock_ui_state.usb_connected = False
    mock_ui_state.usb_unknown = False
    mock_ui_state.recording_audio = False
    mock_ui_state.is_body = False

    with (
      patch("openpilot.selfdrive.ui.mici.layouts.home.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.mici.layouts.home.gui_app.texture", return_value=fake_texture),
      patch("openpilot.system.ui.widgets.icon_widget.gui_app.texture", return_value=fake_texture),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=MagicMock()),
      patch("openpilot.system.ui.widgets.label.measure_text_cached", return_value=rl.Vector2(100, 36)),
      patch("openpilot.system.ui.widgets.label.replace_emoji", side_effect=lambda text, _chars: (text, {})),
    ):
      home = MiciHomeLayout()
      home.set_rect(rl.Rectangle(0, 0, 536, 240))
      self.assertEqual(home._trip_summary_label.text, "")


if __name__ == "__main__":
  unittest.main()
