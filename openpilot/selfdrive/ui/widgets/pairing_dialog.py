import time

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.widgets.qr_code_dialog import QrCodeDialog
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr


class PairingDialog(QrCodeDialog):
  """Dialog for device pairing with QR code."""

  QR_REFRESH_INTERVAL = 300  # 5 minutes in seconds

  def __init__(self):
    super().__init__()
    self.last_qr_generation = float('-inf')

  def _get_qr_url(self) -> str:
    return ui_state.prime_state.get_pairing_url()

  def _check_qr_refresh(self) -> None:
    current_time = time.monotonic()
    if current_time - self.last_qr_generation >= self.QR_REFRESH_INTERVAL:
      self._generate_qr_code()
      self.last_qr_generation = current_time

  def _ensure_qr_code(self) -> None:
    self._check_qr_refresh()

  def _get_dialog_copy(self) -> tuple[str, list[str]]:
    return (
      tr("Pair your device to your comma account"),
      [
        tr("Go to https://connect.comma.ai on your phone"),
        tr("Click \"add new device\" and scan the QR code on the right"),
        tr("Bookmark connect.comma.ai to your home screen to use it like an app"),
      ],
    )

  def _update_state(self):
    if ui_state.prime_state.is_paired():
      gui_app.pop_widget()


if __name__ == "__main__":
  gui_app.init_window("pairing device")
  pairing = PairingDialog()
  gui_app.push_widget(pairing)
  try:
    for _ in gui_app.render():
      pass
  finally:
    del pairing
