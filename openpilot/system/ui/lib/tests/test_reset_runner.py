import subprocess
import unittest
from unittest import mock

from openpilot.system.ui.lib.multilang import Multilang
from openpilot.system.ui.lib.reset_runner import (
  RESET_TIMEOUT,
  ResetMode,
  ResetResult,
  USERDATA,
  classify_reset_error,
  run_reset,
  should_timeout,
)


def _completed(returncode: int, stderr: str = "", stdout: str = "") -> subprocess.CompletedProcess[str]:
  return subprocess.CompletedProcess(args="", returncode=returncode, stdout=stdout, stderr=stderr)


class _ScriptedRunner:
  def __init__(self, responses: list[subprocess.CompletedProcess[str] | BaseException]):
    self._responses = list(responses)
    self.commands: list[str] = []

  def __call__(self, cmd: str, **_kwargs) -> subprocess.CompletedProcess[str]:
    self.commands.append(cmd)
    response = self._responses.pop(0)
    if isinstance(response, BaseException):
      raise response
    return response


class TestRunReset(unittest.TestCase):
  def test_success_all_zero(self):
    runner = _ScriptedRunner([
      _completed(0),
      _completed(0),
      _completed(0),
    ])
    result = run_reset(runner=runner, is_pc=False)

    self.assertTrue(result.success)
    self.assertEqual(result.rm_exit_code, 0)
    self.assertEqual(result.umount_exit_code, 0)
    self.assertEqual(result.mkfs_exit_code, 0)
    self.assertIsNone(result.error)
    self.assertEqual(
      runner.commands,
      [
        "sudo rm -rf /data/*",
        f"sudo umount {USERDATA}",
        f"yes | sudo mkfs.ext4 {USERDATA}",
      ],
    )

  def test_success_when_already_unmounted(self):
    runner = _ScriptedRunner([
      _completed(0),
      _completed(32, stderr=f"umount: {USERDATA}: not mounted.\n"),
      _completed(0),
    ])
    result = run_reset(runner=runner, is_pc=False)

    self.assertTrue(result.success)
    self.assertEqual(result.rm_exit_code, 0)
    self.assertEqual(result.umount_exit_code, 32)
    self.assertEqual(result.mkfs_exit_code, 0)
    self.assertIsNone(result.error)
    self.assertEqual(len(runner.commands), 3)

  def test_rm_zero_with_mkfs_nonzero_fails(self):
    runner = _ScriptedRunner([
      _completed(0),
      _completed(0),
      _completed(1, stderr="mke2fs 1.46.5: Input/output error while writing out superblocks\n"),
    ])
    result = run_reset(runner=runner, is_pc=False)

    self.assertFalse(result.success)
    self.assertEqual(result.rm_exit_code, 0)
    self.assertEqual(result.umount_exit_code, 0)
    self.assertEqual(result.mkfs_exit_code, 1)
    self.assertIsNotNone(result.error)
    assert "i/o error" in (result.error or "").lower()
    assert "Input/output error" in result.stderr

  def test_busy_umount_fails_without_formatting(self):
    runner = _ScriptedRunner([
      _completed(0),
      _completed(32, stderr=f"umount: {USERDATA}: target is busy.\n"),
    ])
    result = run_reset(runner=runner, is_pc=False)

    self.assertFalse(result.success)
    self.assertEqual(result.rm_exit_code, 0)
    self.assertEqual(result.umount_exit_code, 32)
    self.assertIsNone(result.mkfs_exit_code)
    assert "busy" in (result.error or "").lower()
    self.assertEqual(len(runner.commands), 2)

  def test_missing_partition_on_umount_fails(self):
    runner = _ScriptedRunner([
      _completed(0),
      _completed(32, stderr=f"umount: {USERDATA}: no mount point specified.\n"),
      _completed(1, stderr=f"The file {USERDATA} does not exist and no size was specified.\n"),
    ])
    result = run_reset(runner=runner, is_pc=False)

    self.assertFalse(result.success)
    self.assertEqual(result.mkfs_exit_code, 1)
    assert "not found" in (result.error or "").lower()

  def test_permission_denied_fails(self):
    runner = _ScriptedRunner([
      _completed(1, stderr="sudo: a password is required\n"),
      _completed(1, stderr="sudo: a password is required\n"),
    ])
    result = run_reset(runner=runner, is_pc=False)

    self.assertFalse(result.success)
    assert "permission denied" in (result.error or "").lower()
    self.assertEqual(len(runner.commands), 2)

  def test_os_error_from_runner_returns_failure(self):
    runner = _ScriptedRunner([
      _completed(0),
      PermissionError("Permission denied"),
    ])
    result = run_reset(runner=runner, is_pc=False)

    self.assertFalse(result.success)
    self.assertIsNone(result.umount_exit_code)
    assert "permission denied" in (result.error or "").lower()

  def test_pc_mode_executes_no_commands(self):
    runner = _ScriptedRunner([])
    result = run_reset(runner=runner, is_pc=True)

    self.assertFalse(result.success)
    self.assertEqual(runner.commands, [])


