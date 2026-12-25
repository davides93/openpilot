import importlib
import importlib.util
import json
import os
import sys
import types
import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from openpilot.common.basedir import BASEDIR
from openpilot.selfdrive.selfdrived.offroad_alert_actions import (
  OffroadAlertAction,
  OffroadAlertActionId,
  load_offroad_alert_actions,
  parse_offroad_alert_actions,
)

OFFROAD_ALERTS_PATH = os.path.join(BASEDIR, "openpilot/selfdrive/selfdrived/alerts_offroad.json")


def _stub_module(name: str, **attrs: Any) -> Any:
  mod: Any = types.ModuleType(name)
  for key, value in attrs.items():
    setattr(mod, key, value)
  return mod


def _install_native_stubs_if_missing() -> None:
  """Provide minimal stubs only when native openpilot extensions are unavailable."""
  if "raylib_nb" not in sys.modules and importlib.util.find_spec("raylib_nb") is None:
    class Color:
      def __init__(self, r=0, g=0, b=0, a=255):
        self.r, self.g, self.b, self.a = r, g, b, a

    class Rectangle:
      def __init__(self, x=0.0, y=0.0, width=0.0, height=0.0):
        self.x, self.y, self.width, self.height = x, y, width, height

    class Vector2:
      def __init__(self, x=0.0, y=0.0):
        self.x, self.y = x, y

    class Texture:
      def __init__(self, width=64, height=64):
        self.width, self.height = width, height

    sys.modules["raylib_nb"] = _stub_module(
      "raylib_nb",
      Color=Color,
      Rectangle=Rectangle,
      Vector2=Vector2,
      Texture=Texture,
      Font=object,
      WHITE=Color(255, 255, 255, 255),
      BLACK=Color(0, 0, 0, 255),
      GRAY=Color(128, 128, 128, 255),
      RED=Color(255, 0, 0, 255),
      get_time=lambda: 0.0,
      draw_rectangle_rounded=MagicMock(),
      draw_text_ex=MagicMock(),
      draw_texture_ex=MagicMock(),
      begin_scissor_mode=MagicMock(),
      end_scissor_mode=MagicMock(),
      check_collision_point_rec=MagicMock(return_value=False),
      get_collision_rec=MagicMock(side_effect=lambda a, b: a),
      __getattr__=lambda name: MagicMock(name=f"rl.{name}"),
    )

  if "numpy" not in sys.modules and importlib.util.find_spec("numpy") is None:
    sys.modules["numpy"] = _stub_module(
      "numpy",
      ndarray=object,
      interp=lambda x, xp, fp: float(fp[0]),
      __getattr__=lambda name: MagicMock(name=f"np.{name}"),
    )

  if "capnp" not in sys.modules and importlib.util.find_spec("capnp") is None:
    sys.modules["capnp"] = _stub_module(
      "capnp",
      __getattr__=lambda name: MagicMock(name=f"capnp.{name}"),
    )

  if "setproctitle" not in sys.modules and importlib.util.find_spec("setproctitle") is None:
    sys.modules["setproctitle"] = _stub_module("setproctitle", getproctitle=lambda: "pytest")

  if "zstandard" not in sys.modules and importlib.util.find_spec("zstandard") is None:
    sys.modules["zstandard"] = _stub_module("zstandard")

  for pkg_name in ("jeepney", "jeepney.bus_messages", "jeepney.wrappers", "jeepney.io", "jeepney.io.blocking", "jeepney.io.threading", "jeepney.low_level",
                   "msgq", "msgq.visionipc", "qrcode", "jwt", "requests", "PIL", "PIL.Image", "av", "scipy", "scipy.interpolate"):
    root_name = pkg_name.split(".")[0]
    if pkg_name not in sys.modules and (root_name in sys.modules or importlib.util.find_spec(root_name) is None):
      sys.modules[pkg_name] = _stub_module(
        pkg_name,
        __path__=[],
        __getattr__=lambda name, p=pkg_name: MagicMock(name=f"{p}.{name}"),
      )

  if "opendbc" not in sys.modules and importlib.util.find_spec("opendbc") is None:
    structs_mod = _stub_module("opendbc.car.structs", car=MagicMock())
    car_pkg = _stub_module(
      "opendbc.car",
      __path__=[],
      ACCELERATION_DUE_TO_GRAVITY=9.81,
      __getattr__=lambda name: MagicMock(name=f"opendbc.car.{name}"),
      structs=structs_mod,
    )
    opendbc_pkg = _stub_module("opendbc", __path__=[], car=car_pkg)
    sys.modules["opendbc"] = opendbc_pkg
    sys.modules["opendbc.car"] = car_pkg
    sys.modules["opendbc.car.structs"] = structs_mod

  # Stub alertmanager with real JSON catalog if cereal/capnp cannot be imported
  if "openpilot.selfdrive.selfdrived.alertmanager" not in sys.modules:
    try:
      importlib.import_module("openpilot.selfdrive.selfdrived.alertmanager")
    except Exception:
      with open(OFFROAD_ALERTS_PATH) as f:
        alerts = json.load(f)
      sys.modules["openpilot.selfdrive.selfdrived.alertmanager"] = _stub_module(
        "openpilot.selfdrive.selfdrived.alertmanager",
        OFFROAD_ALERTS=alerts,
        OFFROAD_ALERT_ACTIONS=load_offroad_alert_actions(alerts),
        OffroadAlertAction=OffroadAlertAction,
        OffroadAlertActionId=OffroadAlertActionId,
        parse_offroad_alert_actions=parse_offroad_alert_actions,
        set_offroad_alert=MagicMock(),
      )

  # Stub native Params / Hardware / ui_state / messaging if compiled extensions are missing
  if "openpilot.common.params" not in sys.modules:
    try:
      importlib.import_module("openpilot.common.params")
    except Exception:
      sys.modules["openpilot.common.params"] = _stub_module("openpilot.common.params", Params=MagicMock)

  if "openpilot.common.hardware" not in sys.modules:
    try:
      importlib.import_module("openpilot.common.hardware")
    except Exception:
      paths_stub = MagicMock()
      paths_stub.swaglog_root = lambda: "/tmp"
      paths_stub.swaglog_ipc = lambda: "/tmp/swaglog_test"
      hw_sub = _stub_module("openpilot.common.hardware.hw", Paths=paths_stub)
      hw_pkg = _stub_module(
        "openpilot.common.hardware",
        __path__=[],
        HARDWARE=MagicMock(),
        PC=True,
        TICI=False,
        MICI=False,
        COMMA_HARDWARE=False,
        hw=hw_sub,
      )
      sys.modules["openpilot.common.hardware"] = hw_pkg
      sys.modules["openpilot.common.hardware.hw"] = hw_sub

  if "openpilot.cereal.messaging" not in sys.modules:
    try:
      importlib.import_module("openpilot.cereal.messaging")
    except Exception:
      msg_mod = _stub_module(
        "openpilot.cereal.messaging",
        PubMaster=MagicMock,
        SubMaster=MagicMock,
        new_message=MagicMock(),
        __getattr__=lambda name: MagicMock(name=f"messaging.{name}"),
      )
      vipc_mod = _stub_module(
        "openpilot.cereal.visionipc",
        __getattr__=lambda name: MagicMock(name=f"visionipc.{name}"),
      )
      cereal_mod = _stub_module(
        "openpilot.cereal",
        __path__=[],
        log=MagicMock(),
        messaging=msg_mod,
        visionipc=vipc_mod,
      )
      sys.modules["openpilot.cereal"] = cereal_mod
      sys.modules["openpilot.cereal.messaging"] = msg_mod
      sys.modules["openpilot.cereal.visionipc"] = vipc_mod

  if "openpilot.system.ui.lib.application" not in sys.modules:
    try:
      importlib.import_module("openpilot.system.ui.lib.application")
    except Exception:
      from enum import IntEnum

      class FontWeight(IntEnum):
        NORMAL = 0
        MEDIUM = 1
        SEMI_BOLD = 2
        BOLD = 3
        ROMAN = 4
        DISPLAY = 5
        UNIFONT = 6

      class TextAlignment(IntEnum):
        LEFT = 0
        CENTER = 1
        RIGHT = 2

      class TextAlignmentVertical(IntEnum):
        TOP = 0
        MIDDLE = 1
        BOTTOM = 2

      class MousePos:
        def __init__(self, x=0.0, y=0.0):
          self.x, self.y = x, y

      class MouseEvent:
        def __init__(self, pos=None, slot=0, left_pressed=False, left_released=False, left_down=False, t=0.0):
          self.pos = pos or MousePos()
          self.slot = slot
          self.left_pressed = left_pressed
          self.left_released = left_released
          self.left_down = left_down
          self.t = t

      gui_app_stub = MagicMock()
      gui_app_stub.width = 536
      gui_app_stub.height = 240
      gui_app_stub.target_fps = 60
      gui_app_stub.show_touches = False
      gui_app_stub.mouse_events = []
      rl_mod: Any = sys.modules["raylib_nb"]
      sys.modules["openpilot.system.ui.lib.application"] = _stub_module(
        "openpilot.system.ui.lib.application",
        FontWeight=FontWeight,
        TextAlignment=TextAlignment,
        TextAlignmentVertical=TextAlignmentVertical,
        MousePos=MousePos,
        MouseEvent=MouseEvent,
        FONT_SCALE=0.8,
        MAX_TOUCH_SLOTS=2,
        DEFAULT_TEXT_SIZE=60,
        DEFAULT_TEXT_COLOR=rl_mod.WHITE,
        font_fallback=lambda font, *a, **kw: font,
        ASSETS_DIR=MagicMock(),
        __getattr__=lambda name: MagicMock(name=f"application.{name}"),
        gui_app=gui_app_stub,
      )

  if "openpilot.selfdrive.ui.ui_state" not in sys.modules:
    try:
      importlib.import_module("openpilot.selfdrive.ui.ui_state")
    except Exception:
      sys.modules["openpilot.selfdrive.ui.ui_state"] = _stub_module(
        "openpilot.selfdrive.ui.ui_state",
        ui_state=MagicMock(),
        device=MagicMock(awake=True),
        ChestnutState=MagicMock(),
        __getattr__=lambda name: MagicMock(name=f"ui_state.{name}"),
      )


