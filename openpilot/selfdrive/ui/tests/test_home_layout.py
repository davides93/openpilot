import unittest
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.selfdrive.ui.layouts.home import (
  ALERT_PILL_MIN_WIDTH,
  PILL_GAP,
  PILL_HORIZONTAL_PADDING,
  SPACING,
  UPDATE_PILL_MIN_WIDTH,
  HomeLayout,
  HomeLayoutState,
)
from openpilot.system.ui.lib.application import MousePos
from openpilot.system.ui.lib.multilang import multilang, tr, trn


def _fake_measure_text(_font, text: str, _font_size: int, _spacing: float = 0) -> rl.Vector2:
  # Approximate Inter-Medium at 40px * 1.242 (~24px/char) so English fits min widths and longer locales expand.
  return rl.Vector2(float(len(text) * 24), 50.0)


class TestHomeLayoutHeader(unittest.TestCase):
  def setUp(self):
    self._orig_language = multilang.language
    self.addCleanup(multilang.change_language, self._orig_language)
    multilang.change_language("en")

  def _build_home_layout(self, width: float = 1860.0, height: float = 1080.0) -> tuple[HomeLayout, MagicMock, MagicMock]:
    params = MagicMock()
    params.get.return_value = "0.10.0-release"
    mock_update_alert = MagicMock()
    mock_update_alert.refresh.return_value = False
    mock_offroad_alert = MagicMock()
    mock_offroad_alert.refresh.return_value = 0

    with (
      patch("openpilot.selfdrive.ui.layouts.home.Params", return_value=params),
      patch("openpilot.selfdrive.ui.layouts.home.UpdateAlert", return_value=mock_update_alert),
      patch("openpilot.selfdrive.ui.layouts.home.OffroadAlert", return_value=mock_offroad_alert),
      patch("openpilot.selfdrive.ui.layouts.home.PrimeWidget", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.SetupWidget", return_value=MagicMock()),
    ):
      layout = HomeLayout()

    layout.set_rect(rl.Rectangle(0, 0, width, height))
    layout._version_text = "openpilot 0.10.0-release"
    return layout, mock_update_alert, mock_offroad_alert

  def test_english_pills_keep_minimum_widths_and_vertical_centering(self):
    layout, _, _ = self._build_home_layout()
    layout.update_available = True
    layout.alert_count = 1

    with (
      patch("openpilot.selfdrive.ui.layouts.home.gui_app.font", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.measure_text_cached", side_effect=_fake_measure_text),
    ):
      layout._update_state()

    assert layout.update_notif_rect.width == UPDATE_PILL_MIN_WIDTH
    assert layout.alert_notif_rect.width == ALERT_PILL_MIN_WIDTH
    assert layout.update_notif_rect.x == layout.header_rect.x
    assert layout.alert_notif_rect.x == layout.header_rect.x + UPDATE_PILL_MIN_WIDTH + PILL_GAP

    expected_y = layout.header_rect.y + (layout.header_rect.height - layout.update_notif_rect.height) // 2
    assert layout.update_notif_rect.y == expected_y
    assert layout.alert_notif_rect.y == expected_y

  def test_localized_pills_expand_and_version_rect_does_not_overlap(self):
    for lang in ("de", "fr", "uk", "th"):
      with self.subTest(lang=lang):
        multilang.change_language(lang)
        layout, _, _ = self._build_home_layout()
        layout.update_available = True
        layout.alert_count = 2

        with (
          patch("openpilot.selfdrive.ui.layouts.home.gui_app.font", return_value=MagicMock()),
          patch("openpilot.selfdrive.ui.layouts.home.measure_text_cached", side_effect=_fake_measure_text),
          patch("openpilot.selfdrive.ui.layouts.home.rl.draw_rectangle_rounded"),
          patch("openpilot.selfdrive.ui.layouts.home.rl.draw_text_ex"),
          patch("openpilot.selfdrive.ui.layouts.home.gui_label") as mock_label,
        ):
          layout._update_state()
          layout._render_header()

        update_text = tr("UPDATE")
        alert_text = trn("{} ALERT", "{} ALERTS", 2).format(2)
        expected_update_w = max(UPDATE_PILL_MIN_WIDTH, int(_fake_measure_text(None, update_text, 40).x) + 2 * PILL_HORIZONTAL_PADDING)
        expected_alert_w = max(ALERT_PILL_MIN_WIDTH, int(_fake_measure_text(None, alert_text, 40).x) + 2 * PILL_HORIZONTAL_PADDING)

        assert layout.update_notif_rect.width == expected_update_w
        assert layout.alert_notif_rect.width == expected_alert_w
        assert layout.alert_notif_rect.x == layout.update_notif_rect.x + layout.update_notif_rect.width + PILL_GAP

        mock_label.assert_called_once()
        version_rect = mock_label.call_args.args[0]
        min_version_x = layout.alert_notif_rect.x + layout.alert_notif_rect.width + SPACING * 1.5
        assert version_rect.x == min_version_x
        assert version_rect.width > 0
        assert version_rect.x + version_rect.width == layout.header_rect.x + layout.header_rect.width

  def test_refresh_recomputes_header_rects_for_hit_testing(self):
    multilang.change_language("de")
    layout, mock_update_alert, mock_offroad_alert = self._build_home_layout()
    mock_ui_state = MagicMock()
    mock_ui_state.notifications.active = []

    with (
      patch("openpilot.selfdrive.ui.layouts.home.gui_app.font", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.measure_text_cached", side_effect=_fake_measure_text),
      patch("openpilot.selfdrive.ui.layouts.home.ui_state", mock_ui_state),
    ):
      layout._update_state()
      mock_update_alert.refresh.return_value = True
      mock_offroad_alert.refresh.return_value = 2
      layout._refresh()

    # Expanded German UPDATE pill exceeds 200px; tapping its right edge still hits UPDATE.
    assert layout.update_notif_rect.width > UPDATE_PILL_MIN_WIDTH
    layout._set_state(HomeLayoutState.HOME)
    update_right_tap = MousePos(layout.update_notif_rect.x + layout.update_notif_rect.width - 10,
                                layout.update_notif_rect.y + layout.update_notif_rect.height / 2)
    layout._handle_mouse_release(update_right_tap)
    assert layout.current_state == HomeLayoutState.UPDATE

    # Tapping the shifted German alert pill hits ALERTS.
    alert_center_tap = MousePos(layout.alert_notif_rect.x + layout.alert_notif_rect.width / 2,
                                layout.alert_notif_rect.y + layout.alert_notif_rect.height / 2)
    layout._handle_mouse_release(alert_center_tap)
    assert layout.current_state == HomeLayoutState.ALERTS

  def test_version_label_skipped_when_no_width_remains(self):
    multilang.change_language("th")
    # Narrow container so update + alert pills + spacing consume the entire header width.
    layout, _, _ = self._build_home_layout(width=700.0)
    layout.update_available = True
    layout.alert_count = 2

    with (
      patch("openpilot.selfdrive.ui.layouts.home.gui_app.font", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.measure_text_cached", side_effect=_fake_measure_text),
      patch("openpilot.selfdrive.ui.layouts.home.rl.draw_rectangle_rounded"),
      patch("openpilot.selfdrive.ui.layouts.home.rl.draw_text_ex"),
      patch("openpilot.selfdrive.ui.layouts.home.gui_label") as mock_label,
    ):
      layout._update_state()
      layout._render_header()

    mock_label.assert_not_called()


if __name__ == "__main__":
  unittest.main()
