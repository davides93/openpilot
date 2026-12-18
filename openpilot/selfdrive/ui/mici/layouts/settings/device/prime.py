import raylib_nb as rl
import time

from openpilot.common.params import Params
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, GreyBigButton
from openpilot.selfdrive.ui.mici.widgets.info import InfoLayoutMici
from openpilot.selfdrive.ui.mici.widgets.qr import QR
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets.scroller import NavScroller


class PairingInfoLayout(InfoLayoutMici):
  def __init__(self):
    super().__init__(tr("account"), "", tr("status"), "")
    self._commacare_badge = gui_app.texture("icons_mici/settings/device/commacare.png", 27, 32)
    self._provider_icons = {provider: gui_app.texture(f"icons_mici/settings/device/{provider}.png", 32, 32)
                           for provider in ("github", "google", "apple")}
    self._provider_icon: rl.Texture | None = None
    self._show_commacare = False

  def _update_state(self):
    super()._update_state()
    self.subtext1.set_text(ui_state.prime_state.get_pairing_account())
    self.subtext2.set_text(self._get_prime_status())
    self._provider_icon = self._provider_icons.get(ui_state.prime_state.get_pairing_provider())
    self._show_commacare = ui_state.prime_state.has_commacare()

  @staticmethod
  def _get_prime_status() -> str:
    if ui_state.prime_state.is_prime():
      return "prime" if ui_state.prime_state.is_full_prime() else "prime lite"
    return tr("not subscribed")

  def _layout(self):
    super()._layout()
    provider_offset = self._provider_icon.width + 14 if self._provider_icon else 0
    commacare_offset = self._commacare_badge.width + 14 if self._show_commacare else 0
    self.subtext1.set_position(self.subtext1.rect.x + provider_offset, self.subtext1.rect.y)
    self.subtext1.set_max_width(int(self._rect.width - provider_offset - (40 if self._provider_icon else 20)))
    self.subtext2.set_position(self.subtext2.rect.x + commacare_offset, self.subtext2.rect.y)
    self.subtext2.set_max_width(int(self._rect.width - commacare_offset - (40 if self._show_commacare else 20)))

  def _render(self, rect: rl.Rectangle):
    super()._render(rect)

    if self._provider_icon:
      icon_pos = rl.Vector2(self._rect.x + 20, self.subtext1.rect.y + (self.subtext1.rect.height - self._provider_icon.height) / 2)
      rl.draw_texture_v(self._provider_icon, icon_pos, self._subheader_color)
    if self._show_commacare:
      icon_pos = rl.Vector2(self._rect.x + 20, self.subtext2.rect.y + (self.subtext2.rect.height - self._commacare_badge.height) / 2 + 4)
      rl.draw_texture_v(self._commacare_badge, icon_pos, rl.WHITE)


class PrimeManagementScroller(NavScroller):
  """Prime subscription management and upgrade information."""

  def __init__(self):
    super().__init__()
    self._params = Params()
    self._is_prime = ui_state.prime_state.is_prime()
    self._can_claim_trial = ui_state.prime_state.can_claim_prime_trial()

    self._prime_icon = gui_app.texture("icons_mici/settings/device/green_cell.png", 64, 64)
    self._phone_icon = gui_app.texture("icons_mici/settings/device/phone.png", 85, 64)
    self._prime_qr = QR(self._get_prime_url())
    self._upgrade_card = GreyBigButton(
      tr("try prime for\n30 days") if self._can_claim_trial else tr("upgrade to prime"),
      tr("scan to claim trial") if self._can_claim_trial else tr("scan to manage\nprime status"),
      self._prime_icon,
    )
    self._prime_adverts = [
      self._upgrade_card,
      GreyBigButton("", tr("prime adds 24/7 LTE to device and 1 year of cloud storage in connect."),),
      GreyBigButton("", tr("prime lets you view live video and GPS location remotely in connect."),),
      GreyBigButton("", tr("prime also includes commacare extended device warranty."),),
    ]
    self._prime_management = [
      GreyBigButton(
        tr("manage prime"),
        tr("scan to open\ndevice prime settings"),
        self._phone_icon,
      ),
    ]
    self._scroller.add_widgets([self._prime_qr, *self._prime_management, *self._prime_adverts])
    self._apply_mode_visibility()

  def _apply_mode_visibility(self) -> None:
    for widget in self._prime_management:
      widget.set_visible(self._is_prime)
    for widget in self._prime_adverts:
      widget.set_visible(not self._is_prime)

  def _sync_prime_state(self) -> None:
    can_claim_trial = ui_state.prime_state.can_claim_prime_trial()
    if can_claim_trial != self._can_claim_trial:
      self._can_claim_trial = can_claim_trial
      self._upgrade_card.set_text(tr("try prime for\n30 days") if can_claim_trial else tr("upgrade to prime"))
      self._upgrade_card.set_value(tr("scan to claim trial") if can_claim_trial else tr("scan to manage\nprime status"))

    is_prime = ui_state.prime_state.is_prime()
    if is_prime != self._is_prime:
      self._is_prime = is_prime
      self._apply_mode_visibility()
      self._scroller.scroll_panel.set_offset(0.0)

  def _get_prime_url(self) -> str:
    if dongle_id := self._params.get("DongleId"):
      return f"https://connect.comma.ai/{dongle_id}/prime"
    return "https://connect.comma.ai"

  def _update_state(self):
    super()._update_state()
    if not ui_state.prime_state.is_paired():
      self.dismiss()
      return
    self._sync_prime_state()


