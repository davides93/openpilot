from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum
import subprocess
from typing import Any

from openpilot.system.ui.lib.multilang import tr_noop

USERDATA = "/dev/disk/by-partlabel/userdata"
RESET_TIMEOUT = 3 * 60

_MAX_ERROR_LENGTH = 96

_ALREADY_UNMOUNTED_MARKERS = (
  "not mounted",
  "no mount point specified",
  "can't find",
  "cannot find",
)

_BUSY_MARKERS = (
  "target is busy",
  "device is busy",
  "resource busy",
  "is mounted",
  "apparently in use",
)

_MISSING_PARTITION_MARKERS = (
  "no such file or directory",
  "does not exist",
  "could not stat",
  "not a block device",
  "no such device",
)

_PERMISSION_MARKERS = (
  "permission denied",
  "operation not permitted",
  "must be superuser",
  "a password is required",
  "not in the sudoers",
)

_IO_ERROR_MARKERS = (
  "input/output error",
  "i/o error",
  "read-only file system",
)

_FORMAT_ERROR_MARKERS = (
  "mkfs.ext4",
  "mke2fs",
  "could not write",
  "error writing",
  "superblock",
  "invalid blocks",
  "filesystem",
)


class ResetMode(IntEnum):
  USER_RESET = 0  # user initiated a factory reset from openpilot
  RECOVER = 1     # userdata is corrupt for some reason, give a chance to recover
  TAP_RESET = 2   # user initiated a factory reset by tapping the screen during boot


@dataclass(frozen=True)
class ResetResult:
  success: bool
  rm_exit_code: int | None = None
  umount_exit_code: int | None = None
  mkfs_exit_code: int | None = None
  error: str | None = None
  stderr: str = ""


def _default_is_pc() -> bool:
  from openpilot.common.hardware import PC
  return PC


def _truncate(text: str, max_length: int = _MAX_ERROR_LENGTH) -> str:
  cleaned = " ".join(text.split())
  if len(cleaned) <= max_length:
    return cleaned
  return cleaned[:max_length - 3].rstrip() + "..."


def _is_already_unmounted(stderr: str) -> bool:
  lower = stderr.lower()
  return any(marker in lower for marker in _ALREADY_UNMOUNTED_MARKERS)


def should_timeout(
  mode: ResetMode,
  elapsed: float,
  *,
  is_resetting: bool = False,
  is_failed: bool = False,
  timeout: float = RESET_TIMEOUT,
) -> bool:
  if mode == ResetMode.RECOVER or is_resetting or is_failed:
    return False
  return elapsed > timeout


def classify_reset_error(
  stderr: str,
  *,
  exit_code: int | None = None,
  step: str = "",
) -> str:
  lower = stderr.lower()

  if any(marker in lower for marker in _BUSY_MARKERS):
    return tr_noop("Data partition is busy and could not be unmounted.")

  if any(marker in lower for marker in _MISSING_PARTITION_MARKERS):
    return tr_noop("Data partition was not found.")

  if any(marker in lower for marker in _PERMISSION_MARKERS):
    return tr_noop("Permission denied while erasing data partition.")

  if any(marker in lower for marker in _IO_ERROR_MARKERS):
    return tr_noop("Failed to format data partition (storage I/O error).")

  if any(marker in lower for marker in _FORMAT_ERROR_MARKERS):
    return tr_noop("Failed to format data partition.")

  lines = [line.strip() for line in stderr.splitlines() if line.strip()]
  if lines:
    return _truncate(lines[-1])

  if step == "umount":
    return tr_noop("Data partition is busy and could not be unmounted.")
  if step == "mkfs":
    return tr_noop("Failed to format data partition.")
  if exit_code is not None:
    return tr_noop("Failed to erase data partition.")
  return tr_noop("Failed to erase data partition.")


def _run_cmd(
  runner: Callable[..., Any],
  cmd: str,
) -> tuple[int | None, str]:
  try:
    proc = runner(cmd, shell=True, capture_output=True, text=True)
  except (OSError, subprocess.SubprocessError) as e:
    return None, str(e)
  stderr = getattr(proc, "stderr", "") or ""
  if isinstance(stderr, bytes):
    stderr = stderr.decode("utf-8", errors="replace")
  return proc.returncode, stderr


def run_reset(
  *,
  userdata: str = USERDATA,
  runner: Callable[..., Any] = subprocess.run,
  is_pc: bool | None = None,
) -> ResetResult:
  if _default_is_pc() if is_pc is None else is_pc:
    return ResetResult(success=False)

  stderr_parts: list[str] = []

  rm_code, rm_stderr = _run_cmd(runner, "sudo rm -rf /data/*")
  if rm_stderr.strip():
    stderr_parts.append(rm_stderr.strip())

  umount_code, umount_stderr = _run_cmd(runner, f"sudo umount {userdata}")
  if umount_stderr.strip():
    stderr_parts.append(umount_stderr.strip())

  if umount_code != 0 and not _is_already_unmounted(umount_stderr):
    umount_lower = umount_stderr.lower()
    if (
      umount_code is None
      or any(marker in umount_lower for marker in _BUSY_MARKERS)
      or any(marker in umount_lower for marker in _MISSING_PARTITION_MARKERS)
      or any(marker in umount_lower for marker in _PERMISSION_MARKERS)
    ):
      combined_stderr = "\n".join(stderr_parts)
      error = classify_reset_error(umount_stderr, exit_code=umount_code, step="umount")
      return ResetResult(
        success=False,
        rm_exit_code=rm_code,
        umount_exit_code=umount_code,
        mkfs_exit_code=None,
        error=error,
        stderr=combined_stderr,
      )

  mkfs_code, mkfs_stderr = _run_cmd(runner, f"yes | sudo mkfs.ext4 {userdata}")
  if mkfs_stderr.strip():
    stderr_parts.append(mkfs_stderr.strip())

  combined_stderr = "\n".join(stderr_parts)

  if mkfs_code == 0:
    return ResetResult(
      success=True,
      rm_exit_code=rm_code,
      umount_exit_code=umount_code,
      mkfs_exit_code=0,
      error=None,
      stderr=combined_stderr,
    )

  error_source = mkfs_stderr if mkfs_stderr.strip() else combined_stderr
  error = classify_reset_error(error_source, exit_code=mkfs_code, step="mkfs")
  return ResetResult(
    success=False,
    rm_exit_code=rm_code,
    umount_exit_code=umount_code,
    mkfs_exit_code=mkfs_code,
    error=error,
    stderr=combined_stderr,
  )
