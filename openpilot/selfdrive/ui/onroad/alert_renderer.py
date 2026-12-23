import time
import raylib_nb as rl
from dataclasses import dataclass, replace
from openpilot.cereal import messaging, log
from opendbc.car.structs import car
from openpilot.selfdrive.selfdrived.engagement import is_steering_engaged
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.common.hardware import COMMA_HARDWARE
from openpilot.system.ui.lib.application import FontWeight, FONT_SCALE, TextAlignment, TextAlignmentVertical
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import Label, UnifiedLabel

AlertSize = log.SelfdriveState.AlertSize
AlertStatus = log.SelfdriveState.AlertStatus

ALERT_MARGIN = 40
ALERT_PADDING = 60
ALERT_LINE_SPACING = 45
ALERT_VERTICAL_PADDING = 8
ALERT_MID_LINE_SPACING = 24
ALERT_BORDER_RADIUS = 30

ALERT_FONT_SMALL = 66
ALERT_FONT_MEDIUM = 74
ALERT_FONT_BIG = 88

ALERT_HEIGHTS = {
  AlertSize.small: 271,
  AlertSize.mid: 420,
}

SELFDRIVE_STATE_TIMEOUT = 5  # Seconds
SELFDRIVE_UNRESPONSIVE_TIMEOUT = 10  # Seconds

# Constants
ALERT_COLORS = {
  AlertStatus.normal: rl.Color(0x15, 0x15, 0x15, 0xF1),      # #151515 with alpha 0xF1
  AlertStatus.userPrompt: rl.Color(0xDA, 0x6F, 0x25, 0xF1),  # #DA6F25 with alpha 0xF1
  AlertStatus.critical: rl.Color(0xC9, 0x22, 0x31, 0xF1),    # #C92231 with alpha 0xF1
}


@dataclass
class Alert:
  text1: str = ""
  text2: str = ""
  size: int = 0
  status: int = 0
  visual_alert: int = car.CarControl.HUDControl.VisualAlert.none
  alert_type: str = ""


# Pre-defined alert instances
ALERT_STARTUP_PENDING = Alert(
  text1=tr_noop("openpilot Unavailable"),
  text2=tr_noop("Waiting to start"),
  size=AlertSize.mid,
  status=AlertStatus.normal,
)

ALERT_CRITICAL_TIMEOUT = Alert(
  text1=tr_noop("TAKE CONTROL IMMEDIATELY"),
  text2=tr_noop("System Unresponsive"),
  size=AlertSize.full,
  status=AlertStatus.critical,
)

ALERT_CRITICAL_REBOOT = Alert(
  text1=tr_noop("System Unresponsive"),
  text2=tr_noop("Reboot Device"),
  size=AlertSize.mid,
  status=AlertStatus.normal,
)


def _translate_alert(alert: Alert) -> Alert:
  return replace(alert, text1=tr(alert.text1), text2=tr(alert.text2))


def get_alert(sm: messaging.SubMaster) -> Alert | None:
  """Generate the current alert based on selfdrive state."""
  ss = sm['selfdriveState']

  # Check if selfdriveState messages have stopped arriving
  if not sm.updated['selfdriveState']:
    time_since_onroad = time.monotonic() - ui_state.started_time

    # 1. Never received selfdriveState since going onroad
    waiting_for_startup = not ui_state.received_since_started('selfdriveState')
    if waiting_for_startup and time_since_onroad > 10:
      return _translate_alert(ALERT_STARTUP_PENDING)

    # 2. Lost communication with selfdriveState after receiving it
    if COMMA_HARDWARE and not waiting_for_startup:
      ss_missing = time.monotonic() - sm.recv_time['selfdriveState']
      if ss_missing > SELFDRIVE_STATE_TIMEOUT:
        if is_steering_engaged(ss.enabled, ss.active, ss.state) and (ss_missing - SELFDRIVE_STATE_TIMEOUT) < SELFDRIVE_UNRESPONSIVE_TIMEOUT:
          return _translate_alert(ALERT_CRITICAL_TIMEOUT)
        return _translate_alert(ALERT_CRITICAL_REBOOT)

  # No alert if size is none
  if ss.alertSize == 0:
    return None

  # Don't get old alert
  if not ui_state.received_since_started('selfdriveState'):
    return None

  # Return current alert
  return Alert(text1=ss.alertText1, text2=ss.alertText2, size=ss.alertSize.raw, status=ss.alertStatus.raw,
               visual_alert=ss.alertHudVisual, alert_type=ss.alertType)


