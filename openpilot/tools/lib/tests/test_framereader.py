import base64
import gc
import os
import pickle
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zlib

import numpy as np

from openpilot.common.parameterized import parameterized
from openpilot.tools.lib.exceptions import DataUnreadableError
from openpilot.tools.lib.filereader import FileReader
import openpilot.tools.lib.framereader as framereader_mod
from openpilot.tools.lib.framereader import (
  FfmpegDecoder,
  FrameIterator,
  FrameReader,
  MAX_FORWARD_SEEK,
  decompress_video_data,
  ffprobe,
  get_video_index,
)
import openpilot.tools.lib.vidindex as vidindex_mod


# 3-second (60 frames @ 20 fps, 20-frame GOP = 3 GOPs) 64x64 HEVC Annex-B testsrc bitstream
_HEVC_3GOP_ZLIB_B64 = """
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
zr2Ybql79AzNwWBtpJ+lw9F5KW7n1Ddf1ytxL7mYq+SC+ufs/Gcuv0xHacDySoPmDBOlwmmMxPLinnbr7nU/DLY5REaGDvhsptHa
3f0GsDer6r2mlJMjmfNvQ3mr0tybXHeS4EFM5Gl6ed035yEDahOnK9SQlM2SKa5Utm6czB/9yPWV39MLig6SRFhKTLqQMynsDt3J
zcKL/AHgAUcy6ZbK16a+pm7y/b7Eh80vDyP/A/8ghJAc3+br/k+Hl0WTSUjbK5ISTupUfnJvvvy8pAenN0ckZ3UElpLk7YRagx8F
LvXulIL4cT7bVxRezstJreWTDAnkveMbZqc1ad/dcCPmwcd75Mz/4BApfUtZa4he+aDrtu+soNq3t9jcGe8UNhXViEm2Y6QN8r1K
yOEd6wof//XdP0dRTWy+frPUvUyCxeDbhVVbRVLtuRLtP0XhYpsrE5pjXMVnFxhtin/rWtffT7IUEmJzqencc4WlNHfvo5+kfl+V
2t1/sEl3w9VjbnkuKjc1HygNd8+0ST2tSXJVkld4n3Dh27kcHySPJb9+zHWfX5Eew0yp/qVQzlwZUqde/UyqXfILiKF/C+2K1Fri
9w+qeOTtfwG6tqJK
"""


def _write_hevc_fixture(path: str, repeat_3gop: int) -> None:
  chunk = zlib.decompress(base64.b64decode(_HEVC_3GOP_ZLIB_B64))
  with open(path, "wb") as f:
    for _ in range(repeat_3gop):
      f.write(chunk)


def _baseline_decode_all(fn: str, index_data: dict, pix_fmt: str) -> list[np.ndarray]:
  dec = FfmpegDecoder(fn, index_data=index_data, pix_fmt=pix_fmt)
  frames: list[np.ndarray] = []
  fidx = 0
  while fidx < dec.frame_count:
    _, _, off_b, off_e = dec._gop_bounds(fidx)
    with FileReader(fn) as f:
      f.seek(int(off_b))
      raw = dec.prefix + f.read(int(off_e - off_b))
    gop_frames = decompress_video_data(raw, dec.w, dec.h, pix_fmt, hwaccel=dec.hwaccel, loglevel=dec.loglevel)
    for frm in gop_frames:
      frames.append(frm)
      fidx += 1
  return frames


