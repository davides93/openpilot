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
from openpilot.system.ui.lib.multilang import tr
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
    self._dismiss_btn: BigPillButton | None = None

    self._build_cards(self._snapshot)

  def _build_cards(self, snap: VehicleDiagnosticsSnapshot) -> None:
    if snap.status == RecognitionStatus.RECOGNIZED:
      status_label = tr("recognized")
      model_label = snap.car_fingerprint or snap.brand or tr("recognized")
    elif snap.status == RecognitionStatus.UNRECOGNIZED:
      status_label = tr("unrecognized")
      model_label = tr("dashcam mode")
    else:
      status_label = tr("waiting for vehicle")
      model_label = tr("not connected yet")

    vehicle_card = InfoLayoutMici(tr("vehicle"), status_label, tr("model"), model_label, width=380)

    ignition_label = tr("ignition on") if snap.ignition_on else tr("ignition off")
    hardware_card = InfoLayoutMici(
      tr("harness"),
      f"{snap.harness_status}, {ignition_label}",
      tr("panda"),
      snap.panda_type,
      width=380,
    )

    device_card = InfoLayoutMici(
      tr("device ID"),
      snap.dongle_id or tr("N/A"),
      tr("last route"),
      snap.last_route or tr("N/A"),
      width=380,
    )

    widgets = [vehicle_card, hardware_card, device_card]

    if not snap.ecus:
      empty_text = (
        tr("waiting for first\nvehicle connection")
        if snap.status == RecognitionStatus.WAITING
        else tr("no ECU firmware\nresponses recorded")
      )
      widgets.append(GreyBigButton(tr("detected ECUs (0)"), empty_text))
    else:
      total = len(snap.ecus)
      for idx in range(0, total, ECUS_PER_CARD):
        chunk = snap.ecus[idx:idx + ECUS_PER_CARD]
        title = (
          tr("detected ECUs ({})").format(total)
          if total <= ECUS_PER_CARD
          else tr("ECUs {}-{} of {}").format(idx + 1, idx + len(chunk), total)
        )
        body = "\n".join(_format_ecu_line(ecu) for ecu in chunk)
        widgets.append(GreyBigButton(title, body))

    qr_widget = QR(snap.support_url)
    support_card = GreyBigButton(
      tr("comma support"),
      tr("scan QR code for\ncomma support"),
      gui_app.texture("icons_mici/settings/device/phone.png", 85, 64),
    )
    widgets.extend([qr_widget, support_card])

    if snap.unrecognized_alert_active:
      self._dismiss_btn = BigPillButton(tr("dismiss alert"))
      self._dismiss_btn.set_enabled(lambda: ui_state.is_offroad())
      self._dismiss_btn.set_click_callback(self._on_dismiss_alert)
      widgets.append(self._dismiss_btn)

    self._scroller.add_widgets(widgets)

  def _on_dismiss_alert(self) -> None:
    if dismiss_car_unrecognized_alert(self._params, ui_state.is_offroad()):
      if self._on_alert_dismissed is not None:
        self._on_alert_dismissed()
      self.dismiss()
