#!/usr/bin/env python3
import os
import shutil
import threading
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.system.hardware.usb_export import DASHCAM_FILENAMES
from openpilot.system.loggerd.config import get_available_bytes, get_available_percent
from openpilot.system.loggerd.uploader import listdir_by_creation
from openpilot.system.loggerd.xattr_cache import getxattr

MIN_BYTES = 5 * 1024 * 1024 * 1024
MIN_PERCENT = 10

DELETE_LAST = ['boot', 'crash']

TIER1_FILES = frozenset({
  'rlog',
  'rlog.zst',
  'fcamera.hevc',
  'ecamera.hevc',
  'dcamera.hevc',
})

PRESERVE_ATTR_NAME = 'user.preserve'
PRESERVE_ATTR_VALUE = b'1'
PRESERVE_COUNT = 20


def is_usb_export_active(params: Params | None = None) -> bool:
  try:
    p = params if params is not None else Params()
    return p.get_bool("UsbExportMode")
  except Exception:
    return False


def has_preserve_xattr(d: str) -> bool:
  return getxattr(os.path.join(Paths.log_root(), d), PRESERVE_ATTR_NAME) == PRESERVE_ATTR_VALUE


def get_preserved_segments(dirs_by_creation: list[str]) -> set[str]:
  # skip deleting most recent N preserved segments (and their prior segment)
  preserved = set()
  for n, d in enumerate(filter(has_preserve_xattr, reversed(dirs_by_creation))):
    if n == PRESERVE_COUNT:
      break
    date_str, _, seg_str = d.rpartition("--")

    # ignore non-segment directories
    if not date_str:
      continue
    try:
      seg_num = int(seg_str)
    except ValueError:
      continue

    # preserve segment and two prior
    for _seg_num in range(max(0, seg_num - 2), seg_num + 1):
      preserved.add(f"{date_str}--{_seg_num}")

  return preserved


def _has_lock_file(names: list[str]) -> bool:
  return any(name.endswith(".lock") for name in names)


def _has_dashcam_files(names: list[str]) -> bool:
  return any(name in DASHCAM_FILENAMES for name in names)


def _prune_tier1_dir(delete_path: str, skip_dashcam: bool = False) -> bool:
  try:
    names = os.listdir(delete_path)
  except OSError:
    return False

  if _has_lock_file(names):
    return False

  if skip_dashcam and _has_dashcam_files(names):
    return False

  heavy_files = [name for name in names if name in TIER1_FILES]
  if not heavy_files:
    return False

  cloudlog.info(f"pruning tier-1 files in {delete_path}")
  deleted_any = False
  for name in heavy_files:
    file_path = os.path.join(delete_path, name)
    try:
      os.unlink(file_path)
      deleted_any = True
    except FileNotFoundError:
      continue
    except OSError:
      cloudlog.exception(f"issue deleting {file_path}")

  if not deleted_any:
    return False

  try:
    if not os.listdir(delete_path):
      os.rmdir(delete_path)
  except OSError:
    cloudlog.exception(f"issue deleting {delete_path}")

  return True


def _remove_dir(delete_path: str, skip_dashcam: bool = False) -> bool:
  try:
    names = os.listdir(delete_path)
  except OSError:
    return False

  if _has_lock_file(names):
    return False

  if skip_dashcam and _has_dashcam_files(names):
    return False

  try:
    cloudlog.info(f"deleting {delete_path}")
    shutil.rmtree(delete_path)
    return True
  except OSError:
    cloudlog.exception(f"issue deleting {delete_path}")
    return False


def deleter_step() -> tuple[bool, str | None]:
  out_of_bytes = get_available_bytes(default=MIN_BYTES + 1) < MIN_BYTES
  out_of_percent = get_available_percent(default=MIN_PERCENT + 1) < MIN_PERCENT
  out_of_space = out_of_percent or out_of_bytes
  if not out_of_space:
    return False, None

  dirs = listdir_by_creation(Paths.log_root())
  preserved_dirs = get_preserved_segments(dirs)
  usb_export_active = is_usb_export_active()

  non_preserved = [d for d in dirs if d not in DELETE_LAST and d not in preserved_dirs]
  preserved = [d for d in dirs if d not in DELETE_LAST and d in preserved_dirs]
  delete_last = [d for d in dirs if d in DELETE_LAST]

  # Tier 1 prunes heavy training files before Tier 2 removes directories;
  # preserved segments follow the same two-tier order under critical disk pressure.
  for group in (non_preserved, preserved):
    for delete_dir in group:
      delete_path = os.path.join(Paths.log_root(), delete_dir)
      if _prune_tier1_dir(delete_path, skip_dashcam=usb_export_active):
        return True, delete_path

    for delete_dir in group:
      delete_path = os.path.join(Paths.log_root(), delete_dir)
      if _remove_dir(delete_path, skip_dashcam=usb_export_active):
        return True, delete_path

  for delete_dir in delete_last:
    delete_path = os.path.join(Paths.log_root(), delete_dir)
    if _remove_dir(delete_path):
      return True, delete_path

  return True, None


def deleter_thread(exit_event: threading.Event):
  while not exit_event.is_set():
    out_of_space, _ = deleter_step()
    exit_event.wait(.1 if out_of_space else 30)


def main():
  deleter_thread(threading.Event())


if __name__ == "__main__":
  main()
