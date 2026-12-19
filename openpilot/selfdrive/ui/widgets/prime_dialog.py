from openpilot.common.params import Params
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.widgets.qr_code_dialog import QrCodeDialog
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr


class PrimeDialog(QrCodeDialog):
  """Dialog displaying a QR code for comma prime trial, upgrade, or management."""

  def __init__(self):
    super().__init__()
    self._params = Params()
    self._qr_generated = False

  def _get_prime_url(self) -> str:
    if dongle_id := self._params.get("DongleId"):
      return f"https://connect.comma.ai/{dongle_id}/prime"
    return "https://connect.comma.ai"

  def _get_qr_url(self) -> str:
    return self._get_prime_url()

  def _ensure_qr_code(self) -> None:
    if not self._qr_generated:
      self._generate_qr_code()
      self._qr_generated = True

  def _get_dialog_copy(self) -> tuple[str, list[str]]:
    if ui_state.prime_state.is_prime():
      return (
        tr("Manage your comma prime"),
        [
          tr("Scan the QR code on the right with your phone"),
          tr("Open your device's prime settings on connect.comma.ai"),
          tr("Manage your subscription, billing, and commacare"),
        ],
      )
    if ui_state.prime_state.can_claim_prime_trial():
      return (
        tr("Try comma prime free for 30 days"),
        [
          tr("Scan the QR code on the right to claim your 30-day free trial"),
          tr("Includes 24/7 LTE connectivity, 1 year of drive storage, and remote access"),
          tr("Also includes commacare extended device warranty"),
        ],
      )
    return (
      tr("Upgrade to comma prime"),
      [
        tr("Scan the QR code on the right to upgrade on connect.comma.ai"),
        tr("Includes 24/7 LTE connectivity, 1 year of drive storage, and remote access"),
        tr("Also includes commacare extended device warranty"),
      ],
    )

  def _update_state(self):
    if not ui_state.prime_state.is_paired():
      gui_app.pop_widget()


if __name__ == "__main__":
  gui_app.init_window("comma prime")
  prime_dialog = PrimeDialog()
  gui_app.push_widget(prime_dialog)
  try:
    for _ in gui_app.render():
      pass
  finally:
    del prime_dialog