class AlertRenderer(Widget):
  def __init__(self):
    super().__init__()
    self._small_text1_label = UnifiedLabel(
      "",
      font_size=ALERT_FONT_MEDIUM,
      font_weight=FontWeight.BOLD,
      text_color=rl.WHITE,
      alignment=TextAlignment.CENTER,
      alignment_vertical=TextAlignmentVertical.MIDDLE,
      elide=True,
      wrap_text=True,
    )
    self._mid_text1_label = UnifiedLabel(
      "",
      font_size=ALERT_FONT_BIG,
      font_weight=FontWeight.BOLD,
      text_color=rl.WHITE,
      alignment=TextAlignment.CENTER,
      alignment_vertical=TextAlignmentVertical.TOP,
      elide=True,
      wrap_text=True,
    )
    self._mid_text2_label = UnifiedLabel(
      "",
      font_size=ALERT_FONT_SMALL,
      font_weight=FontWeight.NORMAL,
      text_color=rl.WHITE,
      alignment=TextAlignment.CENTER,
      alignment_vertical=TextAlignmentVertical.TOP,
      elide=True,
      wrap_text=True,
    )

    # font size is set dynamically
    self._full_text1_label = Label("", font_size=0, font_weight=FontWeight.BOLD, text_alignment=TextAlignment.CENTER,
                                   text_alignment_vertical=TextAlignmentVertical.TOP)
    self._full_text2_label = Label("", font_size=ALERT_FONT_BIG, text_alignment=TextAlignment.CENTER,
                                   text_alignment_vertical=TextAlignmentVertical.TOP)

  def _render(self, rect: rl.Rectangle):
    alert = get_alert(ui_state.sm)
    if not alert:
      return

    alert_rect = self._get_alert_rect(rect, alert.size)
    self._draw_background(alert_rect, alert)

    vertical_padding = ALERT_PADDING if alert.size == AlertSize.full else ALERT_VERTICAL_PADDING
    text_rect = rl.Rectangle(
      alert_rect.x + ALERT_PADDING,
      alert_rect.y + vertical_padding,
      alert_rect.width - 2 * ALERT_PADDING,
      alert_rect.height - 2 * vertical_padding,
    )
    self._draw_text(text_rect, alert)

  def _get_alert_rect(self, rect: rl.Rectangle, size: int) -> rl.Rectangle:
    if size == AlertSize.full:
      return rect

    h = ALERT_HEIGHTS.get(size, rect.height)
    return rl.Rectangle(rect.x + ALERT_MARGIN, rect.y + rect.height - h + ALERT_MARGIN,
                        rect.width - ALERT_MARGIN * 2, h - ALERT_MARGIN * 2)

  def _draw_background(self, rect: rl.Rectangle, alert: Alert) -> None:
    color = ALERT_COLORS.get(alert.status, ALERT_COLORS[AlertStatus.normal])

    if alert.size != AlertSize.full:
      roundness = ALERT_BORDER_RADIUS / (min(rect.width, rect.height) / 2)
      rl.draw_rectangle_rounded(rect, roundness, 10, color)
    else:
      rl.draw_rectangle_rec(rect, color)

  def _draw_text(self, rect: rl.Rectangle, alert: Alert) -> None:
    if alert.size == AlertSize.small:
      self._small_text1_label.set_text(alert.text1)
      self._small_text1_label.render(rect)

    elif alert.size == AlertSize.mid:
      self._mid_text1_label.set_text(alert.text1)
      text1_height = self._mid_text1_label.get_content_height(rect.width)

      if alert.text2:
        self._mid_text2_label.set_text(alert.text2)
        text2_height = self._mid_text2_label.get_content_height(rect.width)
        total_height = text1_height + ALERT_MID_LINE_SPACING + text2_height

        if total_height <= rect.height:
          start_y = rect.y + (rect.height - total_height) / 2
          text1_rect = rl.Rectangle(rect.x, start_y, rect.width, text1_height)
          text2_rect = rl.Rectangle(rect.x, start_y + text1_height + ALERT_MID_LINE_SPACING, rect.width, text2_height)
        else:
          min_text2_height = min(text2_height, ALERT_FONT_SMALL * FONT_SCALE)
          max_text1_height = max(0.0, rect.height - ALERT_MID_LINE_SPACING - min_text2_height)
          text1_alloc = min(text1_height, max_text1_height)
          text2_y = rect.y + text1_alloc + ALERT_MID_LINE_SPACING
          text2_alloc = max(0.0, rect.y + rect.height - text2_y)
          text1_rect = rl.Rectangle(rect.x, rect.y, rect.width, text1_alloc)
          text2_rect = rl.Rectangle(rect.x, text2_y, rect.width, text2_alloc)

        self._mid_text1_label.render(text1_rect)
        self._mid_text2_label.render(text2_rect)
      else:
        text1_alloc = min(text1_height, rect.height)
        start_y = rect.y + (rect.height - text1_alloc) / 2
        self._mid_text1_label.render(rl.Rectangle(rect.x, start_y, rect.width, text1_alloc))

    else:
      is_long = len(alert.text1) > 15
      font_size1 = 132 if is_long else 177

      top_offset = 200 if is_long or '\n' in alert.text1 else 270
      title_rect = rl.Rectangle(rect.x, rect.y + top_offset, rect.width, 600)
      self._full_text1_label.set_font_size(font_size1)
      self._full_text1_label.set_text(alert.text1)
      self._full_text1_label.render(title_rect)

      bottom_offset = 361 if is_long else 420
      subtitle_rect = rl.Rectangle(rect.x, rect.y + rect.height - bottom_offset, rect.width, 300)
      self._full_text2_label.set_text(alert.text2)
      self._full_text2_label.render(subtitle_rect)
