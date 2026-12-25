import types
from typing import Any, cast
import unittest
from unittest.mock import MagicMock, patch
import raylib_nb as rl

from openpilot.cereal import log
from openpilot.selfdrive.ui.onroad import alert_renderer as tici_alert_mod
from openpilot.selfdrive.ui.mici.onroad import alert_renderer as mici_alert_mod
from openpilot.selfdrive.ui.mici.onroad import hud_renderer as mici_hud_mod
from openpilot.selfdrive.ui.ui_state import UIStatus
from openpilot.system.ui.lib.application import FONT_SCALE
from openpilot.system.ui.lib.multilang import multilang

AlertSize = log.SelfdriveState.AlertSize
AlertStatus = log.SelfdriveState.AlertStatus


class _FakeSM:
  def __init__(self, selfdrive_state=None, car_state=None, updated_ss=False, recv_time_ss=0.0):
    self._data = {
      'selfdriveState': selfdrive_state or types.SimpleNamespace(
        enabled=False,
        alertSize=types.SimpleNamespace(raw=0),
        alertStatus=types.SimpleNamespace(raw=0),
        alertText1="",
        alertText2="",
        alertHudVisual=0,
        alertType="",
        personality="standard",
      ),
      'carState': car_state or types.SimpleNamespace(
        leftBlinker=False,
        rightBlinker=False,
        vCruiseCluster=255.0,
        vEgoCluster=0.0,
        vEgo=0.0,
        steeringAngleDeg=0.0,
      ),
    }
    self.updated = {'selfdriveState': updated_ss}
    self.recv_time = {'selfdriveState': recv_time_ss}

  def __getitem__(self, key):
    return self._data[key]


def _fake_measure_text(_font, text: str, font_size: int, spacing: float = 0) -> rl.Vector2:
  # Deterministic monospace-like approximation matching real Inter proportions (~0.56em per char)
  char_w = font_size * 0.56
  width = len(text) * char_w + max(0, len(text) - 1) * spacing
  return rl.Vector2(width, font_size * FONT_SCALE)


class TestFallbackAlertTranslations(unittest.TestCase):
  def setUp(self):
    self._orig_lang = multilang.language
    self.addCleanup(multilang.change_language, self._orig_lang)

  def test_fallback_alerts_update_on_live_language_change(self):
    multilang.change_language("en")

    # 1. ALERT_STARTUP_PENDING
    sm_startup = cast(Any, _FakeSM(updated_ss=False))
    with (
      patch.object(tici_alert_mod.ui_state, 'started_time', 0.0),
      patch.object(tici_alert_mod.ui_state, 'received_since_started', return_value=False),
      patch.object(tici_alert_mod.time, 'monotonic', return_value=20.0),
    ):
      en_startup = tici_alert_mod.get_alert(sm_startup)
      assert en_startup is not None
      self.assertEqual(en_startup.text1, "openpilot Unavailable")
      self.assertEqual(en_startup.text2, "Waiting to start")

      multilang.change_language("de")
      de_startup = tici_alert_mod.get_alert(sm_startup)
      assert de_startup is not None
      self.assertEqual(de_startup.text1, "openpilot nicht verfügbar")
      self.assertEqual(de_startup.text2, "Warten auf Start")

    # 2. ALERT_CRITICAL_TIMEOUT
    ss_enabled = types.SimpleNamespace(enabled=True, active=True, state=0, alertSize=0)
    sm_timeout = cast(Any, _FakeSM(selfdrive_state=ss_enabled, updated_ss=False, recv_time_ss=10.0))
    with (
      patch.object(tici_alert_mod, 'COMMA_HARDWARE', True),
      patch.object(tici_alert_mod.ui_state, 'started_time', 0.0),
      patch.object(tici_alert_mod.ui_state, 'received_since_started', return_value=True),
      patch.object(tici_alert_mod.time, 'monotonic', return_value=18.0),
    ):
      de_timeout = tici_alert_mod.get_alert(sm_timeout)
      assert de_timeout is not None
      self.assertEqual(de_timeout.text1, "SOFORT DIE KONTROLLE ÜBERNEHMEN")
      self.assertEqual(de_timeout.text2, "System reagiert nicht")

      multilang.change_language("en")
      en_timeout = tici_alert_mod.get_alert(sm_timeout)
      assert en_timeout is not None
      self.assertEqual(en_timeout.text1, "TAKE CONTROL IMMEDIATELY")
      self.assertEqual(en_timeout.text2, "System Unresponsive")

    # 3. ALERT_CRITICAL_REBOOT
    ss_disabled = types.SimpleNamespace(enabled=False, active=False, state=0, alertSize=0)
    sm_reboot = cast(Any, _FakeSM(selfdrive_state=ss_disabled, updated_ss=False, recv_time_ss=10.0))
    with (
      patch.object(tici_alert_mod, 'COMMA_HARDWARE', True),
      patch.object(tici_alert_mod.ui_state, 'started_time', 0.0),
      patch.object(tici_alert_mod.ui_state, 'received_since_started', return_value=True),
      patch.object(tici_alert_mod.time, 'monotonic', return_value=25.0),
    ):
      en_reboot = tici_alert_mod.get_alert(sm_reboot)
      assert en_reboot is not None
      self.assertEqual(en_reboot.text1, "System Unresponsive")
      self.assertEqual(en_reboot.text2, "Reboot Device")

      multilang.change_language("de")
      de_reboot = tici_alert_mod.get_alert(sm_reboot)
      assert de_reboot is not None
      self.assertEqual(de_reboot.text1, "System reagiert nicht")
      self.assertEqual(de_reboot.text2, "Gerät neu starten")

    # Module constants must stay untranslated source keys
    self.assertEqual(tici_alert_mod.ALERT_STARTUP_PENDING.text1, "openpilot Unavailable")
    self.assertEqual(tici_alert_mod.ALERT_CRITICAL_TIMEOUT.text1, "TAKE CONTROL IMMEDIATELY")
    self.assertEqual(tici_alert_mod.ALERT_CRITICAL_REBOOT.text2, "Reboot Device")


