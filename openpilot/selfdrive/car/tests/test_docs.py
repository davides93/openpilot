import re

from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.car.docs import CARS_MD_TEMPLATE, STAR_ALT_TEXT, _star_icon, generate_cars_md
from opendbc.car.docs import get_all_car_docs
from opendbc.car.docs_definitions import Star


class TestCarDocs(OpenpilotTestCase):
  @classmethod
  def setup_class(cls):
    cls.all_cars = get_all_car_docs()

  def test_generator(self):
    generated = generate_cars_md(self.all_cars, CARS_MD_TEMPLATE)

    assert 'href="##"' not in generated
    assert '(##)' not in generated
    assert '![star](' not in generated
    assert '|Hardware Needed|' in generated

    img_tags = re.findall(r'<img\b[^>]*>', generated)
    assert img_tags, "Expected YouTube <img> tags in generated CARS.md"
    for tag in img_tags:
      alt_match = re.search(r'\balt="([^"]+)"', tag)
      assert alt_match is not None, f"Missing alt attribute on <img>: {tag}"
      alt_text = alt_match.group(1).strip()
      assert alt_text, f"Empty alt attribute on <img>: {tag}"
      if 'icon-youtube.svg' in tag:
        assert alt_text.endswith((' Video', ' Setup Video')), f"Unexpected video alt text: {alt_text}"

    md_imgs = re.findall(r'!\[([^\]]*)\]\(([^)]+)\)', generated)
    assert md_imgs, "Expected star rating Markdown images in generated CARS.md"
    for alt_text, src in md_imgs:
      assert alt_text.strip(), f"Empty alt text on Markdown image: {src}"
      if src == 'assets/icon-star-full.svg':
        assert alt_text == STAR_ALT_TEXT[Star.FULL]
      elif src == 'assets/icon-star-half.svg':
        assert alt_text == STAR_ALT_TEXT[Star.HALF]
      elif src == 'assets/icon-star-empty.svg':
        assert alt_text == STAR_ALT_TEXT[Star.EMPTY]

    for star, expected_alt in STAR_ALT_TEXT.items():
      assert _star_icon(star).format(star.value) == f'![{expected_alt}](assets/icon-star-{star.value}.svg)'

