import hashlib
import io
import json
import lzma
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock, patch

import requests

from openpilot.common.hardware.comma import agnos
from openpilot.system.updated import updated


class _FakeDownloader:
  def __init__(self, data: bytes, chunk_size: int = 1024):
    self._stream = io.BytesIO(data)
    self._chunk_size = chunk_size
    self.sha256 = hashlib.sha256()

  def read(self, length: int) -> bytes:
    chunk = self._stream.read(min(length, self._chunk_size))
    self.sha256.update(chunk)
    return chunk


class TestAgnosProgressCallback(unittest.TestCase):
  def test_extract_compressed_image_reports_monotonic_percentage_and_allows_none(self):
    raw = b"a" * 4000
    digest = hashlib.sha256(raw).hexdigest()
    partition = {
      "name": "boot",
      "url": "https://example.invalid/boot.img.xz",
      "hash": digest,
      "hash_raw": digest,
      "size": len(raw),
      "sparse": False,
      "full_check": True,
    }

    with tempfile.TemporaryDirectory() as tmpdir:
      out_path = str(Path(tmpdir) / "boot_b")
      reported: list[int] = []

      with (
        patch.object(agnos, "get_partition_path", return_value=out_path),
        patch.object(agnos, "StreamingDecompressor", return_value=_FakeDownloader(raw, chunk_size=1000)),
        patch.object(agnos.os, "sync"),
      ):
        agnos.extract_compressed_image(1, partition, MagicMock(), progress_callback=reported.append)

      self.assertEqual(reported, [25, 50, 75, 100])

      # Optional callback=None keeps standalone calls working
      with (
        patch.object(agnos, "get_partition_path", return_value=out_path),
        patch.object(agnos, "StreamingDecompressor", return_value=_FakeDownloader(raw, chunk_size=1000)),
        patch.object(agnos.os, "sync"),
      ):
        agnos.extract_compressed_image(1, partition, MagicMock())

  def test_flash_agnos_update_weighted_monotonic_across_partitions_and_retries(self):
    manifest = [
      {"name": "boot", "size": 200, "full_check": True},
      {"name": "system", "size": 800, "full_check": False},
    ]

    with tempfile.TemporaryDirectory() as tmpdir:
      manifest_path = Path(tmpdir) / "agnos.json"
      manifest_path.write_text(json.dumps(manifest))

      system_attempts = {"count": 0}

      def fake_flash_partition(slot, partition, cloudlog, standalone=False, progress_callback=None):
        if partition["name"] == "boot":
          if progress_callback:
            progress_callback(50)
            progress_callback(100)
        else:
          system_attempts["count"] += 1
          if system_attempts["count"] == 1:
            if progress_callback:
              progress_callback(50)  # reaches 20 + 40 = 60%
            raise requests.exceptions.ConnectionError("transient network drop")
          if progress_callback:
            # Retry starts from 0% on system, must not regress overall progress below 60%
            progress_callback(0)
            progress_callback(25)
            progress_callback(75)
            progress_callback(100)

      reported: list[int] = []
      with (
        patch.object(agnos.subprocess, "run"),
        patch.object(agnos.time, "sleep"),
        patch.object(agnos, "flash_partition", side_effect=fake_flash_partition),
      ):
        agnos.flash_agnos_update(str(manifest_path), 1, MagicMock(), progress_callback=reported.append)

      self.assertEqual(reported[0], 0)
      self.assertEqual(reported[-1], 100)
      self.assertEqual(reported, sorted(set(reported)))
      self.assertEqual(reported, [0, 10, 20, 60, 80, 100])

  def test_flash_partition_reports_100_when_already_verified(self):
    partition = {"name": "boot", "size": 100, "full_check": True}
    reported: list[int] = []
    with patch.object(agnos, "verify_partition", return_value=True):
      agnos.flash_partition(1, partition, MagicMock(), progress_callback=reported.append)
    self.assertEqual(reported, [100])


class _FakeParams:
  def __init__(self):
    self.puts: list[tuple[str, Any, bool]] = []
    self.values: dict[str, Any] = {}

  def get(self, key: str, return_default: bool = False):
    return self.values.get(key)

  def put(self, key: str, val: Any, block: bool = False):
    self.puts.append((key, val, block))
    self.values[key] = val

  def put_bool(self, key: str, val: bool, block: bool = False):
    self.puts.append((key, bool(val), block))
    self.values[key] = bool(val)