class TestTiciAlertWrapping(unittest.TestCase):
  def _render_alert_and_capture_lines(self, alert: tici_alert_mod.Alert, content_width: int):
    drawn_lines: list[tuple[str, float, float, float, float, int]] = []

    def _capture_draw_text_ex(font, text, pos, font_size, spacing, _color):
      size = _fake_measure_text(font, text, font_size, spacing)
      drawn_lines.append((text, pos.x, pos.y, size.x, size.y, font_size))

    fake_font = MagicMock()
    with (
      patch('openpilot.system.ui.widgets.label.gui_app.font', return_value=fake_font),
      patch('openpilot.system.ui.widgets.label.replace_emoji', side_effect=lambda t, _: (t, {})),
      patch('openpilot.system.ui.widgets.label.measure_text_cached', side_effect=_fake_measure_text),
      patch('openpilot.system.ui.lib.wrap_text.measure_text_cached', side_effect=_fake_measure_text),
      patch.object(tici_alert_mod, 'get_alert', return_value=alert),
      patch.object(rl, 'draw_rectangle_rounded'),
      patch.object(rl, 'draw_rectangle_rec'),
      patch.object(rl, 'draw_text_ex', side_effect=_capture_draw_text_ex),
    ):
      renderer = tici_alert_mod.AlertRenderer()
      # _content_rect width = text_width + 2 * (ALERT_MARGIN + ALERT_PADDING) = text_width + 200
      content_rect = rl.Rectangle(30, 30, content_width + 2 * (tici_alert_mod.ALERT_MARGIN + tici_alert_mod.ALERT_PADDING), 1020)
      alert_rect = renderer._get_alert_rect(content_rect, alert.size)
      renderer._render(content_rect)

    text_left = alert_rect.x + tici_alert_mod.ALERT_PADDING
    text_right = alert_rect.x + alert_rect.width - tici_alert_mod.ALERT_PADDING
    return alert_rect, text_left, text_right, drawn_lines

  def test_big_model_failed_fits_without_overlap_or_clipping(self):
    alert = tici_alert_mod.Alert(
      text1="Big Model Failed ",
      text2="Restart the car to retry,\nsmall model is still available",
      size=AlertSize.mid,
      status=AlertStatus.normal,
    )
    for text_width in (1900, 1600):
      alert_rect, text_left, text_right, lines = self._render_alert_and_capture_lines(alert, text_width)
      self.assertEqual(len(lines), 3)

      title_line = lines[0]
      sub_lines = lines[1:]
      self.assertEqual(title_line[0].strip(), "Big Model Failed")
      self.assertEqual(sub_lines[0][0], "Restart the car to retry,")
      self.assertEqual(sub_lines[1][0], "small model is still available")

      for text, x, y, w, h, _ in lines:
        self.assertGreaterEqual(x, text_left - 0.5, f"clipped left for {text!r} at width {text_width}")
        self.assertLessEqual(x + w, text_right + 0.5, f"clipped right for {text!r} at width {text_width}")
        self.assertGreaterEqual(y, alert_rect.y, f"overflowed top for {text!r} at width {text_width}")
        self.assertLessEqual(y + h, alert_rect.y + alert_rect.height + 0.5, f"overflowed bottom for {text!r} at width {text_width}")

      # Subtitle must start strictly below title
      title_bottom = title_line[2] + title_line[4]
      self.assertGreater(sub_lines[0][2], title_bottom)

  def test_long_60_char_small_and_mid_alerts_wrap_without_clipping(self):
    long_localized = "Achtung: Lenkrad festhalten und Spurwechsel vorsichtig prüfen"
    self.assertGreaterEqual(len(long_localized), 60)

    for size in (AlertSize.small, AlertSize.mid):
      alert = tici_alert_mod.Alert(
        text1=long_localized,
        text2=long_localized if size == AlertSize.mid else "",
        size=size,
        status=AlertStatus.userPrompt,
      )
      for text_width in (1900, 1600):
        alert_rect, text_left, text_right, lines = self._render_alert_and_capture_lines(alert, text_width)
        self.assertGreaterEqual(len(lines), 2)
        for text, x, y, w, h, _ in lines:
          self.assertGreaterEqual(x, text_left - 0.5, f"clipped left for {text!r} (size={size}, width={text_width})")
          self.assertLessEqual(x + w, text_right + 0.5, f"clipped right for {text!r} (size={size}, width={text_width})")
          self.assertGreaterEqual(y, alert_rect.y, f"overflowed top for {text!r} (size={size}, width={text_width})")
          self.assertLessEqual(y + h, alert_rect.y + alert_rect.height + 0.5, f"overflowed bottom for {text!r} (size={size}, width={text_width})")

        if size == AlertSize.mid:
          title_lines = [ln for ln in lines if ln[5] == tici_alert_mod.ALERT_FONT_BIG]
          sub_lines = [ln for ln in lines if ln[5] == tici_alert_mod.ALERT_FONT_SMALL]
          self.assertTrue(title_lines)
          self.assertTrue(sub_lines)
          title_bottom = max(ln[2] + ln[4] for ln in title_lines)
          sub_top = min(ln[2] for ln in sub_lines)
          self.assertGreater(sub_top, title_bottom)


