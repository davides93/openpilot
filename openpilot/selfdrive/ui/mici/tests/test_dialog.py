import re

from openpilot.common.parameterized import parameterized
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.ui.mici.widgets.button import GreyBigButton
from openpilot.selfdrive.ui.mici.widgets.dialog import SettingDescriptionDialog
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import multilang, tr


CALIBRATION_DESC = (
  "Mount the device within 4° left or right and 5° up or 9° down. "
  + "openpilot calibrates continuously; resetting is rarely needed. Resetting clears learned calibration."
)
LONGITUDINAL_DESC = (
  "Use alpha openpilot longitudinal control instead of stock ACC. "
  + "This may disable Automatic Emergency Braking (AEB)."
)


class TestSettingDescriptionDialog(OpenpilotTestCase):
  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    gui_app.init_window("test-dialog")

  @classmethod
  def tearDownClass(cls):
    gui_app.close()
    super().tearDownClass()

  def tearDown(self):
    multilang.change_language("en")
    super().tearDown()

  @parameterized.expand([
    ("en", CALIBRATION_DESC),
    ("ja", CALIBRATION_DESC),
    ("zh-CHS", CALIBRATION_DESC),
    ("zh-CHT", CALIBRATION_DESC),
    ("th", CALIBRATION_DESC),
    ("ja_longitudinal", "ja", LONGITUDINAL_DESC),
    ("zh_longitudinal", "zh-CHS", LONGITUDINAL_DESC),
    ("th_longitudinal", "th", LONGITUDINAL_DESC),
  ])
  def test_pagination_fits_within_card_height(self, *args):
    if len(args) == 2:
      lang, source_description = args
    else:
      _, lang, source_description = args

    multilang.change_language(lang)
    title = tr("reset calibration")
    description = tr(source_description)

    dialog = SettingDescriptionDialog(title, description)
    cards = [card for card in dialog._scroller._items if isinstance(card, GreyBigButton)]
    assert len(cards) == len(dialog._scroller._items)

    assert len(cards) >= 2, f"{lang}: expected at least 2 cards, got {len(cards)}"
    assert cards[0]._sub_label.text == tr("scroll for details")

    rendered_parts = []
    for idx, card in enumerate(cards[1:], start=1):
      max_width = card._subtitle_width_hint()
      max_height = card.rect.height - 2 * card.LABEL_VERTICAL_PADDING
      content_height = card._sub_label.get_content_height(max_width)
      assert content_height <= max_height, (
        f"{lang} card {idx} overflows vertical budget: {content_height:.1f} > {max_height:.1f} "
        + f"(text={card._sub_label.text!r})"
      )
      rendered_parts.append(card._sub_label.text)

    expected_chars = re.sub(r"\s+", "", description)
    rendered_chars = re.sub(r"\s+", "", "".join(rendered_parts))
    assert rendered_chars == expected_chars, f"{lang}: paginated text does not preserve description content"

  def test_explicit_newlines_preserve_authored_cards_and_fit(self):
    multilang.change_language("ja")
    description = "\n".join([
      tr("Mount the device within 4° left or right and 5° up or 9° down. openpilot calibrates continuously; resetting is rarely needed. Resetting clears learned calibration."),  # noqa: E501
      tr("Read more at docs.comma.ai/limitations."),
    ])
    dialog = SettingDescriptionDialog(tr("reset calibration"), description)
    cards = [card for card in dialog._scroller._items if isinstance(card, GreyBigButton)]
    assert len(cards) == len(dialog._scroller._items)

    assert len(cards) >= 3
    for idx, card in enumerate(cards[1:], start=1):
      max_width = card._subtitle_width_hint()
      max_height = card.rect.height - 2 * card.LABEL_VERTICAL_PADDING
      content_height = card._sub_label.get_content_height(max_width)
      assert content_height <= max_height, f"card {idx} overflows: {content_height:.1f} > {max_height:.1f}"
