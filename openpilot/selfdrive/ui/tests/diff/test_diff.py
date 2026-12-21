import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openpilot.selfdrive.ui.tests.diff import diff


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