class TestTiciLaneChangeAlertIcons(unittest.TestCase):
  def _render_with_icons(self, renderer: tici_alert_mod.AlertRenderer, alert: tici_alert_mod.Alert,
                         left_blinker: bool = False, right_blinker: bool = False):
    drawn_lines: list[tuple[str, float, float, float, float, int]] = []
    drawn_textures: list[tuple[Any, float, float, int]] = []

    def _fake_texture(path, w, h, flip_x=False, **_kwargs):
      return types.SimpleNamespace(path=path, width=w, height=h, flip_x=flip_x)

    def _capture_draw_text_ex(font, text, pos, font_size, spacing, _color):
      size = _fake_measure_text(font, text, font_size, spacing)
      drawn_lines.append((text, pos.x, pos.y, size.x, size.y, font_size))

    def _capture_draw_texture_ex(texture, pos, _rot, _scale, color):
      drawn_textures.append((texture, pos.x, pos.y, color.a))

    fake_font = MagicMock()
    sm = _FakeSM(car_state=types.SimpleNamespace(leftBlinker=left_blinker, rightBlinker=right_blinker))
    content_rect = rl.Rectangle(30, 30, 2100, 1020)

    with (
      patch.object(tici_alert_mod.gui_app, 'texture', side_effect=_fake_texture),
      patch('openpilot.system.ui.widgets.label.gui_app.font', return_value=fake_font),
      patch('openpilot.system.ui.widgets.label.replace_emoji', side_effect=lambda t, _: (t, {})),
      patch('openpilot.system.ui.widgets.label.measure_text_cached', side_effect=_fake_measure_text),
      patch('openpilot.system.ui.lib.wrap_text.measure_text_cached', side_effect=_fake_measure_text),
      patch.object(tici_alert_mod, 'get_alert', return_value=alert),
      patch.object(tici_alert_mod.ui_state, 'sm', sm),
      patch.object(rl, 'draw_rectangle_rounded'),
      patch.object(rl, 'draw_rectangle_rec'),
      patch.object(rl, 'draw_text_ex', side_effect=_capture_draw_text_ex),
      patch.object(rl, 'draw_texture_ex', side_effect=_capture_draw_texture_ex),
    ):
      alert_rect = renderer._get_alert_rect(content_rect, alert.size)
      renderer._render(content_rect)

    return alert_rect, drawn_lines, drawn_textures

  def _assert_no_clipping_or_icon_overlap(self, alert_rect, lines, textures):
    self.assertEqual(len(textures), 1)
    tex, icon_x, icon_y, _alpha = textures[0]
    icon_left, icon_right = icon_x, icon_x + tex.width
    self.assertGreaterEqual(icon_left, alert_rect.x)
    self.assertLessEqual(icon_right, alert_rect.x + alert_rect.width)
    self.assertGreaterEqual(icon_y, alert_rect.y)
    self.assertLessEqual(icon_y + tex.height, alert_rect.y + alert_rect.height)

    self.assertTrue(lines)
    for text, x, y, w, h, _ in lines:
      self.assertGreaterEqual(x, alert_rect.x, f"clipped left for {text!r}")
      self.assertLessEqual(x + w, alert_rect.x + alert_rect.width, f"clipped right for {text!r}")
      self.assertGreaterEqual(y, alert_rect.y, f"overflowed top for {text!r}")
      self.assertLessEqual(y + h, alert_rect.y + alert_rect.height + 0.5, f"overflowed bottom for {text!r}")
      # Text horizontal span must not overlap icon horizontal span
      overlaps_icon = not (x + w <= icon_left or x >= icon_right)
      self.assertFalse(overlaps_icon, f"text {text!r} ({x}..{x + w}) overlaps icon ({icon_left}..{icon_right})")

  def test_pre_lane_change_left_right_lane_change_and_blocked_icons(self):
    with patch('openpilot.system.ui.widgets.label.gui_app.font', return_value=MagicMock()):
      renderer = tici_alert_mod.AlertRenderer()

    # 1. preLaneChangeLeft (mid alert with hands-free copy)
    alert_left = tici_alert_mod.Alert(
      text1="Auto Lane Change Left",
      text2="Hands-Free Active · Cancel with Turn Signal",
      size=AlertSize.mid,
      status=AlertStatus.normal,
      alert_type="preLaneChangeLeft/warning",
    )
    rect, lines, textures = self._render_with_icons(renderer, alert_left, left_blinker=True)
    self._assert_no_clipping_or_icon_overlap(rect, lines, textures)
    self.assertEqual(textures[0][0].path, 'icons_mici/onroad/turn_signal_left.png')
    self.assertFalse(textures[0][0].flip_x)
    self.assertLess(textures[0][1], rect.x + rect.width / 2)

    # 2. laneChange continues with left icon from previous side
    alert_changing = tici_alert_mod.Alert(
      text1="Changing Lanes",
      text2="",
      size=AlertSize.small,
      status=AlertStatus.normal,
      alert_type="laneChange/warning",
    )
    rect, lines, textures = self._render_with_icons(renderer, alert_changing)
    self._assert_no_clipping_or_icon_overlap(rect, lines, textures)
    self.assertEqual(textures[0][0].path, 'icons_mici/onroad/turn_signal_left.png')
    self.assertFalse(textures[0][0].flip_x)

    # 3. preLaneChangeRight uses horizontally flipped turn signal on the right side
    alert_right = tici_alert_mod.Alert(
      text1="Steer Right to Start Lane Change Once Safe",
      text2="",
      size=AlertSize.small,
      status=AlertStatus.normal,
      alert_type="preLaneChangeRight/warning",
    )
    rect, lines, textures = self._render_with_icons(renderer, alert_right, right_blinker=True)
    self._assert_no_clipping_or_icon_overlap(rect, lines, textures)
    self.assertEqual(textures[0][0].path, 'icons_mici/onroad/turn_signal_left.png')
    self.assertTrue(textures[0][0].flip_x)
    self.assertGreater(textures[0][1], rect.x + rect.width / 2)

    # 4. laneChangeBlocked renders blindspot icon on active blinker side (left and right)
    alert_blocked = tici_alert_mod.Alert(
      text1="Car Detected in Blindspot",
      text2="",
      size=AlertSize.small,
      status=AlertStatus.userPrompt,
      alert_type="laneChangeBlocked/warning",
    )
    rect, lines, textures = self._render_with_icons(renderer, alert_blocked, left_blinker=True)
    self._assert_no_clipping_or_icon_overlap(rect, lines, textures)
    self.assertEqual(textures[0][0].path, 'icons_mici/onroad/blind_spot_left.png')
    self.assertFalse(textures[0][0].flip_x)
    self.assertEqual(textures[0][3], 255)

    rect, lines, textures = self._render_with_icons(renderer, alert_blocked, right_blinker=True)
    self._assert_no_clipping_or_icon_overlap(rect, lines, textures)
    self.assertEqual(textures[0][0].path, 'icons_mici/onroad/blind_spot_left.png')
    self.assertTrue(textures[0][0].flip_x)
    self.assertEqual(textures[0][3], 255)