class TestClassifyResetError(unittest.TestCase):
  def test_common_error_categories(self):
    assert "busy" in classify_reset_error("umount: /data: target is busy").lower()
    assert "busy" in classify_reset_error("/dev/sda1 is mounted; will not make a filesystem here!").lower()
    assert "not found" in classify_reset_error("Could not stat /dev/disk/by-partlabel/userdata --- No such file or directory").lower()
    assert "permission denied" in classify_reset_error("umount: must be superuser to unmount").lower()
    assert "i/o error" in classify_reset_error("ext2fs_open2: Input/output error").lower()
    assert "format" in classify_reset_error("mkfs.ext4: invalid blocks count").lower()
    assert "format" in classify_reset_error("", exit_code=1, step="mkfs").lower()

  def test_unknown_stderr_fallback_is_truncated(self):
    long_stderr = "header line\n" + ("x" * 200) + "\n"
    classified = classify_reset_error(long_stderr, exit_code=1, step="mkfs")
    self.assertLessEqual(len(classified), 96)
    self.assertTrue(classified.endswith("..."))


class TestShouldTimeout(unittest.TestCase):
  def test_user_reset_and_tap_reset_timeout_after_limit(self):
    for mode in (ResetMode.USER_RESET, ResetMode.TAP_RESET):
      self.assertFalse(should_timeout(mode, RESET_TIMEOUT))
      self.assertTrue(should_timeout(mode, RESET_TIMEOUT + 0.1))

  def test_recover_mode_never_times_out(self):
    self.assertFalse(should_timeout(ResetMode.RECOVER, RESET_TIMEOUT + 1000))
    self.assertFalse(should_timeout(ResetMode.RECOVER, RESET_TIMEOUT + 1000, is_failed=True))

  def test_resetting_and_failed_states_never_time_out(self):
    for mode in (ResetMode.USER_RESET, ResetMode.TAP_RESET, ResetMode.RECOVER):
      self.assertFalse(should_timeout(mode, RESET_TIMEOUT + 1000, is_resetting=True))
      self.assertFalse(should_timeout(mode, RESET_TIMEOUT + 1000, is_failed=True))


class TestMultilangFallback(unittest.TestCase):
  def test_falls_back_to_english_when_params_raises(self):
    sample = "System Reset"
    with mock.patch("openpilot.system.ui.lib.multilang.Params", side_effect=RuntimeError("corrupt /data/params")):
      ml = Multilang()
      ml.setup()
      self.assertEqual(ml.language, "en")
      self.assertEqual(ml.tr(sample), sample)

  def test_falls_back_to_english_when_params_get_raises(self):
    sample = "Cancel"
    fake_params = mock.MagicMock()
    fake_params.get.side_effect = OSError("unreadable /data/params")
    with mock.patch("openpilot.system.ui.lib.multilang.Params", return_value=fake_params):
      ml = Multilang()
      ml.setup()
      self.assertEqual(ml.language, "en")
      self.assertEqual(ml.tr(sample), sample)


