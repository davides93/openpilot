from collections.abc import Callable

from openpilot.common.params import Params
from openpilot.selfdrive.ui.lib.vehicle_diagnostics import (
  EcuInfo,
  RecognitionStatus,
  VehicleDiagnosticsSnapshot,
  collect_vehicle_diagnostics,
  dismiss_car_unrecognized_alert,
)
from openpilot.selfdrive.ui.mici.widgets.button import BigPillButton, GreyBigButton
from openpilot.selfdrive.ui.mici.widgets.info import InfoLayoutMici
from openpilot.selfdrive.ui.mici.widgets.qr import QR
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import multilang, tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.scroller import NavScroller

ECUS_PER_CARD = 2
MAX_ECU_LINE_CHARS = 20


def _format_ecu_line(ecu: EcuInfo) -> str:
  prefix = f"{ecu.ecu} (B{ecu.bus}): "
  fw = ecu.fw_version
  max_fw = max(MAX_ECU_LINE_CHARS - len(prefix), 8)
  if len(fw) > max_fw:
    fw = fw[:max_fw - 3] + "..."
  return f"{prefix}{fw}"


class VehicleDiagnosticsMici(NavScroller):
  """Compact comma four Vehicle Diagnostics view built on NavScroller and InfoLayoutMici."""

  def __init__(self, on_alert_dismissed: Callable[[], None] | None = None):
    super().__init__()
    self._params = Params()
    self._on_alert_dismissed = on_alert_dismissed
    self._snapshot: VehicleDiagnosticsSnapshot = collect_vehicle_diagnostics(ui_state, self._params)
    self._language: str = multilang.language
    self._registered_widgets: set[Widget] = set()

    self._phone_icon = gui_app.texture("icons_mici/settings/device/phone.png", 85, 64)
    self._vehicle_card = InfoLayoutMici("", "", "", "", width=380)
    self._hardware_card = InfoLayoutMici("", "", "", "", width=380)
    self._device_card = InfoLayoutMici("", "", "", "", width=380)
    self._ecu_cards: list[GreyBigButton] = []
    self._qr_widget = QR(self._snapshot.support_url)
    self._qr_url: str = self._snapshot.support_url
    self._support_card = GreyBigButton(
      tr("comma support"),
      tr("scan QR code for\ncomma support"),
      self._phone_icon,
    )
    self._cached_dismiss_btn: BigPillButton | None = None
    self._dismiss_btn: BigPillButton | None = None

    self._apply_snapshot(self._snapshot, self._language)

  def _update_state(self) -> None:
    super()._update_state()
    snap = collect_vehicle_diagnostics(ui_state, self._params)
    lang = multilang.language
    if snap == self._snapshot and lang == self._language:
      return
    self._apply_snapshot(snap, lang)

  def _get_ecu_card_specs(self, snap: VehicleDiagnosticsSnapshot) -> list[tuple[str, str]]:
    if not snap.ecus:
      empty_text = (
        tr("waiting for first\nvehicle connection")
        if snap.status == RecognitionStatus.WAITING
        else tr("no ECU firmware\nresponses recorded")
      )
      return [(tr("detected ECUs (0)"), empty_text)]

    specs: list[tuple[str, str]] = []
    total = len(snap.ecus)
    for idx in range(0, total, ECUS_PER_CARD):
      chunk = snap.ecus[idx:idx + ECUS_PER_CARD]
      title = (
        tr("detected ECUs ({})").format(total)
        if total <= ECUS_PER_CARD
        else tr("ECUs {}-{} of {}").format(idx + 1, idx + len(chunk), total)
      )
      body = "\n".join(_format_ecu_line(ecu) for ecu in chunk)
      specs.append((title, body))
    return specs

  def _sync_scroller_items(self, widgets: list[Widget]) -> None:
    if self._scroller.items == widgets:
      return
    self._scroller.items.clear()
    for widget in widgets:
      if widget in self._registered_widgets:
        self._scroller.items.append(widget)
      else:
        self._scroller.add_widget(widget)
        self._registered_widgets.add(widget)

  def _apply_snapshot(self, snap: VehicleDiagnosticsSnapshot, lang: str) -> None:
    self._snapshot = snap
    self._language = lang

    if snap.status == RecognitionStatus.RECOGNIZED:
      status_label = tr("recognized")
      model_label = snap.car_fingerprint or snap.brand or tr("recognized")
    elif snap.status == RecognitionStatus.UNRECOGNIZED:
      status_label = tr("unrecognized")
      model_label = tr("dashcam mode")
    else:
      status_label = tr("waiting for vehicle")
      model_label = tr("not connected yet")

    self._vehicle_card.title1.set_text(tr("vehicle"))
    self._vehicle_card.subtext1.set_text(status_label)
    self._vehicle_card.title2.set_text(tr("model"))
    self._vehicle_card.subtext2.set_text(model_label)

    ignition_label = tr("ignition on") if snap.ignition_on else tr("ignition off")
    self._hardware_card.title1.set_text(tr("harness"))
    self._hardware_card.subtext1.set_text(f"{snap.harness_status}, {ignition_label}")
    self._hardware_card.title2.set_text(tr("panda"))
    self._hardware_card.subtext2.set_text(snap.panda_type)

    dongle_label = snap.dongle_id or tr("N/A")
    branch_label = snap.branch or tr("N/A")
    self._device_card.title1.set_text(tr("device ID"))
    self._device_card.subtext1.set_text(f"{dongle_label} • {tr('branch')}: {branch_label}")
    self._device_card.title2.set_text(tr("last route"))
    self._device_card.subtext2.set_text(snap.last_route or tr("N/A"))

    ecu_specs = self._get_ecu_card_specs(snap)
    while len(self._ecu_cards) < len(ecu_specs):
      self._ecu_cards.append(GreyBigButton("", ""))
    active_ecu_cards = self._ecu_cards[:len(ecu_specs)]
    for card, (title, body) in zip(active_ecu_cards, ecu_specs, strict=True):
      card.set_text(title)
      card.set_value(body)

    if snap.support_url != self._qr_url:
      self._qr_url = snap.support_url
      self._qr_widget.set_url(snap.support_url)

    self._support_card.set_text(tr("comma support"))
    self._support_card.set_value(tr("scan QR code for\ncomma support"))

    widgets: list[Widget] = [
      self._vehicle_card,
      self._hardware_card,
      self._device_card,
      *active_ecu_cards,
      self._qr_widget,
      self._support_card,
    ]

    if snap.unrecognized_alert_active:
      if self._cached_dismiss_btn is None:
        self._cached_dismiss_btn = BigPillButton(tr("dismiss alert"))
        self._cached_dismiss_btn.set_enabled(lambda: ui_state.is_offroad())
        self._cached_dismiss_btn.set_click_callback(self._on_dismiss_alert)
      else:
        self._cached_dismiss_btn.set_text(tr("dismiss alert"))
      self._dismiss_btn = self._cached_dismiss_btn
      widgets.append(self._dismiss_btn)
    else:
      self._dismiss_btn = None

    self._sync_scroller_items(widgets)

  def _on_dismiss_alert(self) -> None:
    if dismiss_car_unrecognized_alert(self._params, ui_state.is_offroad()):
      if self._on_alert_dismissed is not None:
        self._on_alert_dismissed()
      self.dismiss()