class TestMiciAlertIconSpacing(unittest.TestCase):
  def _make_renderer(self) -> mici_alert_mod.AlertRenderer:
    def _fake_texture(path, w, h, **_kwargs):
      return types.SimpleNamespace(path=path, width=w, height=h)

    fake_font = MagicMock()
    with (
      patch.object(mici_alert_mod.gui_app, 'texture', side_effect=_fake_texture),
      patch.object(mici_alert_mod.gui_app, 'font', return_value=fake_font),
      patch('openpilot.system.ui.widgets.label.gui_app.font', return_value=fake_font),
    ):
      renderer = mici_alert_mod.AlertRenderer(alert_source=lambda: None)
    renderer._rect = rl.Rectangle(100, 0, 436, 240)
    return renderer

  def test_lane_change_blocked_clears_142px_blind_spot_footprint(self):
    renderer = self._make_renderer()
    alert = tici_alert_mod.Alert(text1="Car Detected in Blindspot", alert_type="laneChangeBlocked/warning")

    # Left blind-spot icon: 134px texture + 8px margin = 142px from rect.x
    sm_left = _FakeSM(car_state=types.SimpleNamespace(leftBlinker=True, rightBlinker=False))
    with patch.object(mici_alert_mod.ui_state, 'sm', sm_left):
      layout_left = renderer._icon_helper(alert)

    assert layout_left.icon is not None
    left_icon_right_edge = renderer._rect.x + layout_left.icon.margin_x + layout_left.icon.texture.width
    self.assertEqual(left_icon_right_edge, renderer._rect.x + 142)
    self.assertGreaterEqual(layout_left.text_rect.x, left_icon_right_edge)
    self.assertGreater(layout_left.text_rect.x, renderer._rect.x + 142)
    self.assertAlmostEqual(
      layout_left.text_rect.x + layout_left.text_rect.width,
      renderer._rect.x + renderer._rect.width - mici_alert_mod.ALERT_MARGIN,
    )

    # Right blind-spot icon: 134px texture + 8px margin = 142px from rect right edge
    sm_right = _FakeSM(car_state=types.SimpleNamespace(leftBlinker=False, rightBlinker=True))
    with patch.object(mici_alert_mod.ui_state, 'sm', sm_right):
      layout_right = renderer._icon_helper(alert)

    assert layout_right.icon is not None
    right_icon_left_edge = renderer._rect.x + renderer._rect.width - layout_right.icon.margin_x - layout_right.icon.texture.width
    self.assertEqual(right_icon_left_edge, renderer._rect.x + renderer._rect.width - 142)
    self.assertEqual(layout_right.text_rect.x, renderer._rect.x + mici_alert_mod.ALERT_MARGIN)
    self.assertLess(layout_right.text_rect.x + layout_right.text_rect.width, right_icon_left_edge)