def _open_fds_for_path(path: str) -> list[str]:
  fd_dir = "/proc/self/fd"
  if not os.path.isdir(fd_dir):
    return []
  real_target = os.path.realpath(path)
  matches = []
  for entry in os.listdir(fd_dir):
    try:
      link = os.path.realpath(os.path.join(fd_dir, entry))
    except OSError:
      continue
    if link == real_target:
      matches.append(entry)
  return matches


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg and ffprobe are required")
class TestFrameReader(unittest.TestCase):
  tmpdir: tempfile.TemporaryDirectory[str]
  short_hevc: str
  short_index: dict
  long_hevc: str
  long_index: dict

  @classmethod
  def setUpClass(cls) -> None:
    super().setUpClass()
    cls.tmpdir = tempfile.TemporaryDirectory()
    # 6 seconds @ 20 fps = 120 frames, 20-frame GOP = 6 GOPs
    cls.short_hevc = os.path.join(cls.tmpdir.name, "short_fcamera.hevc")
    _write_hevc_fixture(cls.short_hevc, repeat_3gop=2)
    cls.short_index = get_video_index(cls.short_hevc)

    # 60 seconds @ 20 fps = 1200 frames, 20-frame GOP = 60 GOPs
    cls.long_hevc = os.path.join(cls.tmpdir.name, "long_fcamera.hevc")
    _write_hevc_fixture(cls.long_hevc, repeat_3gop=20)
    cls.long_index = get_video_index(cls.long_hevc)

  @classmethod
  def tearDownClass(cls) -> None:
    cls.tmpdir.cleanup()
    super().tearDownClass()

  def test_get_video_index_opens_filereader_once(self) -> None:
    open_count = 0
    orig_open = framereader_mod.FileReader

    def counting_open(fn):
      nonlocal open_count
      open_count += 1
      return orig_open(fn)

    with (
      patch.object(framereader_mod, "FileReader", side_effect=counting_open),
      patch.object(vidindex_mod, "FileReader", side_effect=counting_open),
    ):
      idx = get_video_index(self.short_hevc)

    self.assertEqual(open_count, 1)
    frame_types, dat_len, prefix = vidindex_mod.hevc_index(self.short_hevc)
    expected_index = np.array(frame_types + [(0xFFFFFFFF, dat_len)], dtype=np.uint32)
    np.testing.assert_array_equal(idx["index"], expected_index)
    self.assertEqual(idx["global_prefix"], prefix)
    self.assertEqual(idx["probe"], ffprobe(self.short_hevc, "hevc"))

  def test_sequential_60s_segment_spawns_single_ffmpeg_and_filereader(self) -> None:
    orig_open = framereader_mod.FileReader
    orig_popen = subprocess.Popen
    orig_check_output = subprocess.check_output

    def run_and_count(fn_callback):
      open_count = 0
      popen_count = 0
      check_output_count = 0

      def counting_open(fn):
        nonlocal open_count
        open_count += 1
        return orig_open(fn)

      def counting_popen(*args, **kwargs):
        nonlocal popen_count
        popen_count += 1
        return orig_popen(*args, **kwargs)

      def counting_check_output(*args, **kwargs):
        nonlocal check_output_count
        check_output_count += 1
        return orig_check_output(*args, **kwargs)

      with (
        patch.object(framereader_mod, "FileReader", side_effect=counting_open),
        patch.object(subprocess, "Popen", side_effect=counting_popen),
        patch.object(subprocess, "check_output", side_effect=counting_check_output),
      ):
        fn_callback()
      return open_count, popen_count, check_output_count

    def decode_via_frame_reader():
      fr = FrameReader(self.long_hevc, index_data=self.long_index, pix_fmt="nv12")
      self.assertEqual(fr.frame_count, 1200)
      for i in range(fr.frame_count):
        frame = fr.get(i)
        self.assertEqual(frame.shape, (64 * 64 * 3 // 2,))
      fr.close()

    fr_opens, fr_popens, fr_check_outputs = run_and_count(decode_via_frame_reader)
    self.assertEqual(fr_opens, 1)
    self.assertEqual(fr_popens, 1)
    self.assertEqual(fr_check_outputs, 0)

    def decode_via_frame_iterator():
      frames = list(FrameIterator(self.long_hevc, index_data=self.long_index, pix_fmt="nv12"))
      self.assertEqual(len(frames), 1200)

    it_opens, it_popens, it_check_outputs = run_and_count(decode_via_frame_iterator)
    self.assertEqual(it_opens, 1)
    self.assertEqual(it_popens, 1)
    self.assertEqual(it_check_outputs, 0)

  @parameterized.expand(["rgb24", "nv12", "yuv420p"])
  def test_byte_for_byte_parity(self, pix_fmt: str) -> None:
    baseline = _baseline_decode_all(self.short_hevc, self.short_index, pix_fmt)
    self.assertEqual(len(baseline), 120)

    # Sequential FrameReader.get
    fr = FrameReader(self.short_hevc, index_data=self.short_index, pix_fmt=pix_fmt, cache_size=10)
    try:
      for i in range(len(baseline)):
        np.testing.assert_array_equal(fr.get(i), baseline[i])
    finally:
      fr.close()

    # Sequential FrameIterator
    seq_frames = list(FrameIterator(self.short_hevc, index_data=self.short_index, pix_fmt=pix_fmt))
    self.assertEqual(len(seq_frames), len(baseline))
    for i, frm in enumerate(seq_frames):
      np.testing.assert_array_equal(frm, baseline[i])

    # frame_skip > 1 (intra-GOP and multi-GOP skips)
    for skip in (3, 25):
      skipped = list(FrameIterator(self.short_hevc, index_data=self.short_index, pix_fmt=pix_fmt, frame_skip=skip))
      expected_idxs = list(range(0, len(baseline), skip))
      self.assertEqual(len(skipped), len(expected_idxs))
      for frm, idx in zip(skipped, expected_idxs, strict=True):
        np.testing.assert_array_equal(frm, baseline[idx])

    # Mid-segment start and end
    mid_frames = list(FrameIterator(self.short_hevc, index_data=self.short_index, pix_fmt=pix_fmt, start_fidx=15, end_fidx=55))
    self.assertEqual(len(mid_frames), 40)
    for frm, idx in zip(mid_frames, range(15, 55), strict=True):
      np.testing.assert_array_equal(frm, baseline[idx])

    mid_skipped = list(FrameIterator(self.short_hevc, index_data=self.short_index, pix_fmt=pix_fmt, start_fidx=15, end_fidx=55, frame_skip=4))
    expected_mid_idxs = list(range(15, 55, 4))
    self.assertEqual(len(mid_skipped), len(expected_mid_idxs))
    for frm, idx in zip(mid_skipped, expected_mid_idxs, strict=True):
      np.testing.assert_array_equal(frm, baseline[idx])

    # Random-seek access patterns (forward across GOPs, backward, large jump)
    fr_rand = FrameReader(self.short_hevc, index_data=self.short_index, pix_fmt=pix_fmt, cache_size=5)
    try:
      for target in [0, 19, 20, 45, 95, 12, 13, 88, 5, 99]:
        np.testing.assert_array_equal(fr_rand.get(target), baseline[target])
    finally:
      fr_rand.close()

  def test_random_seek_reset_thresholds(self) -> None:
    orig_popen = subprocess.Popen
    spawn_count = 0

    def counting_popen(*args, **kwargs):
      nonlocal spawn_count
      spawn_count += 1
      return orig_popen(*args, **kwargs)

    with patch.object(subprocess, "Popen", side_effect=counting_popen):
      fr = FrameReader(self.long_hevc, index_data=self.long_index, pix_fmt="nv12", cache_size=5)
      try:
        # Initial read + sequential crossing of GOP boundary (19 -> 20)
        fr.get(19)
        fr.get(20)
        self.assertEqual(spawn_count, 1)

        # Small forward seek across GOP boundary within MAX_FORWARD_SEEK
        small_target = 20 + min(30, MAX_FORWARD_SEEK)
        fr.get(small_target)
        self.assertEqual(spawn_count, 1)

        # Large forward jump across multiple GOPs (> MAX_FORWARD_SEEK) resets iterator
        large_target = small_target + MAX_FORWARD_SEEK + 40
        fr.get(large_target)
        self.assertEqual(spawn_count, 2)

        # Backward seek resets iterator
        fr.get(30)
        self.assertEqual(spawn_count, 3)
      finally:
        fr.close()

  def test_early_stop_cleanup_no_leaked_processes_or_fds(self) -> None:
    orig_popen = subprocess.Popen
    spawned: list[subprocess.Popen] = []

    def tracking_popen(*args, **kwargs):
      proc = orig_popen(*args, **kwargs)
      spawned.append(proc)
      return proc

    with patch.object(subprocess, "Popen", side_effect=tracking_popen):
      # 1. Explicit it.close()
      dec = FfmpegDecoder(self.long_hevc, index_data=self.long_index, pix_fmt="nv12")
      it = dec.get_iterator()
      next(it)
      it.close()
      self.assertEqual(len(spawned), 1)
      self.assertIsNotNone(spawned[-1].poll())
      self.assertEqual(_open_fds_for_path(self.long_hevc), [])

      # 2. break out of for-loop on FrameIterator
      for idx, _ in enumerate(FrameIterator(self.long_hevc, index_data=self.long_index, pix_fmt="nv12")):
        if idx == 3:
          break
      gc.collect()
      self.assertEqual(len(spawned), 2)
      self.assertIsNotNone(spawned[-1].poll())
      self.assertEqual(_open_fds_for_path(self.long_hevc), [])

      # 3. FrameIterator.close()
      fi = FrameIterator(self.long_hevc, index_data=self.long_index, pix_fmt="nv12")
      next(fi)
      fi.close()
      self.assertEqual(len(spawned), 3)
      self.assertIsNotNone(spawned[-1].poll())
      self.assertEqual(_open_fds_for_path(self.long_hevc), [])

      # 4. FrameReader fr.it = None
      fr = FrameReader(self.long_hevc, index_data=self.long_index, pix_fmt="nv12")
      fr.get(5)
      fr.it = None
      self.assertEqual(len(spawned), 4)
      self.assertIsNotNone(spawned[-1].poll())
      self.assertEqual(_open_fds_for_path(self.long_hevc), [])

  def test_pickle_framereader_after_clearing_iterator(self) -> None:
    fr = FrameReader(self.short_hevc, index_data=self.short_index, pix_fmt="nv12", cache_size=25)
    expected = [fr.get(i) for i in range(25)]
    fr.it = None

    data = pickle.dumps(fr)
    fr_loaded = pickle.loads(data)
    self.assertIsNone(fr_loaded.it)

    # Cached frames must return byte-for-byte without spawning ffmpeg
    with patch.object(subprocess, "Popen", side_effect=AssertionError("ffmpeg should not be spawned for cached frames")):
      for i in range(25):
        np.testing.assert_array_equal(fr_loaded.get(i), expected[i])

    # Uncached frames can still be decoded after unpickling
    baseline = _baseline_decode_all(self.short_hevc, self.short_index, "nv12")
    try:
      np.testing.assert_array_equal(fr_loaded.get(30), baseline[30])
    finally:
      fr_loaded.close()

  def test_error_handling_and_ffmpeg_options(self) -> None:
    empty_path = os.path.join(self.tmpdir.name, "empty.hevc")
    with open(empty_path, "wb"):
      pass
    with self.assertRaises(DataUnreadableError):
      get_video_index(empty_path)

    non_hevc_path = os.path.join(self.tmpdir.name, "video.bin")
    with open(non_hevc_path, "wb") as f:
      f.write(b"\x00\x00\x00\x01\x00\x00")
    with self.assertRaises(NotImplementedError):
      get_video_index(non_hevc_path)

    dec_bad_fmt = FfmpegDecoder(self.short_hevc, index_data=self.short_index, pix_fmt="bgr24")
    with self.assertRaises(NotImplementedError):
      dec_bad_fmt.get_iterator()

    # Empty range does not spawn ffmpeg or open FileReader
    dec = FfmpegDecoder(self.short_hevc, index_data=self.short_index, pix_fmt="nv12")
    with (
      patch.object(framereader_mod, "FileReader", side_effect=AssertionError("should not open FileReader")),
      patch.object(subprocess, "Popen", side_effect=AssertionError("should not spawn ffmpeg")),
    ):
      self.assertEqual(list(dec.get_iterator(start_fidx=10, end_fidx=10)), [])

    # Verify FFMPEG_THREADS, hwaccel, loglevel are forwarded to Popen
    captured_args: list[list[str]] = []
    orig_popen = subprocess.Popen

    def capture_popen(args, *pargs, **kwargs):
      captured_args.append(list(args))
      return orig_popen(args, *pargs, **kwargs)

    with (
      patch.dict(os.environ, {"FFMPEG_THREADS": "2"}),
      patch.object(subprocess, "Popen", side_effect=capture_popen),
    ):
      dec_opts = FfmpegDecoder(self.short_hevc, index_data=self.short_index, pix_fmt="rgb24", hwaccel="none", loglevel="error")
      it = dec_opts.get_iterator(start_fidx=0, end_fidx=2)
      frames = list(it)
      self.assertEqual(len(frames), 2)

    self.assertEqual(len(captured_args), 1)
    cmd = captured_args[0]
    self.assertEqual(cmd[cmd.index("-threads") + 1], "2")
    self.assertEqual(cmd[cmd.index("-hwaccel") + 1], "none")
    self.assertEqual(cmd[cmd.index("-v") + 1], "error")
