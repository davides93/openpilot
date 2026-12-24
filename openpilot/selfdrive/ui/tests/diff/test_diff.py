from html.parser import HTMLParser
from pathlib import Path
import unittest

from openpilot.selfdrive.ui.tests.diff.diff import generate_html_report


class _ToggleButtonParser(HTMLParser):
  def __init__(self) -> None:
    super().__init__()
    self.button_attrs: dict[str, str | None] | None = None
    self._in_toggle_button = False
    self.button_text = ""

  def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
    attr_map = dict(attrs)
    if tag == "button" and attr_map.get("id") == "togglePlayback":
      self.button_attrs = attr_map
      self._in_toggle_button = True

  def handle_endtag(self, tag: str) -> None:
    if tag == "button" and self._in_toggle_button:
      self._in_toggle_button = False

  def handle_data(self, data: str) -> None:
    if self._in_toggle_button:
      self.button_text += data


class TestDiffHtmlReport(unittest.TestCase):
  def test_toggle_playback_button_omits_aria_pressed(self) -> None:
    html = generate_html_report(
      videos=(Path("clip1.mp4"), Path("clip2.mp4")),
      basedir="assets",
      different_frames=[],
      frame_counts=(100, 100),
      diff_video_name="diff.mp4",
    )

    parser = _ToggleButtonParser()
    parser.feed(html)

    assert parser.button_attrs is not None
    assert parser.button_attrs.get("type") == "button"
    assert parser.button_attrs.get("id") == "togglePlayback"
    assert "aria-pressed" not in parser.button_attrs
    assert parser.button_text.strip() == "Play all videos"

    assert "aria-pressed" not in html
    assert "toggleBtn.textContent = isPlaying ? 'Pause all videos' : 'Play all videos';" in html

  def test_generate_html_report_substitutes_placeholders(self) -> None:
    html = generate_html_report(
      videos=(Path("/tmp/v1.mp4"), Path("/tmp/v2.mp4")),
      basedir="report",
      different_frames=[1, 4],
      frame_counts=(10, 12),
      diff_video_name="out.mp4",
    )

    assert "report/v1.mp4" in html
    assert "report/v2.mp4" in html
    assert "report/out.mp4" in html
    assert "Found 4 different frames out of 12 total" in html
    assert "Video 2 is longer by 2 frames." in html
    for token in ("$VIDEO1_SRC", "$VIDEO2_SRC", "$DIFF_SRC", "$RESULT_TEXT"):
      assert token not in html


if __name__ == "__main__":
  unittest.main()