class TestMiciHudToastAlpha(unittest.TestCase):
  def _make_hud(self) -> mici_hud_mod.HudRenderer:
    fake_font = MagicMock()
    fake_texture = types.SimpleNamespace(width=52, height=52)
    with (
      patch.object(mici_hud_mod.gui_app, 'font', return_value=fake_font),
      patch.object(mici_hud_mod.gui_app, 'texture', return_value=fake_texture),
      patch.object(mici_hud_mod, 'glow_highlight_texture', return_value=fake_texture),
      patch.object(mici_hud_mod, 'TorqueBar', return_value=MagicMock()),
    ):
      hud = mici_hud_mod.HudRenderer()
    return hud

  def test_personality_toast_shows_when_cruise_speed_is_unset(self):
    hud = self._make_hud()
    rect = rl.Rectangle(0, 0, 436, 240)
    drawn_texts: list[str] = []

    def _capture_draw_text(_font, text, _pos, _size, _alpha, _clip):
      drawn_texts.append(text)

    sm = _FakeSM(
      selfdrive_state=types.SimpleNamespace(enabled=False, personality="standard"),
      car_state=types.SimpleNamespace(vCruiseCluster=255.0, vEgoCluster=0.0, vEgo=0.0),
    )

    with (
      patch.object(mici_hud_mod.ui_state, 'sm', sm),
      patch.object(mici_hud_mod.ui_state, 'received_since_started', return_value=True),
      patch.object(mici_hud_mod, '_draw_text', side_effect=_capture_draw_text),
      patch.object(hud, '_draw_model_source'),
      patch.object(hud._status, 'weight', side_effect=lambda s: 1.0 if s == UIStatus.DISENGAGED else 0.0),
      patch.object(rl, 'get_time', return_value=10.0),
    ):
      # Initial state: cruise unset, personality "standard"
      hud._update_state()
      self.assertFalse(hud.is_cruise_set)

      # Change personality while cruise speed remains unset
      sm['selfdriveState'].personality = "aggressive"
      hud._update_state()
      self.assertFalse(hud.is_cruise_set)
      self.assertTrue(hud._show_personality)

    with (
      patch.object(mici_hud_mod, '_draw_text', side_effect=_capture_draw_text),
      patch.object(hud, '_draw_model_source'),
      patch.object(hud._status, 'weight', side_effect=lambda s: 1.0 if s == UIStatus.DISENGAGED else 0.0),
      patch.object(rl, 'get_time', return_value=10.5),
    ):
      for _ in range(10):
        hud._render(rect)

    self.assertGreater(hud._personality_alpha_filter.x, 0.01)
    self.assertTrue(hud.drawing_top_icons())
    assert "aggressive" in drawn_texts
    assert "driving personality" in drawn_texts
    assert "MAX" not in drawn_texts

  def test_clearing_cruise_speed_mid_fade_decays_alpha_and_restores_top_icons(self):
    hud = self._make_hud()
    rect = rl.Rectangle(0, 0, 436, 240)

    hud.is_cruise_set = True
    hud.set_speed = 65.0
    hud._show_personality = False
    hud._set_speed_changed_time = 10.0

    with (
      patch.object(mici_hud_mod, '_draw_text'),
      patch.object(hud, '_draw_model_source'),
      patch.object(hud._status, 'weight', return_value=0.0),
      patch.object(rl, 'get_time', return_value=10.5),
    ):
      for _ in range(15):
        hud._render(rect)

    self.assertGreater(hud._set_speed_alpha, 0.01)
    self.assertTrue(hud.drawing_top_icons())

    # Clear cruise speed mid-fade while still within SET_SPEED_PERSISTENCE window
    hud.is_cruise_set = False
    with (
      patch.object(mici_hud_mod, '_draw_text'),
      patch.object(hud, '_draw_model_source'),
      patch.object(hud._status, 'weight', return_value=0.0),
      patch.object(rl, 'get_time', return_value=10.6),
    ):
      for _ in range(60):
        hud._render(rect)

    self.assertLess(hud._set_speed_alpha, 0.01)
    self.assertFalse(hud.drawing_top_icons())