class TestUpdatedLiveProgress(unittest.TestCase):
  def test_make_progress_callback_throttles_to_whole_number_changes(self):
    u = updated.Updater.__new__(updated.Updater)
    fake_params = _FakeParams()
    u.params = cast(Any, fake_params)

    cb = u._make_progress_callback()
    for pct in (0, 0, 12, 12, 64, 64, 100, 105, -5):
      cb(pct)

    state_writes = [val for key, val, _ in fake_params.puts if key == "UpdaterState"]
    self.assertEqual(state_writes, [
      "downloading... 0%",
      "downloading... 12%",
      "downloading... 64%",
      "downloading... 100%",
      "downloading... 0%",
    ])

  def test_run_with_progress_parses_git_fetch_output(self):
    fake_stdout = io.StringIO("".join([
      "remote: Counting objects: 100% (10/10), done.\n",
      "Receiving objects:  25% (25/100)\r",
      "Receiving objects: 100% (100/100), done.\n",
      "Resolving deltas:  50% (5/10)\r",
      "Resolving deltas: 100% (10/10), done.\n",
    ]))
    fake_proc = MagicMock()
    fake_proc.stdout = fake_stdout
    fake_proc.wait.return_value = 0

    reported: list[int] = []
    with patch.object(updated.subprocess, "Popen", return_value=fake_proc):
      output = updated.run_with_progress(["git", "fetch", "--progress"], progress_callback=reported.append)

    assert "Receiving objects" in output
    self.assertEqual(reported, [20, 80, 90, 100])

  def test_fetch_update_publishes_git_and_agnos_progress(self):
    u = updated.Updater.__new__(updated.Updater)
    fake_params = _FakeParams()
    u.params = cast(Any, fake_params)
    fake_params.values["UpdaterTargetBranch"] = "master"

    def fake_run_with_progress(cmd, cwd=None, progress_callback=None):
      if progress_callback:
        progress_callback(10)
        progress_callback(10)
        progress_callback(100)
      return "ok"

    def fake_handle_agnos_update(progress_callback=None):
      if progress_callback:
        progress_callback(0)
        progress_callback(50)
        progress_callback(50)
        progress_callback(100)

    def fake_run(cmd, cwd=None):
      if cmd[:2] == ["git", "ls-files"]:
        return ""
      return ""

    with (
      patch.object(updated, "set_consistent_flag"),
      patch.object(updated, "setup_git_options"),
      patch.object(updated, "run", side_effect=fake_run),
      patch.object(updated, "run_with_progress", side_effect=fake_run_with_progress),
      patch.object(updated, "AGNOS", True),
      patch.object(updated, "handle_agnos_update", side_effect=fake_handle_agnos_update),
      patch.object(updated, "finalize_update"),
    ):
      u.fetch_update()

    state_writes = [val for key, val, _ in fake_params.puts if key == "UpdaterState"]
    self.assertEqual(state_writes, [
      "downloading...",
      "downloading... 10%",
      "downloading... 100%",
      "downloading... 0%",
      "downloading... 50%",
      "downloading... 100%",
      "finalizing update...",
    ])

  def test_handle_agnos_update_forwards_progress_callback(self):
    cb = MagicMock()
    with tempfile.TemporaryDirectory() as tmpdir:
      manifest_dir = Path(tmpdir) / "openpilot/system/hardware/comma"
      manifest_dir.mkdir(parents=True)
      manifest_file = manifest_dir / "agnos.json"
      manifest_file.write_text("[]")

      with (
        patch.object(updated, "OVERLAY_MERGED", tmpdir),
        patch.object(updated.HARDWARE, "get_os_version", return_value="11.3"),
        patch.object(updated, "run", return_value="11.4"),
        patch.object(updated, "set_consistent_flag"),
        patch.object(agnos, "get_target_slot_number", return_value=1),
        patch.object(agnos, "flash_agnos_update") as mock_flash,
      ):
        updated.handle_agnos_update(progress_callback=cb)

      mock_flash.assert_called_once_with(str(manifest_file), 1, updated.cloudlog, progress_callback=cb)


# Ensure lzma import is exercised if needed for future compressed fixtures
_ = lzma


if __name__ == "__main__":
  unittest.main()