class _FakeParams:
  def __init__(self, initial: dict | None = None):
    self._store: dict = dict(initial or {})

  def get(self, key: str):
    return self._store.get(key)

  def get_bool(self, key: str, default: bool = False) -> bool:
    return bool(self._store.get(key, default))

  def put(self, key: str, value, block: bool = False):
    self._store[key] = value

  def put_bool(self, key: str, value: bool, block: bool = False):
    self._store[key] = bool(value)

  def remove(self, key: str):
    self._store.pop(key, None)


class TestOffroadAlertActionCatalog(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    with open(OFFROAD_ALERTS_PATH) as f:
      cls.catalog = json.load(f)

  def test_catalog_schema_integrity(self):
    actions_by_alert = load_offroad_alert_actions(self.catalog)
    assert set(actions_by_alert.keys()) == set(self.catalog.keys())

    for key, actions in actions_by_alert.items():
      for action in actions:
        assert isinstance(action, OffroadAlertAction)
        assert isinstance(action.id, OffroadAlertActionId)
        assert isinstance(action.label, str) and action.label.strip(), f"Empty label for {key}"

  def test_expected_action_mappings(self):
    actions_by_alert = load_offroad_alert_actions(self.catalog)
    expected = {
      "Offroad_ConnectivityNeeded": (
        OffroadAlertActionId.OPEN_NETWORK,
        OffroadAlertActionId.SNOOZE_UPDATE,
      ),
      "Offroad_ConnectivityNeededPrompt": (OffroadAlertActionId.OPEN_NETWORK,),
      "Offroad_UpdateFailed": (
        OffroadAlertActionId.OPEN_SOFTWARE,
        OffroadAlertActionId.CONFIRM_UNINSTALL,
      ),
      "Offroad_DriverMonitoringUncertain": (OffroadAlertActionId.OPEN_DRIVER_VIEW,),
      "Offroad_UnregisteredHardware": (OffroadAlertActionId.SHOW_DONGLE_ID,),
      "Offroad_UploadsIgnored": (OffroadAlertActionId.SHOW_DONGLE_ID,),
      "Offroad_ExcessiveActuation": (
        OffroadAlertActionId.SHOW_DONGLE_ID,
        OffroadAlertActionId.ACKNOWLEDGE_EXCESSIVE_ACTUATION,
        OffroadAlertActionId.CONFIRM_UNINSTALL,
      ),
      "Offroad_Pairing": (OffroadAlertActionId.OPEN_PAIRING,),
    }

    for alert_key, expected_ids in expected.items():
      actual_ids = tuple(action.id for action in actions_by_alert[alert_key])
      assert actual_ids == expected_ids, f"Mismatch for {alert_key}: {actual_ids} != {expected_ids}"

  def test_alerts_without_actions_are_backward_compatible(self):
    assert parse_offroad_alert_actions({"text": "Simple alert", "severity": 0}) == ()
    assert parse_offroad_alert_actions(self.catalog["Offroad_TemperatureTooHigh"]) == ()
    assert parse_offroad_alert_actions(self.catalog["Offroad_Recalibration"]) == ()

  def test_invalid_actions_rejected(self):
    with self.assertRaises(ValueError):
      parse_offroad_alert_actions({"actions": [{"id": "unknown_intent", "label": "Oops"}]})
    with self.assertRaises(ValueError):
      parse_offroad_alert_actions({"actions": [{"id": "snooze_update", "label": "   "}]})
    with self.assertRaises(ValueError):
      parse_offroad_alert_actions({"actions": "not-a-list"})


class TestComma3XOffroadAlertActions(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    _install_native_stubs_if_missing()
    with open(OFFROAD_ALERTS_PATH) as f:
      cls.catalog = json.load(f)

  def _make_offroad_alert(self, initial_params: dict | None = None):
    import openpilot.selfdrive.ui.widgets.offroad_alerts as mod

    fake_params = _FakeParams(initial_params)
    font_patch = patch.object(mod.gui_app, "font", return_value=MagicMock())
    font_patch.start()
    self.addCleanup(font_patch.stop)
    with patch.object(mod, "Params", return_value=fake_params):
      widget = mod.OffroadAlert()
    return widget, fake_params, mod

  def test_coactive_connectivity_and_excessive_actuation_both_visible_and_clickable(self):
    initial = {
      "Offroad_ConnectivityNeeded": dict(self.catalog["Offroad_ConnectivityNeeded"], extra=""),
      "Offroad_ExcessiveActuation": dict(self.catalog["Offroad_ExcessiveActuation"], extra="lateral"),
    }
    widget, fake_params, _ = self._make_offroad_alert(initial)
    dismissed = []
    widget.set_dismiss_callback(lambda: dismissed.append(True))

    count = widget.refresh()
    assert count == 2

    alerts_by_key = {a.key: a for a in widget.sorted_alerts}
    conn_alert = alerts_by_key["Offroad_ConnectivityNeeded"]
    actuation_alert = alerts_by_key["Offroad_ExcessiveActuation"]

    assert conn_alert.visible is True
    assert actuation_alert.visible is True
    assert all(btn.is_visible for btn in conn_alert.buttons)
    assert all(btn.is_visible for btn in actuation_alert.buttons)

    conn_labels = [btn.text for btn in conn_alert.buttons]
    actuation_labels = [btn.text for btn in actuation_alert.buttons]
    assert "Snooze Update" in conn_labels
    assert "Wi-Fi Settings" in conn_labels
    assert "Acknowledge" in actuation_labels
    assert "Dongle ID" in actuation_labels

    # Acknowledge excessive actuation should NOT hide Offroad_ConnectivityNeeded or dismiss while it remains
    ack_btn = actuation_alert.buttons[actuation_labels.index("Acknowledge")]
    assert ack_btn._click_callback is not None
    ack_btn._click_callback()

    assert fake_params.get("Offroad_ExcessiveActuation") is None
    assert actuation_alert.visible is False
    assert conn_alert.visible is True
    assert all(btn.is_visible for btn in conn_alert.buttons)
    assert dismissed == []

    # Snooze Update remains clickable and writes SnoozeUpdate = True
    snooze_btn = conn_alert.buttons[conn_labels.index("Snooze Update")]
    assert snooze_btn._click_callback is not None
    snooze_btn._click_callback()

    assert fake_params.get_bool("SnoozeUpdate") is True
    assert dismissed == [True]

  def test_alert_without_actions_has_no_buttons(self):
    initial = {
      "Offroad_TemperatureTooHigh": dict(self.catalog["Offroad_TemperatureTooHigh"], extra="80C"),
    }
    widget, _, _ = self._make_offroad_alert(initial)
    assert widget.refresh() == 1
    temp_alert = next(a for a in widget.sorted_alerts if a.key == "Offroad_TemperatureTooHigh")
    assert temp_alert.visible is True
    assert temp_alert.actions == ()
    assert temp_alert.buttons == []

  def test_all_action_dispatches_on_comma_3x(self):
    initial = {
      "DongleId": "test-dongle-1234",
      "HardwareSerial": "serial-9999",
      "Offroad_ExcessiveActuation": dict(self.catalog["Offroad_ExcessiveActuation"], extra="lateral"),
    }
    widget, fake_params, mod = self._make_offroad_alert(initial)
    widget.refresh()

    opened_panels = []
    dismissed = []
    pushed_widgets = []

    class FakePanelType:
      DEVICE = 0
      NETWORK = 1
      SOFTWARE = 3

    fake_settings_mod = _stub_module("openpilot.selfdrive.ui.layouts.settings.settings", PanelType=FakePanelType)
    fake_cabin_mod = _stub_module("openpilot.selfdrive.ui.onroad.cabin_camera_dialog", CabinCameraDialog=MagicMock(name="CabinCameraDialog"))
    fake_pairing_mod = _stub_module("openpilot.selfdrive.ui.widgets.pairing_dialog", PairingDialog=MagicMock(name="PairingDialog"))

    widget.set_open_settings_callback(lambda panel: opened_panels.append(panel))
    widget.set_dismiss_callback(lambda: dismissed.append(True))

    with (
      patch.dict(sys.modules, {
        "openpilot.selfdrive.ui.layouts.settings.settings": fake_settings_mod,
        "openpilot.selfdrive.ui.onroad.cabin_camera_dialog": fake_cabin_mod,
        "openpilot.selfdrive.ui.widgets.pairing_dialog": fake_pairing_mod,
      }),
      patch.object(mod.gui_app, "push_widget", side_effect=pushed_widgets.append),
      patch.object(mod, "ConfirmDialog", side_effect=lambda *args, **kwargs: MagicMock(args=args, kwargs=kwargs)),
    ):
      widget.handle_action(OffroadAlertActionId.OPEN_NETWORK)
      widget.handle_action(OffroadAlertActionId.OPEN_DEVICE)
      widget.handle_action(OffroadAlertActionId.OPEN_SOFTWARE)
      widget.handle_action(OffroadAlertActionId.SHOW_DONGLE_ID)
      assert opened_panels == [
        FakePanelType.NETWORK,
        FakePanelType.DEVICE,
        FakePanelType.SOFTWARE,
        FakePanelType.DEVICE,
      ]

      widget.handle_action(OffroadAlertActionId.OPEN_DRIVER_VIEW)
      fake_cabin_mod.CabinCameraDialog.assert_called_once()

      widget.handle_action(OffroadAlertActionId.OPEN_PAIRING)
      fake_pairing_mod.PairingDialog.assert_called_once()

      widget.handle_action(OffroadAlertActionId.CONFIRM_UNINSTALL)
      confirm_dlg = pushed_widgets[-1]
      confirm_cb = confirm_dlg.kwargs["callback"]
      confirm_cb(mod.DialogResult.CANCEL)
      assert fake_params.get_bool("DoUninstall") is False
      confirm_cb(mod.DialogResult.CONFIRM)
      assert fake_params.get_bool("DoUninstall") is True

      widget.handle_action(OffroadAlertActionId.ACKNOWLEDGE_EXCESSIVE_ACTUATION)
      assert fake_params.get("Offroad_ExcessiveActuation") is None
      assert len(dismissed) == 1

      widget.handle_action(OffroadAlertActionId.SNOOZE_UPDATE)
      assert fake_params.get_bool("SnoozeUpdate") is True
      assert len(dismissed) == 2

      # Fallback Dongle ID dialog when open_settings callback is not wired
      widget.set_open_settings_callback(None)
      with patch.object(mod, "alert_dialog", side_effect=lambda msg: ("alert_dialog", msg)):
        widget.handle_action(OffroadAlertActionId.SHOW_DONGLE_ID)
      assert pushed_widgets[-1][0] == "alert_dialog"
      assert "test-dongle-1234" in pushed_widgets[-1][1]

  def test_acknowledge_excessive_actuation_invokes_on_alert_dismissed_callback(self):
    initial = {
      "Offroad_ConnectivityNeeded": dict(self.catalog["Offroad_ConnectivityNeeded"], extra=""),
      "Offroad_ExcessiveActuation": dict(self.catalog["Offroad_ExcessiveActuation"], extra="lateral"),
    }
    widget, fake_params, _ = self._make_offroad_alert(initial)
    dismissed = []
    badge_refreshed = []
    widget.set_dismiss_callback(lambda: dismissed.append(True))
    widget.set_on_alert_dismissed_callback(lambda: badge_refreshed.append(True))

    assert widget.refresh() == 2
    widget.handle_action(OffroadAlertActionId.ACKNOWLEDGE_EXCESSIVE_ACTUATION)

    assert fake_params.get("Offroad_ExcessiveActuation") is None
    assert len(badge_refreshed) == 1
    assert dismissed == []

    # When it is the last remaining alert, both badge refresh and dismiss callback fire
    fake_params.remove("Offroad_ConnectivityNeeded")
    fake_params.put("Offroad_ExcessiveActuation", dict(self.catalog["Offroad_ExcessiveActuation"], extra="lateral"))
    assert widget.refresh() == 1
    widget.handle_action(OffroadAlertActionId.ACKNOWLEDGE_EXCESSIVE_ACTUATION)

    assert len(badge_refreshed) == 2
    assert dismissed == [True]

  def test_footer_right_aligned_buttons_positioned_accurately_on_frame_1_and_locale_change(self):
    initial = {
      "Offroad_CarUnrecognized": dict(self.catalog["Offroad_CarUnrecognized"], extra=""),
    }
    alert_widget, _, mod = self._make_offroad_alert(initial)
    alert_widget.refresh()
    assert alert_widget.vehicle_diagnostics_btn.is_visible is True
    assert alert_widget.vehicle_diagnostics_btn.rect.width == 0

    container = mod.rl.Rectangle(0, 0, 2160, 1080)
    measured_widths = [540.0]

    def fake_measure(_font, _text, _size):
      return mod.rl.Vector2(measured_widths[0], 48)

    with (
      patch.object(mod, "measure_text_cached", side_effect=fake_measure),
      patch.object(mod.rl, "draw_rectangle_rounded"),
      patch.object(mod.rl, "draw_text_ex"),
    ):
      # Frame 1: rect.width is still 0 before render(), must use measure_width()
      alert_widget._render_footer(container)
      expected_w = max(540.0 + 120.0, 520)
      expected_x = container.x + container.width - mod.AlertConstants.MARGIN - expected_w
      assert alert_widget.vehicle_diagnostics_btn.rect.x == expected_x

      # Simulate runtime locale change widening the label
      measured_widths[0] = 700.0
      alert_widget._render_footer(container)
      expected_w_locale = max(700.0 + 120.0, 520)
      expected_x_locale = container.x + container.width - mod.AlertConstants.MARGIN - expected_w_locale
      assert alert_widget.vehicle_diagnostics_btn.rect.x == expected_x_locale

      # Same frame-1 check for UpdateAlert reboot_btn
      with (
        patch.object(mod, "Params", return_value=_FakeParams()),
        patch.object(mod.gui_app, "font", return_value=MagicMock()),
        patch.object(mod, "HtmlRenderer", return_value=MagicMock()),
      ):
        update_widget = mod.UpdateAlert()
      assert update_widget.reboot_btn.rect.width == 0
      measured_widths[0] = 620.0
      update_widget._render_footer(container)
      expected_reboot_w = max(620.0 + 120.0, 600)
      expected_reboot_x = container.x + container.width - mod.AlertConstants.MARGIN - expected_reboot_w
      assert update_widget.reboot_btn.rect.x == expected_reboot_x


class TestCommaFourOffroadAlertActions(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    _install_native_stubs_if_missing()
    with open(OFFROAD_ALERTS_PATH) as f:
      cls.catalog = json.load(f)

  def _make_mici_alerts(self, initial_params: dict | None = None):
    import openpilot.selfdrive.ui.mici.layouts.offroad_alerts as mod

    fake_params = _FakeParams(initial_params)
    with (
      patch.object(mod, "Params", return_value=fake_params),
      patch.object(mod.threading, "Thread", return_value=MagicMock()),
      patch.object(mod.gui_app, "add_nav_stack_tick"),
      patch.object(mod.gui_app, "texture", return_value=MagicMock(width=64, height=64)),
      patch.object(mod.gui_app, "font", return_value=MagicMock()),
      patch.object(mod, "UnifiedLabel", side_effect=lambda *a, **kw: MagicMock(get_content_height=MagicMock(return_value=32))),
    ):
      widget = mod.MiciOffroadAlerts()
    return widget, fake_params, mod

  def test_single_action_dispatches_directly_and_no_action_has_no_handler(self):
    widget, _, mod = self._make_mici_alerts()
    dispatched: list[OffroadAlertActionId] = []
    widget.set_action_callback(dispatched.append)

    items_by_key = {item.alert_data.key: item for item in widget.alert_items}

    # Single-action alerts dispatch directly without pushing a NavScroller sheet
    with patch.object(mod.gui_app, "push_widget") as mock_push:
      for key, expected_action in (
        ("Offroad_ConnectivityNeededPrompt", OffroadAlertActionId.OPEN_NETWORK),
        ("Offroad_DriverMonitoringUncertain", OffroadAlertActionId.OPEN_DRIVER_VIEW),
        ("Offroad_UnregisteredHardware", OffroadAlertActionId.SHOW_DONGLE_ID),
        ("Offroad_UploadsIgnored", OffroadAlertActionId.SHOW_DONGLE_ID),
        ("Offroad_Pairing", OffroadAlertActionId.OPEN_PAIRING),
      ):
        dispatched.clear()
        item = items_by_key[key]
        assert item._click_callback is not None
        item._click_callback()
        assert dispatched == [expected_action]
      mock_push.assert_not_called()

    # Alerts without declared actions have no click callback and no tap indicator
    for key in ("Offroad_TemperatureTooHigh", "Offroad_Recalibration"):
      item = items_by_key[key]
      assert item._click_callback is None
      assert item._action_text == ""

  def test_multi_action_alert_pushes_nav_scroller_sheet_with_pill_buttons(self):
    widget, _, mod = self._make_mici_alerts()
    dispatched: list[OffroadAlertActionId] = []
    widget.set_action_callback(dispatched.append)

    items_by_key = {item.alert_data.key: item for item in widget.alert_items}
    conn_item = items_by_key["Offroad_ConnectivityNeeded"]
    assert conn_item._click_callback is not None

    # Refresh so _update_content runs and populates the tap indicator
    conn_item.alert_data.text = self.catalog["Offroad_ConnectivityNeeded"]["text"]
    conn_item.alert_data.visible = True
    conn_item._update_content()
    assert conn_item._action_text == "Tap for options ›"

    pushed_sheets = []
    created_buttons = []

    class FakeScroller:
      def __init__(self):
        self._scroller = MagicMock()
        self.dismissed_callbacks = []

      def dismiss(self, callback=None):
        self.dismissed_callbacks.append(callback)
        if callback:
          callback()

    class FakePillButton:
      def __init__(self, label: str):
        self.label = label
        self.click_cb = None
        created_buttons.append(self)

      def set_click_callback(self, cb):
        self.click_cb = cb

    with (
      patch.object(mod, "NavScroller", FakeScroller),
      patch.object(mod, "BigPillButton", FakePillButton),
      patch.object(mod.gui_app, "push_widget", side_effect=pushed_sheets.append),
    ):
      conn_item._click_callback()

    assert len(pushed_sheets) == 1
    assert [btn.label for btn in created_buttons] == ["Wi-Fi Settings", "Snooze Update"]

    # Clicking Snooze Update dismisses sheet and dispatches SNOOZE_UPDATE
    created_buttons[1].click_cb()
    assert dispatched == [OffroadAlertActionId.SNOOZE_UPDATE]

  def test_confirm_uninstall_uses_big_confirmation_dialog_and_acknowledge_clears_alert(self):
    widget, fake_params, mod = self._make_mici_alerts({
      "Offroad_ExcessiveActuation": dict(self.catalog["Offroad_ExcessiveActuation"], extra="lateral"),
    })

    pushed = []
    with (
      patch.object(mod.gui_app, "texture", return_value=MagicMock()),
      patch.object(mod.gui_app, "push_widget", side_effect=pushed.append),
      patch.object(mod, "BigConfirmationDialog", side_effect=lambda title, icon, cb, **kw: (title, cb, kw)),
    ):
      widget.confirm_uninstall()

    assert len(pushed) == 1
    title, confirm_cb, kwargs = pushed[0]
    assert "uninstall" in title.lower()
    assert kwargs["exit_on_confirm"] is False
    assert fake_params.get_bool("DoUninstall") is False
    confirm_cb()
    assert fake_params.get_bool("DoUninstall") is True

    # Acknowledge removes param and immediately clears visibility
    actuation_item = next(i for i in widget.alert_items if i.alert_data.key == "Offroad_ExcessiveActuation")
    actuation_item.alert_data.text = "Excessive lateral actuation."
    actuation_item.alert_data.visible = True
    widget.acknowledge_excessive_actuation()
    assert fake_params.get("Offroad_ExcessiveActuation") is None
    assert actuation_item.alert_data.visible is False

  def test_mici_main_layout_action_router_handles_all_intents(self):
    # Verify MiciMainLayout._handle_alert_action routes all 9 OffroadAlertActionId values
    import openpilot.selfdrive.ui.mici.layouts.main as main_mod

    fake_params = _FakeParams()
    dummy = object.__new__(main_mod.MiciMainLayout)
    dummy._alerts_layout = MagicMock(params=fake_params)
    dummy._settings_layout = MagicMock()
    dummy._home_layout = MagicMock()
    dummy._scroll_to = MagicMock()

    with patch.object(main_mod.gui_app, "pop_widgets_to") as mock_pop:
      dummy._handle_alert_action(OffroadAlertActionId.SNOOZE_UPDATE)
      assert fake_params.get_bool("SnoozeUpdate") is True
      mock_pop.assert_called_once()
      assert mock_pop.call_args.args[0] is dummy
      # Invoking the pop callback scrolls to home
      mock_pop.call_args.args[1]()
      dummy._scroll_to.assert_called_once_with(dummy._home_layout)

    dummy._handle_alert_action(OffroadAlertActionId.OPEN_NETWORK)
    dummy._settings_layout.show_network.assert_called_once()

    dummy._handle_alert_action(OffroadAlertActionId.OPEN_DEVICE)
    dummy._settings_layout.show_device.assert_called_once()

    dummy._handle_alert_action(OffroadAlertActionId.OPEN_DRIVER_VIEW)
    dummy._settings_layout.show_driver_view.assert_called_once()

    dummy._handle_alert_action(OffroadAlertActionId.OPEN_SOFTWARE)
    dummy._settings_layout.show_software.assert_called_once()

    dummy._handle_alert_action(OffroadAlertActionId.SHOW_DONGLE_ID)
    dummy._settings_layout.show_dongle_id.assert_called_once()

    dummy._handle_alert_action(OffroadAlertActionId.CONFIRM_UNINSTALL)
    dummy._alerts_layout.confirm_uninstall.assert_called_once()

    dummy._handle_alert_action(OffroadAlertActionId.ACKNOWLEDGE_EXCESSIVE_ACTUATION)
    dummy._alerts_layout.acknowledge_excessive_actuation.assert_called_once()

    dummy._handle_alert_action(OffroadAlertActionId.OPEN_PAIRING)
    dummy._settings_layout.show_pairing.assert_called_once()

  def test_mici_settings_show_dongle_id_and_driver_view(self):
    import openpilot.selfdrive.ui.mici.layouts.settings.settings as settings_mod

    settings = object.__new__(settings_mod.SettingsLayout)
    pushed = []

    class FakeScroller:
      def __init__(self):
        self._scroller = MagicMock()

    with (
      patch.object(settings_mod, "NavScroller", FakeScroller),
      patch.object(settings_mod, "DeviceInfoLayoutMici", return_value="device-info-widget") as mock_info,
      patch.object(settings_mod.gui_app, "push_widget", side_effect=pushed.append),
    ):
      settings.show_dongle_id()

    mock_info.assert_called_once()
    assert len(pushed) == 1
    pushed[0]._scroller.add_widget.assert_called_once_with("device-info-widget")

    pushed.clear()
    with (
      patch.object(settings_mod.ui_state, "is_offroad", return_value=True),
      patch.object(settings_mod, "CabinCameraDialog", return_value="cabin-cam-dialog") as mock_cam,
      patch.object(settings_mod.gui_app, "push_widget", side_effect=pushed.append),
    ):
      settings.show_driver_view()

    mock_cam.assert_called_once()
    assert pushed == ["cabin-cam-dialog"]

  def test_comma_3x_home_layout_forwards_open_settings_callback(self):
    import openpilot.selfdrive.ui.layouts.home as home_mod

    home = object.__new__(home_mod.HomeLayout)
    home.offroad_alert = MagicMock()
    cb = MagicMock()
    home.set_open_settings_callback(cb)
    home.offroad_alert.set_open_settings_callback.assert_called_once_with(cb)

  def test_mici_tap_hints_shown_for_update_available_and_car_unrecognized(self):
    widget, _, mod = self._make_mici_alerts()
    items_by_key = {item.alert_data.key: item for item in widget.alert_items}

    update_item = items_by_key["UpdateAvailable"]
    car_unrec_item = items_by_key["Offroad_CarUnrecognized"]
    temp_item = items_by_key["Offroad_TemperatureTooHigh"]

    update_item.alert_data.text = "Update available. Tap to update."
    update_item.alert_data.visible = True
    update_item._update_content()
    assert update_item._action_text == "Reboot and Update ›"

    car_unrec_item.alert_data.text = self.catalog["Offroad_CarUnrecognized"]["text"]
    car_unrec_item.alert_data.visible = True
    car_unrec_item._update_content()
    assert car_unrec_item._action_text == "Vehicle Diagnostics ›"

    temp_item.alert_data.text = self.catalog["Offroad_TemperatureTooHigh"]["text"]
    temp_item.alert_data.visible = True
    temp_item._update_content()
    assert temp_item._action_text == ""

    # Verify action_hint is translated dynamically via tr()
    with patch.object(mod, "tr", side_effect=lambda s: f"TR:{s}"):
      update_item._update_content()
      car_unrec_item._update_content()
      assert update_item._action_text == "TR:Reboot and Update ›"
      assert car_unrec_item._action_text == "TR:Vehicle Diagnostics ›"
