import os
import subprocess
import tempfile
import unittest
from unittest import mock

from openpilot.system import tombstoned


class TestTombstoned(unittest.TestCase):
  def test_get_apport_stacktrace_no_shell_execution(self):
    with tempfile.TemporaryDirectory() as tmp_dir:
      canary_name = "canary_marker"
      canary_path = os.path.join(tmp_dir, canary_name)
      crash_name = f"_tmp_test_$(touch {canary_name}).1000.crash"
      crash_path = os.path.join(tmp_dir, crash_name)
      crash_content = b"ExecutablePath: /data/openpilot/test\nSignal: 11\n"
      with open(crash_path, "wb") as f:
        f.write(crash_content)
      os.chmod(crash_path, 0o640)

      with mock.patch.object(tombstoned, "APPORT_DIR", tmp_dir):
        discovered = [path for path, _ in tombstoned.get_tombstones()]
      assert discovered == [crash_path]

      captured = {}

      def fake_check_output(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        with open(cmd[2], "rb") as tmp_file:
          captured["tmp_contents"] = tmp_file.read()
        return "#0 0x1234 in crash_fn () at openpilot/selfdrive/test.cc:1\n"

      prev_cwd = os.getcwd()
      os.chdir(tmp_dir)
      try:
        with mock.patch.object(tombstoned.subprocess, "check_output", side_effect=fake_check_output):
          result = tombstoned.get_apport_stacktrace(crash_path)
      finally:
        os.chdir(prev_cwd)

      assert not os.path.exists(canary_path)
      assert isinstance(captured["cmd"], list)
      assert captured["cmd"][:2] == ["apport-retrace", "-s"]
      assert not captured["kwargs"].get("shell", False)
      assert "executable" not in captured["kwargs"]
      assert captured["kwargs"].get("encoding") == "utf8"
      assert captured["kwargs"].get("timeout") == 30
      assert captured["tmp_contents"] == b"Package: openpilot\n" + crash_content
      assert not os.path.exists(captured["cmd"][2])
      assert "crash_fn" in result

  def test_report_tombstone_apport_does_not_execute_shell_command(self):
    with tempfile.TemporaryDirectory() as tmp_dir:
      crash_dir = os.path.join(tmp_dir, "crash")
      log_root = os.path.join(tmp_dir, "log_root")
      os.makedirs(crash_dir)
      os.makedirs(log_root)

      canary_name = "canary_marker"
      canary_path = os.path.join(tmp_dir, canary_name)
      crash_name = f"_tmp_test_$(touch {canary_name}).1000.crash"
      crash_path = os.path.join(crash_dir, crash_name)
      with open(crash_path, "w", encoding="utf-8") as f:
        f.write("ExecutablePath: /data/openpilot/test\nSignal: 11\n")
      os.chmod(crash_path, 0o640)

      prev_cwd = os.getcwd()
      os.chdir(tmp_dir)
      try:
        with mock.patch.object(tombstoned.Paths, "log_root", return_value=log_root), \
             mock.patch.object(tombstoned.cloudlog, "error"):
          tombstoned.report_tombstone_apport(crash_path)
      finally:
        os.chdir(prev_cwd)

      assert not os.path.exists(canary_path)

  def test_get_apport_stacktrace_error_handling_and_cleanup(self):
    with tempfile.TemporaryDirectory() as tmp_dir:
      missing_path = os.path.join(tmp_dir, "missing.crash")
      assert tombstoned.get_apport_stacktrace(missing_path) == "Error getting stacktrace"

      crash_path = os.path.join(tmp_dir, "valid.crash")
      with open(crash_path, "wb") as f:
        f.write(b"Signal: 11\n")

      created_tmp_paths = []

      def raise_called_process_error(cmd, **kwargs):
        created_tmp_paths.append(cmd[2])
        raise subprocess.CalledProcessError(1, cmd)

      with mock.patch.object(tombstoned.subprocess, "check_output", side_effect=raise_called_process_error):
        assert tombstoned.get_apport_stacktrace(crash_path) == "Error getting stacktrace"
      assert len(created_tmp_paths) == 1
      assert not os.path.exists(created_tmp_paths[0])

      def raise_timeout(cmd, **kwargs):
        created_tmp_paths.append(cmd[2])
        raise subprocess.TimeoutExpired(cmd, 30)

      with mock.patch.object(tombstoned.subprocess, "check_output", side_effect=raise_timeout):
        assert tombstoned.get_apport_stacktrace(crash_path) == "Timeout getting stacktrace"
      assert len(created_tmp_paths) == 2
      assert not os.path.exists(created_tmp_paths[1])

  def test_get_tombstones_ignores_symlinks(self):
    with tempfile.TemporaryDirectory() as tmp_dir:
      target_path = os.path.join(tmp_dir, "target.bin")
      with open(target_path, "wb") as f:
        f.write(b"data")
      os.chmod(target_path, 0o640)

      symlink_crash = os.path.join(tmp_dir, "symlink.crash")
      os.symlink(target_path, symlink_crash)

      regular_crash = os.path.join(tmp_dir, "regular.crash")
      with open(regular_crash, "wb") as f:
        f.write(b"data")
      os.chmod(regular_crash, 0o640)

      wrong_mode_crash = os.path.join(tmp_dir, "wrong_mode.crash")
      with open(wrong_mode_crash, "wb") as f:
        f.write(b"data")
      os.chmod(wrong_mode_crash, 0o644)

      with mock.patch.object(tombstoned, "APPORT_DIR", tmp_dir):
        discovered = [path for path, _ in tombstoned.get_tombstones()]

      assert discovered == [regular_crash]