class PrimeScroller(NavScroller):
  """Pairing flow or paired account information with access to prime management."""

  QR_REFRESH_INTERVAL = 300  # 5 minutes in seconds

  def __init__(self):
    super().__init__()
    self._is_paired = ui_state.prime_state.is_paired()
    self._last_pairing_qr_generation = float("-inf")
    self._qr: QR | None = None

    self._manage_icon = gui_app.texture("icons_mici/settings/comma_icon.png", 33, 60)
    self._pairing_info = PairingInfoLayout()
    self._manage_prime = BigButton(self._get_manage_prime_title(), icon=self._manage_icon)
    self._manage_prime.set_click_callback(lambda: gui_app.push_widget(PrimeManagementScroller()))
    self._paired_widgets = [self._pairing_info, self._manage_prime]
    self._pairing_widgets: list[QR | GreyBigButton] = []

    if self._is_paired:
      self._scroller.add_widgets(self._paired_widgets)
    else:
      self._qr = QR(ui_state.prime_state.get_pairing_url())
      self._last_pairing_qr_generation = time.monotonic()
      self._pairing_widgets = [
        self._qr,
        GreyBigButton(tr("finish setup"), tr("scan QR code or visit connect.comma.ai"),
                      gui_app.texture("icons_mici/settings/device/green_settings.png", 64, 64)),
        GreyBigButton("", tr("connect lets you review recent driving footage and bookmark events.")),
      ]
      for widget in self._paired_widgets:
        widget.set_visible(False)
      self._scroller.scroll_indicator_start_after = self._qr
      self._scroller.add_widgets([*self._paired_widgets, *self._pairing_widgets])

  @staticmethod
  def _get_manage_prime_title() -> str:
    if ui_state.prime_state.is_prime():
      return tr("manage prime")
    return tr("claim\nprime trial") if ui_state.prime_state.can_claim_prime_trial() else tr("upgrade\nto prime")

  def _transition_to_paired(self) -> None:
    self._is_paired = True
    for widget in self._pairing_widgets:
      widget.set_visible(False)
    for widget in self._paired_widgets:
      widget.set_visible(True)
    self._scroller.scroll_indicator_start_after = None
    self._scroller.scroll_panel.set_offset(0.0)

  def _update_layout_rects(self):
    super()._update_layout_rects()
    if not self._is_paired and self._qr is not None:
      self._qr.set_rect(rl.Rectangle(self._qr.rect.x, self._qr.rect.y, self._rect.height, self._rect.height))

  def _render(self, rect: rl.Rectangle):
    if not self._is_paired and self._qr is not None:
      current_time = time.monotonic()
      if current_time - self._last_pairing_qr_generation >= self.QR_REFRESH_INTERVAL:
        self._qr._url = ui_state.prime_state.get_pairing_url()
        if self._qr._texture and self._qr._texture.id != 0:
          rl.unload_texture(self._qr._texture)
        self._qr._texture = self._qr._generate_qr_code()
        self._last_pairing_qr_generation = current_time
    super()._render(rect)

  def _update_state(self):
    super()._update_state()
    title = self._get_manage_prime_title()
    if title != self._manage_prime.text:
      self._manage_prime.set_text(title)

    is_paired = ui_state.prime_state.is_paired()
    if not self._is_paired and is_paired:
      self._transition_to_paired()
    elif self._is_paired and not is_paired and gui_app.get_active_widget() is self:
      self.dismiss()


if __name__ == "__main__":
  gui_app.init_window("pairing device")
  pairing = PrimeScroller()
  gui_app.push_widget(pairing)
  try:
    for _ in gui_app.render():
      pass
  finally:
    del pairing
