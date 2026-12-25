import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

from openpilot.selfdrive.ui.tests.diff import diff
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


class TestDiffFfmpegHardening(unittest.TestCase):
  def setUp(self) -> None:
    self._tmpdir = tempfile.TemporaryDirectory()
    self.tmp = Path(self._tmpdir.name)
    self.video1 = self.tmp / "master.mp4"
    self.video2 = self.tmp / "proposed.mp4"
    self.video1.write_bytes(b"mp4-1")
    self.video2.write_bytes(b"mp4-2")

  def tearDown(self) -> None:
    self._tmpdir.cleanup()

  def test_extract_framehashes_restricts_protocol_and_format(self) -> None:
    completed = subprocess.CompletedProcess(
      args=['ffmpeg'],
      returncode=0,
      stdout="#header\n0, 0, 0, 1, 100, deadbeef\n0, 1, 1, 1, 100, cafebabe\n",
      stderr="",
    )
    with mock.patch.object(diff.subprocess, "run", return_value=completed) as mock_run:
      hashes = diff.extract_framehashes(self.video1)

    self.assertEqual(hashes, ["deadbeef", "cafebabe"])
    mock_run.assert_called_once()
    cmd = mock_run.call_args.args[0]
    input_indices = [i for i, arg in enumerate(cmd) if arg == '-i']
    self.assertEqual(len(input_indices), 1)
    idx = input_indices[0]
    self.assertEqual(cmd[idx - 4:idx], ['-protocol_whitelist', 'file', '-f', 'mp4'])
    self.assertEqual(cmd[idx + 1], self.video1)

  def test_create_diff_video_restricts_protocol_and_format_for_both_inputs(self) -> None:
    output = self.tmp / "diff.mp4"
    with mock.patch.object(diff.subprocess, "run") as mock_run:
      diff.create_diff_video(self.video1, self.video2, output)

    mock_run.assert_called_once()
    cmd = mock_run.call_args.args[0]
    input_indices = [i for i, arg in enumerate(cmd) if arg == '-i']
    self.assertEqual(len(input_indices), 2)
    for idx, expected_video in zip(input_indices, (self.video1, self.video2), strict=True):
      self.assertEqual(cmd[idx - 4:idx], ['-protocol_whitelist', 'file', '-f', 'mp4'])
      self.assertEqual(cmd[idx + 1], expected_video)

  def test_extract_framehashes_rejects_symlink(self) -> None:
    symlink_video = self.tmp / "link.mp4"
    symlink_video.symlink_to(self.video1)
    with mock.patch.object(diff.subprocess, "run") as mock_run:
      with self.assertRaisesRegex(ValueError, "symlink"):
        diff.extract_framehashes(symlink_video)
    mock_run.assert_not_called()

  def test_create_diff_video_rejects_symlink(self) -> None:
    symlink_video = self.tmp / "link.mp4"
    symlink_video.symlink_to(self.video2)
    output = self.tmp / "diff.mp4"
    with mock.patch.object(diff.subprocess, "run") as mock_run:
      with self.assertRaisesRegex(ValueError, "symlink"):
        diff.create_diff_video(self.video1, symlink_video, output)
    mock_run.assert_not_called()

  def test_extract_framehashes_rejects_non_mp4_extension(self) -> None:
    non_mp4 = self.tmp / "playlist.m3u8"
    non_mp4.write_text("#EXTM3U\n")
    with mock.patch.object(diff.subprocess, "run") as mock_run:
      with self.assertRaisesRegex(ValueError, r"\.mp4"):
        diff.extract_framehashes(non_mp4)
    mock_run.assert_not_called()

  def test_create_diff_video_rejects_non_mp4_extension(self) -> None:
    non_mp4 = self.tmp / "not_a_video.txt"
    non_mp4.write_text("hello")
    output = self.tmp / "diff.mp4"
    with mock.patch.object(diff.subprocess, "run") as mock_run:
      with self.assertRaisesRegex(ValueError, r"\.mp4"):
        diff.create_diff_video(non_mp4, self.video2, output)
    mock_run.assert_not_called()

  def test_validate_video_path_rejects_missing_and_directory(self) -> None:
    missing = self.tmp / "missing.mp4"
    with self.assertRaisesRegex(ValueError, "not found"):
      diff.validate_video_path(missing)

    dir_mp4 = self.tmp / "dir.mp4"
    dir_mp4.mkdir()
    with self.assertRaisesRegex(ValueError, "regular file"):
      diff.validate_video_path(dir_mp4)

  def test_main_rejects_symlink_and_non_mp4(self) -> None:
    symlink_video = self.tmp / "link.mp4"
    symlink_video.symlink_to(self.video1)
    non_mp4 = self.tmp / "bad.mkv"
    non_mp4.write_bytes(b"data")

    for bad_input in (symlink_video, non_mp4):
      with mock.patch.object(sys, "argv", ["diff.py", str(self.video1), str(bad_input), "--no-open"]):
        with self.assertRaises(SystemExit) as ctx:
          diff.main()
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
  unittest.main()