class TestTiciResetUI(unittest.TestCase):
  def _make_reset(self, mode: ResetMode):
    import raylib_nb as rl
    from openpilot.system.ui import tici_reset

    widget = tici_reset.Reset.__new__(tici_reset.Reset)
    widget._mode = mode
    widget._previous_reset_state = tici_reset.ResetState.NONE
    widget._reset_state = tici_reset.ResetState.NONE
    widget._timeout_st = 0.0
    widget._failure_reason = ""
    widget._rect = rl.Rectangle(0, 0, 2160, 1080)
    widget._cancel_button = mock.MagicMock()
    widget._confirm_button = mock.MagicMock()
    widget._reboot_button = mock.MagicMock()
    widget._body_label = mock.MagicMock()
    return widget, tici_reset

  def test_do_erase_failure_does_not_reboot_and_sets_reason(self):
    widget, tici_reset = self._make_reset(ResetMode.RECOVER)
    failed = ResetResult(success=False, rm_exit_code=0, umount_exit_code=0, mkfs_exit_code=1, error="Failed to format data partition.")
    with (
      mock.patch.object(tici_reset, "PC", False),
      mock.patch.object(tici_reset, "run_reset", return_value=failed),
      mock.patch.object(widget, "_reboot") as reboot_mock,
    ):
      widget._do_erase()

    reboot_mock.assert_not_called()
    self.assertEqual(widget._reset_state, tici_reset.ResetState.FAILED)
    self.assertEqual(widget._failure_reason, "Failed to format data partition.")
    assert "Failed to format data partition." in widget._get_body_text()

  def test_failed_state_renders_single_full_width_reboot_button(self):
    for mode in (ResetMode.USER_RESET, ResetMode.RECOVER):
      widget, tici_reset = self._make_reset(mode)
      widget._reset_state = tici_reset.ResetState.FAILED
      with mock.patch.object(tici_reset, "gui_label"):
        widget._render(widget._rect)

      widget._cancel_button.render.assert_not_called()
      widget._confirm_button.render.assert_not_called()
      widget._reboot_button.render.assert_called_once()
      rendered_rect = widget._reboot_button.render.call_args.args[0]
      self.assertEqual(rendered_rect.width, widget._rect.width - 90)

  def test_timeout_exempts_recover_and_failed(self):
    for mode, state, should_exit in (
      (ResetMode.RECOVER, 0, False),
      (ResetMode.USER_RESET, 3, False),
      (ResetMode.USER_RESET, 2, False),
      (ResetMode.USER_RESET, 0, True),
    ):
      widget, tici_reset = self._make_reset(mode)
      widget._reset_state = tici_reset.ResetState(state)
      widget._previous_reset_state = widget._reset_state
      widget._timeout_st = 0.0
      with (
        mock.patch.object(tici_reset.time, "monotonic", return_value=RESET_TIMEOUT + 10.0),
        mock.patch.object(tici_reset.sys, "exit") as exit_mock,
      ):
        widget._update_state()
      if should_exit:
        exit_mock.assert_called_once_with(0)
      else:
        exit_mock.assert_not_called()


class TestMiciResetUI(unittest.TestCase):
  def _make_reset(self, mode: ResetMode):
    from openpilot.system.ui import mici_reset

    widget = mici_reset.Reset.__new__(mici_reset.Reset)
    widget._mode = mode
    widget._previous_active_widget = widget
    widget._reset_failed = False
    widget._failure_reason = ""
    widget._timeout_st = 0.0
    widget._resetting_page = mock.MagicMock()
    widget._reset_failed_page = mock.MagicMock()
    return widget, mici_reset

  def test_do_erase_failure_does_not_reboot_and_pushes_reason(self):
    widget, mici_reset = self._make_reset(ResetMode.USER_RESET)
    failed = ResetResult(success=False, rm_exit_code=0, umount_exit_code=0, mkfs_exit_code=1, error="Data partition is busy and could not be unmounted.")
    with (
      mock.patch.object(mici_reset, "PC", False),
      mock.patch.object(mici_reset, "run_reset", return_value=failed),
      mock.patch.object(mici_reset.subprocess, "run") as sub_mock,
    ):
      widget._do_erase()

    sub_mock.assert_not_called()
    self.assertTrue(widget._reset_failed)
    self.assertEqual(widget._failure_reason, "Data partition is busy and could not be unmounted.")

    with mock.patch.object(mici_reset, "gui_app") as gui_mock:
      gui_mock.get_active_widget.return_value = widget._reset_failed_page
      widget._nav_stack_tick()

    widget._reset_failed_page.set_reason.assert_called_once_with("Data partition is busy and could not be unmounted.")
    gui_mock.pop_widgets_to.assert_called_once()

  def test_nav_stack_tick_timeout_exempts_failed_page_and_recover(self):
    for mode, on_failed, should_exit in (
      (ResetMode.USER_RESET, True, False),
      (ResetMode.TAP_RESET, True, False),
      (ResetMode.RECOVER, False, False),
      (ResetMode.USER_RESET, False, True),
      (ResetMode.TAP_RESET, False, True),
    ):
      widget, mici_reset = self._make_reset(mode)
      active = widget._reset_failed_page if on_failed else widget
      widget._previous_active_widget = active
      widget._timeout_st = 0.0
      with (
        mock.patch.object(mici_reset, "gui_app") as gui_mock,
        mock.patch.object(mici_reset.time, "monotonic", return_value=RESET_TIMEOUT + 10.0),
        mock.patch.object(mici_reset.sys, "exit") as exit_mock,
      ):
        gui_mock.get_active_widget.return_value = active
        widget._nav_stack_tick()
      if should_exit:
        exit_mock.assert_called_once_with(0)
      else:
        exit_mock.assert_not_called()


if __name__ == "__main__":
  unittest.main()