class TestLeadDepartureAlertRendering(unittest.TestCase):
  def test_tici_renders_lead_departure_banner_engaged_and_disengaged(self):
    fake_font = MagicMock()
    with patch('openpilot.system.ui.widgets.label.gui_app.font', return_value=fake_font):
      renderer = tici_alert_mod.AlertRenderer()

    rect = rl.Rectangle(0, 0, 2160, 1080)
    for enabled in (False, True):
      ss = types.SimpleNamespace(
        enabled=enabled,
        alertSize=types.SimpleNamespace(raw=int(AlertSize.small)),
        alertStatus=types.SimpleNamespace(raw=int(AlertStatus.normal)),
        alertText1="Lead Vehicle Departed",
        alertText2="",
        alertHudVisual=0,
        alertType="leadDeparture/permanent",
        personality="standard",
      )
      sm = cast(Any, _FakeSM(selfdrive_state=ss, updated_ss=True))
      drawn: list[str] = []

      with (
        patch.object(tici_alert_mod.ui_state, 'sm', sm),
        patch.object(tici_alert_mod.ui_state, 'received_since_started', return_value=True),
        patch('openpilot.system.ui.widgets.label.replace_emoji', side_effect=lambda text, _chars: (text, {})),
        patch('openpilot.system.ui.lib.text_measure.rl.measure_text_ex', side_effect=_fake_measure_text),
        patch.object(rl, 'draw_rectangle_rounded'),
        patch('openpilot.system.ui.widgets.label.rl.draw_text_ex',
              side_effect=lambda _font, text, *_args, out=drawn: out.append(text)),
      ):
        renderer.render(rect)

      assert "Lead Vehicle Departed" in drawn

  def test_mici_renders_lead_departure_banner_engaged_and_disengaged(self):
    def _fake_texture(path, w, h, **_kwargs):
      return types.SimpleNamespace(path=path, width=w, height=h)

    fake_font = MagicMock()
    for enabled in (False, True):
      ss = types.SimpleNamespace(
        enabled=enabled,
        alertSize=types.SimpleNamespace(raw=int(AlertSize.small)),
        alertStatus=types.SimpleNamespace(raw=int(AlertStatus.normal)),
        alertText1="Lead Departed",
        alertText2="",
        alertHudVisual=0,
        alertType="leadDeparture/permanent",
        personality="standard",
      )
      sm = cast(Any, _FakeSM(selfdrive_state=ss, updated_ss=True))
      with (
        patch.object(mici_alert_mod.gui_app, 'texture', side_effect=_fake_texture),
        patch.object(mici_alert_mod.gui_app, 'font', return_value=fake_font),
        patch('openpilot.system.ui.widgets.label.gui_app.font', return_value=fake_font),
      ):
        renderer = mici_alert_mod.AlertRenderer(alert_source=lambda sm=sm: tici_alert_mod.get_alert(sm))

      rect = rl.Rectangle(100, 0, 436, 240)
      drawn: list[str] = []
      with (
        patch.object(tici_alert_mod.ui_state, 'received_since_started', return_value=True),
        patch.object(mici_alert_mod.ui_state, 'sm', sm),
        patch.object(mici_alert_mod.gui_app, 'font', return_value=fake_font),
        patch('openpilot.system.ui.widgets.label.gui_app.font', return_value=fake_font),
        patch('openpilot.system.ui.widgets.label.replace_emoji', side_effect=lambda text, _chars: (text, {})),
        patch('openpilot.system.ui.lib.text_measure.rl.measure_text_ex', side_effect=_fake_measure_text),
        patch.object(rl, 'draw_rectangle'),
        patch.object(rl, 'draw_rectangle_gradient_v'),
        patch('openpilot.system.ui.widgets.label.rl.draw_text_ex',
              side_effect=lambda _font, text, *_args, out=drawn: out.append(text)),
      ):
        rendered = renderer.render(rect)

      self.assertTrue(rendered)
      assert "lead departed" in " ".join(drawn)


if __name__ == '__main__':
  unittest.main()
