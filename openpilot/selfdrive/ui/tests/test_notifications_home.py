import unittest
from unittest.mock import MagicMock, patch

import raylib_nb as rl

from openpilot.selfdrive.ui.layouts.home import HomeLayout, HomeLayoutState, _HomeParamsSnapshot
from openpilot.selfdrive.ui.lib.notifications import Notifications
from openpilot.selfdrive.ui.widgets.notification import NotificationDialog, NotificationWidget


def _make_notification(
  notif_id: str = "notif-1",
  *,
  image: str | None = "/tmp/notif.png",
  dismissed: bool = False,
  menu: object = None,
) -> dict:
  notif: dict = {"id": notif_id, "dismissed": dismissed}
  if image is not None:
    notif["image"] = image
  if menu is not None:
    notif["menu"] = menu
  return notif


def _make_notifications_store(items: list[dict]) -> Notifications:
  params = MagicMock()
  params.get.return_value = list(items)
  with patch("openpilot.selfdrive.ui.lib.notifications.Params", return_value=params):
    return Notifications()


class TestHomeLayoutNotifications(unittest.TestCase):
  def _build_home_layout(self, notifications_store: Notifications) -> tuple[HomeLayout, MagicMock, MagicMock]:
    params = MagicMock()
    params.get.return_value = None
    mock_ui_state = MagicMock()
    mock_ui_state.notifications = notifications_store
    mock_update_alert = MagicMock()
    mock_update_alert.refresh.return_value = False
    mock_offroad_alert = MagicMock()
    mock_offroad_alert.refresh.return_value = 0
    mock_prime = MagicMock()

    with (
      patch("openpilot.selfdrive.ui.layouts.home.Params", return_value=params),
      patch("openpilot.selfdrive.ui.layouts.home.UpdateAlert", return_value=mock_update_alert),
      patch("openpilot.selfdrive.ui.layouts.home.OffroadAlert", return_value=mock_offroad_alert),
      patch("openpilot.selfdrive.ui.layouts.home.PrimeWidget", return_value=mock_prime),
      patch("openpilot.selfdrive.ui.layouts.home.SetupWidget", return_value=MagicMock()),
    ):
      layout = HomeLayout()
    layout.left_column_rect = rl.Rectangle(40, 145, 1300, 895)
    return layout, mock_ui_state, mock_prime

  def test_refresh_filters_dismissed_notifications(self):
    store = _make_notifications_store([
      _make_notification("dismissed-1", dismissed=True),
      _make_notification("active-1", dismissed=False),
      _make_notification("active-2", dismissed=False),
    ])
    layout, mock_ui_state, _ = self._build_home_layout(store)

    with patch("openpilot.selfdrive.ui.layouts.home.ui_state", mock_ui_state):
      layout._refresh()

    assert [n["id"] for n in layout._notifications] == ["active-1", "active-2"]
    assert layout._notification_widget.notification is not None
    assert layout._notification_widget.notification["id"] == "active-1"

  def test_dismiss_advances_to_next_and_falls_back_to_prime_widget(self):
    store = _make_notifications_store([
      _make_notification(
        "notif-1",
        menu=[
          {"title": "Offer 1", "text": "Details 1"},
          {"qr": "https://connect.comma.ai/offer1"},
          {"button": "dismiss"},
        ],
      ),
      _make_notification(
        "notif-2",
        menu=[
          {"title": "Offer 2", "text": "Details 2"},
        ],
      ),
    ])
    layout, mock_ui_state, mock_prime = self._build_home_layout(store)

    with (
      patch("openpilot.selfdrive.ui.layouts.home.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.widgets.notification.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.widgets.notification.gui_app.texture", return_value=MagicMock(id=1, width=80, height=80)),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.widgets.notification.gui_app.push_widget") as mock_push,
      patch("openpilot.selfdrive.ui.widgets.notification.gui_app.pop_widget") as mock_pop,
    ):
      layout._refresh()

      # Renders NotificationWidget while active notifications exist
      with patch.object(layout._notification_widget, "render") as mock_notif_render:
        layout._render_left_column()
        mock_notif_render.assert_called_once_with(layout.left_column_rect)
        mock_prime.render.assert_not_called()

      # Tap opens NotificationDialog for notif-1
      layout._notification_widget._on_click()
      mock_push.assert_called_once()
      dialog1 = mock_push.call_args.args[0]
      assert isinstance(dialog1, NotificationDialog)

      # Dismissing notif-1 immediately advances to notif-2
      dialog1._dismiss()
      mock_pop.assert_called_once()
      assert [n["id"] for n in layout._notifications] == ["notif-2"]
      assert layout._notification_widget.notification is not None
      assert layout._notification_widget.notification["id"] == "notif-2"

      # Tap and dismiss notif-2 (no explicit dismiss card -> fallback dismiss works)
      layout._notification_widget._on_click()
      dialog2 = mock_push.call_args.args[0]
      assert isinstance(dialog2, NotificationDialog)
      assert not dialog2._has_dismiss_card
      dialog2._dismiss()

      # All notifications dismissed -> falls back to PrimeWidget
      assert layout._notifications == []
      assert layout._notification_widget.notification is None
      layout._render_left_column()
      mock_prime.render.assert_called_once_with(layout.left_column_rect)

  def test_render_refresh_tick_is_non_blocking_and_applies_pending_snapshot(self):
    store = _make_notifications_store([])
    params = MagicMock()
    params.get.return_value = None
    params.get_bool.return_value = False
    mock_ui_state = MagicMock()
    mock_ui_state.notifications = store
    mock_update_alert = MagicMock()
    mock_offroad_alert = MagicMock()

    with (
      patch("openpilot.selfdrive.ui.layouts.home.Params", return_value=params),
      patch("openpilot.selfdrive.ui.layouts.home.UpdateAlert", return_value=mock_update_alert),
      patch("openpilot.selfdrive.ui.layouts.home.OffroadAlert", return_value=mock_offroad_alert),
      patch("openpilot.selfdrive.ui.layouts.home.PrimeWidget", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.SetupWidget", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.threading.Thread") as mock_thread_cls,
    ):
      layout = HomeLayout()

    mock_thread_cls.assert_called_once_with(target=layout._params_worker, daemon=True)
    mock_thread_cls.return_value.start.assert_called_once()

    rect = rl.Rectangle(0, 0, 2160, 1080)
    layout._refresh_event.clear()
    layout.last_refresh = 0

    with (
      patch("openpilot.selfdrive.ui.layouts.home.ui_state", mock_ui_state),
      patch("openpilot.selfdrive.ui.layouts.home.gui_app.font", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.measure_text_cached", return_value=rl.Vector2(120, 48)),
      patch.object(layout, "_render_header"),
      patch.object(layout, "_render_home_content"),
      patch.object(layout, "_render_update_view"),
      patch.object(layout, "_render_alerts_view"),
    ):
      layout._render(rect)
      # Refresh tick wakes worker without blocking on Params
      assert layout._refresh_event.is_set()
      params.get.assert_not_called()
      params.get_bool.assert_not_called()

      # Pending snapshot with update transitions HOME -> UPDATE
      mock_update_alert.refresh.return_value = True
      mock_offroad_alert.refresh.return_value = 0
      layout._pending_snapshot = _HomeParamsSnapshot(
        version_description="0.10.0",
        update_available=True,
        release_notes=b"<h1>v0.10</h1>",
        offroad_alerts={},
      )
      layout._render(rect)
      assert layout._version_text == "openpilot 0.10.0"
      assert layout.current_state == HomeLayoutState.UPDATE
      mock_update_alert.refresh.assert_called_once_with(update_available=True, release_notes=b"<h1>v0.10</h1>")
      mock_offroad_alert.refresh.assert_called_once_with({})

      # Snapshot with alerts transitions UPDATE -> ALERTS
      mock_update_alert.refresh.return_value = False
      mock_offroad_alert.refresh.return_value = 1
      layout._pending_snapshot = _HomeParamsSnapshot(
        version_description=None,
        update_available=False,
        release_notes=None,
        offroad_alerts={"Offroad_CarUnrecognized": {"text": "Car unrecognized"}},
      )
      layout._render(rect)
      assert layout._version_text == "openpilot"
      assert layout.current_state == HomeLayoutState.ALERTS

      # Clearing all alerts transitions ALERTS -> HOME
      mock_update_alert.refresh.return_value = False
      mock_offroad_alert.refresh.return_value = 0
      layout._pending_snapshot = _HomeParamsSnapshot(
        version_description=None,
        update_available=False,
        release_notes=None,
        offroad_alerts={},
      )
      layout._render(rect)
      assert layout.current_state == HomeLayoutState.HOME
      params.get.assert_not_called()
      params.get_bool.assert_not_called()

  def test_show_event_requests_background_refresh_without_blocking_params(self):
    params = MagicMock()
    with (
      patch("openpilot.selfdrive.ui.layouts.home.Params", return_value=params),
      patch("openpilot.selfdrive.ui.layouts.home.UpdateAlert", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.OffroadAlert", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.PrimeWidget", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.SetupWidget", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.threading.Thread"),
    ):
      layout = HomeLayout()

    layout._refresh_event.clear()
    layout.show_event()
    assert layout._refresh_event.is_set()
    params.get.assert_not_called()
    params.get_bool.assert_not_called()

  def test_params_worker_drops_realtime_and_survives_transient_errors(self):
    params = MagicMock()
    with (
      patch("openpilot.selfdrive.ui.layouts.home.Params", return_value=params),
      patch("openpilot.selfdrive.ui.layouts.home.UpdateAlert", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.OffroadAlert", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.PrimeWidget", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.SetupWidget", return_value=MagicMock()),
      patch("openpilot.selfdrive.ui.layouts.home.threading.Thread"),
    ):
      layout = HomeLayout()

    expected_snapshot = _HomeParamsSnapshot(
      version_description="0.10.0",
      update_available=False,
      release_notes=None,
      offroad_alerts={},
    )

    class _StopWorker(BaseException):
      pass

    with (
      patch("openpilot.selfdrive.ui.layouts.home.drop_realtime") as mock_drop_rt,
      patch("openpilot.selfdrive.ui.layouts.home.cloudlog.exception") as mock_log_exc,
      patch.object(layout, "_fetch_params_snapshot", side_effect=[RuntimeError("transient"), expected_snapshot]),
      patch.object(layout._refresh_event, "wait", side_effect=[True, _StopWorker()]),
    ):
      with self.assertRaises(_StopWorker):
        layout._params_worker()

    mock_drop_rt.assert_called_once()
    mock_log_exc.assert_called_once()
    assert layout._pending_snapshot == expected_snapshot


class TestNotificationDialog(unittest.TestCase):
  def _build_dialog(self, notification: dict, on_dismiss=None) -> NotificationDialog:
    with (
      patch("openpilot.selfdrive.ui.widgets.notification.gui_app.texture", return_value=MagicMock(id=1, width=80, height=80)),
      patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=MagicMock()),
    ):
      return NotificationDialog(notification, on_dismiss=on_dismiss)

  def test_parses_qr_info_and_dismiss_cards(self):
    notif = _make_notification(
      "notif-1",
      menu=[
        {"qr": "https://connect.comma.ai/promo"},
        {"title": "comma prime", "text": "Scan to activate"},
        {"button": "dismiss"},
      ],
    )
    dialog = self._build_dialog(notif)
    assert dialog._qr_urls == ["https://connect.comma.ai/promo"]
    assert dialog._info_cards == [("comma prime", "Scan to activate")]
    assert dialog._has_dismiss_card

  def test_empty_or_missing_menu_keeps_fallback_dismiss(self):
    on_dismiss = MagicMock()
    mock_ui_state = MagicMock()

    for menu in (None, [], [{"title": "Only info", "text": "No dismiss button"}]):
      dialog = self._build_dialog(_make_notification("notif-empty", menu=menu), on_dismiss=on_dismiss)
      assert not dialog._has_dismiss_card
      assert dialog._dismiss_btn is not None

      with (
        patch("openpilot.selfdrive.ui.widgets.notification.ui_state", mock_ui_state),
        patch("openpilot.selfdrive.ui.widgets.notification.gui_app.pop_widget") as mock_pop,
      ):
        dialog._dismiss()
        mock_pop.assert_called_once()

    assert mock_ui_state.notifications.dismiss.call_count == 3
    assert on_dismiss.call_count == 3

  def test_unknown_and_malformed_menu_entries_log_warnings(self):
    with patch("openpilot.selfdrive.ui.widgets.notification.cloudlog.warning") as mock_warn:
      dialog_bad_type = self._build_dialog(_make_notification("n1", menu="not-a-list"))
      assert dialog_bad_type._qr_urls == []
      assert dialog_bad_type._info_cards == []
      mock_warn.assert_called_once()

    with patch("openpilot.selfdrive.ui.widgets.notification.cloudlog.warning") as mock_warn:
      dialog = self._build_dialog(
        _make_notification(
          "n2",
          menu=[
            "not-a-dict",
            {"qr": 123},
            {"title": 456, "text": "bad title"},
            {"button": "unknown_action"},
            {"foo": "bar"},
            {"title": "Valid", "text": "Still parsed"},
          ],
        )
      )
      assert dialog._info_cards == [("Valid", "Still parsed")]
      assert mock_warn.call_count == 5

  def test_qr_generation_error_falls_back_gracefully(self):
    dialog = self._build_dialog(_make_notification("n1", menu=[{"qr": "https://connect.comma.ai"}]))
    with (
      patch("openpilot.selfdrive.ui.widgets.notification.make_texture", side_effect=RuntimeError("boom")),
      patch("openpilot.selfdrive.ui.widgets.notification.cloudlog.exception") as mock_exc,
    ):
      dialog._generate_qr_textures()
    assert dialog._qr_textures == [None]
    assert dialog._qr_generated
    mock_exc.assert_called_once()

  def test_qr_textures_unloaded_on_hide_and_destroy(self):
    dialog = self._build_dialog(_make_notification("n1", menu=[{"qr": "https://connect.comma.ai"}]))
    fake_texture = MagicMock(id=42, width=250, height=250)
    dialog._qr_textures = [fake_texture]
    dialog._qr_generated = True

    with patch("openpilot.selfdrive.ui.widgets.notification.rl.unload_texture") as mock_unload:
      dialog.hide_event()
      mock_unload.assert_called_once_with(fake_texture)
      assert dialog._qr_textures == []

      # Subsequent __del__ should not double-unload
      dialog.__del__()
      mock_unload.assert_called_once()

    fake_texture2 = MagicMock(id=43, width=250, height=250)
    dialog._qr_textures = [fake_texture2]
    with patch("openpilot.selfdrive.ui.widgets.notification.rl.unload_texture") as mock_unload:
      dialog.__del__()
      mock_unload.assert_called_once_with(fake_texture2)


class TestNotificationWidget(unittest.TestCase):
  def test_missing_or_invalid_image_logs_warning_and_renders_fallback(self):
    widget = NotificationWidget()
    widget.set_notification(_make_notification("n-no-img", image=None, menu=[{"title": "Promo"}]))

    with (
      patch("openpilot.selfdrive.ui.widgets.notification.cloudlog.warning") as mock_warn,
      patch("openpilot.selfdrive.ui.widgets.notification.rl.draw_rectangle_rounded") as mock_rect,
      patch("openpilot.selfdrive.ui.widgets.notification.gui_label") as mock_label,
    ):
      widget._render(rl.Rectangle(0, 0, 1000, 800))
      mock_warn.assert_called_once()
      mock_rect.assert_called_once()
      assert mock_label.call_count == 2

  def test_texture_load_failure_falls_back_safely(self):
    widget = NotificationWidget()
    widget.set_notification(_make_notification("n-bad-img", image="/nonexistent/path.png"))

    with (
      patch("openpilot.selfdrive.ui.widgets.notification.gui_app.texture", side_effect=OSError("missing")),
      patch("openpilot.selfdrive.ui.widgets.notification.cloudlog.warning") as mock_warn,
      patch("openpilot.selfdrive.ui.widgets.notification.rl.draw_rectangle_rounded") as mock_rect,
      patch("openpilot.selfdrive.ui.widgets.notification.gui_label"),
    ):
      widget._render(rl.Rectangle(0, 0, 1000, 800))
      mock_warn.assert_called_once()
      mock_rect.assert_called_once()

  def test_valid_image_renders_with_draw_texture_pro(self):
    widget = NotificationWidget()
    widget.set_notification(_make_notification("n-ok", image="/tmp/valid.png"))
    fake_tex = MagicMock(id=7, width=1000, height=800)

    with (
      patch("openpilot.selfdrive.ui.widgets.notification.gui_app.texture", return_value=fake_tex),
      patch("openpilot.selfdrive.ui.widgets.notification.rl.draw_texture_pro") as mock_draw,
    ):
      widget._render(rl.Rectangle(40, 145, 1300, 895))
      mock_draw.assert_called_once()


if __name__ == "__main__":
  unittest.main()
