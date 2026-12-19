from collections import namedtuple
from pathlib import Path
from collections.abc import Sequence
from unittest import mock

import openpilot.system.loggerd.deleter as deleter
from openpilot.system.loggerd.tests.loggerd_tests_common import UploaderTestCase

Stats = namedtuple("Stats", ['f_bavail', 'f_blocks', 'f_frsize'])


class TestDeleter(UploaderTestCase):
  # Deletion behavior is independent of file size; use smaller files to keep these tests fast.
  def make_file_with_data(self, f_dir: str, fn: str, size_mb: float = .001, lock: bool = False,
                          upload_xattr: bytes | None = None, preserve_xattr: bytes | None = None) -> Path:
    return super().make_file_with_data(f_dir, fn, size_mb, lock, upload_xattr, preserve_xattr)

  def fake_statvfs(self, d):
    return self.fake_stats

  def setup_method(self):
    self.f_type = "fcamera.hevc"
    super().openpilot_setup_method()
    self.fake_stats = Stats(f_bavail=0, f_blocks=10, f_frsize=4096)
    self.enterContext(mock.patch.object(deleter.os, "statvfs", self.fake_statvfs))

  def test_delete(self):
    f_path = self.make_file_with_data(self.seg_dir, self.f_type)
    assert deleter.deleter_step() == (True, str(f_path.parent))
    assert not f_path.exists()

  def assertDeleteOrder(self, f_paths: Sequence[Path]) -> None:
    deleted_order = []
    for _ in f_paths:
      out_of_space, deleted_path = deleter.deleter_step()
      assert out_of_space and deleted_path is not None
      deleted_order.append(next(f for f in f_paths if f.parent == Path(deleted_path)))

    assert deleted_order == f_paths, "Files not deleted in expected order"

  def test_delete_order(self):
    self.assertDeleteOrder([
      self.make_file_with_data(self.seg_format.format(0), self.f_type),
      self.make_file_with_data(self.seg_format.format(1), self.f_type),
      self.make_file_with_data(self.seg_format2.format(0), self.f_type),
    ])

  def test_delete_many_preserved(self):
    self.assertDeleteOrder([
      self.make_file_with_data(self.seg_format.format(0), self.f_type),
      self.make_file_with_data(self.seg_format.format(1), self.f_type, preserve_xattr=deleter.PRESERVE_ATTR_VALUE),
      self.make_file_with_data(self.seg_format.format(2), self.f_type),
    ] + [
      self.make_file_with_data(self.seg_format2.format(i), self.f_type, preserve_xattr=deleter.PRESERVE_ATTR_VALUE)
      for i in range(deleter.PRESERVE_COUNT)
    ])

  def test_delete_last(self):
    self.assertDeleteOrder([
      self.make_file_with_data(self.seg_format.format(1), self.f_type),
      self.make_file_with_data(self.seg_format2.format(0), self.f_type),
      self.make_file_with_data(self.seg_format.format(0), self.f_type, preserve_xattr=deleter.PRESERVE_ATTR_VALUE),
      self.make_file_with_data("boot", self.seg_format[:-4]),
      self.make_file_with_data("crash", self.seg_format2[:-4]),
    ])

  def test_no_delete_when_available_space(self):
    f_path = self.make_file_with_data(self.seg_dir, self.f_type)

    block_size = 4096
    available = (10 * 1024 * 1024 * 1024) / block_size  # 10GB free
    self.fake_stats = Stats(f_bavail=available, f_blocks=10, f_frsize=block_size)

    assert deleter.deleter_step() == (False, None)
    assert f_path.exists(), "File deleted with available space"

  def test_no_delete_with_lock_file(self):
    f_path = self.make_file_with_data(self.seg_dir, self.f_type, lock=True)

    assert deleter.deleter_step() == (True, None)
    assert f_path.exists(), "File deleted when locked"

  def test_no_delete_during_usb_export(self):
    f_path = self.make_file_with_data(self.seg_dir, self.f_type)
    with mock.patch.object(deleter, "is_usb_export_active", return_value=True):
      assert deleter.deleter_step() == (True, None)
      assert f_path.exists(), "Exported segment deleted during USB Export Mode"

    with mock.patch.object(deleter, "is_usb_export_active", return_value=False):
      assert deleter.deleter_step() == (True, str(f_path.parent))
      assert not f_path.exists()

  def test_two_tier_eviction_order(self):
    seg0 = self.seg_format.format(0)
    seg1 = self.seg_format.format(1)
    heavy_files = ("rlog", "rlog.zst", "fcamera.hevc", "ecamera.hevc", "dcamera.hevc")
    light_files = ("qcamera.ts", "qlog", "qlog.zst")

    seg0_files = {name: self.make_file_with_data(seg0, name) for name in heavy_files + light_files}
    seg1_files = {name: self.make_file_with_data(seg1, name) for name in heavy_files + light_files}
    boot_file = self.make_file_with_data("boot", self.seg_format[:-4])
    crash_file = self.make_file_with_data("crash", self.seg_format2[:-4])

    seg0_dir = seg0_files["qcamera.ts"].parent
    seg1_dir = seg1_files["qcamera.ts"].parent

    # Step 1: Tier 1 prunes heavy files from oldest segment (seg0), keeping lightweight files
    assert deleter.deleter_step() == (True, str(seg0_dir))
    for name in heavy_files:
      assert not seg0_files[name].exists(), f"{name} was not pruned in tier 1"
    for name in light_files:
      assert seg0_files[name].exists(), f"{name} was unexpectedly deleted in tier 1"
    for name in heavy_files + light_files:
      assert seg1_files[name].exists(), "Newer segment was touched before older segment"

    # Step 2: Tier 1 prunes heavy files from seg1 before tier 2 removes seg0's qcamera.ts/qlog
    assert deleter.deleter_step() == (True, str(seg1_dir))
    for name in heavy_files:
      assert not seg1_files[name].exists(), f"{name} was not pruned in tier 1"
    for name in light_files:
      assert seg1_files[name].exists(), f"{name} was unexpectedly deleted in tier 1"
      assert seg0_files[name].exists(), "Tier 2 ran before all tier-1 files were pruned"

    # Step 3 & 4: Tier 2 removes seg0 then seg1 completely
    assert deleter.deleter_step() == (True, str(seg0_dir))
    assert not seg0_dir.exists()
    assert seg1_dir.exists()

    assert deleter.deleter_step() == (True, str(seg1_dir))
    assert not seg1_dir.exists()

    # Step 5 & 6: boot and crash are still deleted last
    assert deleter.deleter_step() == (True, str(boot_file.parent))
    assert not boot_file.parent.exists()
    assert crash_file.parent.exists()

    assert deleter.deleter_step() == (True, str(crash_file.parent))
    assert not crash_file.parent.exists()

  def test_preserve_count_20_with_prior_segments(self):
    assert deleter.PRESERVE_COUNT == 20

    # Create 21 bookmarked windows spaced 3 segments apart so each bookmark + 2 prior segments are distinct.
    # Bookmark 0 (seg 2) is the 21st newest bookmark and must NOT be protected; bookmarks 1..20 (segs 5..62) MUST be protected.
    dirs = []
    for bookmark_idx in range(21):
      base = bookmark_idx * 3
      for offset in range(3):
        seg = self.seg_format.format(base + offset)
        preserve = deleter.PRESERVE_ATTR_VALUE if offset == 2 else None
        self.make_file_with_data(seg, "qcamera.ts", preserve_xattr=preserve)
        dirs.append(seg)

    preserved = deleter.get_preserved_segments(dirs)
    for seg_idx in range(3):
      assert self.seg_format.format(seg_idx) not in preserved
    for seg_idx in range(3, 63):
      assert self.seg_format.format(seg_idx) in preserved

    # Rolling eviction removes the 3 unprotected segments (0, 1, 2) before touching any of the 20 protected windows
    for seg_idx in range(3):
      out_of_space, deleted_path = deleter.deleter_step()
      assert out_of_space and deleted_path is not None
      assert Path(deleted_path).name == self.seg_format.format(seg_idx)

  def test_preserved_tier1_pruning_before_eviction(self):
    seg0 = self.seg_format.format(0)
    seg1 = self.seg_format.format(1)
    heavy_files = ("rlog.zst", "fcamera.hevc", "ecamera.hevc", "dcamera.hevc")
    light_files = ("qcamera.ts", "qlog.zst")

    seg0_files = {name: self.make_file_with_data(seg0, name, preserve_xattr=deleter.PRESERVE_ATTR_VALUE) for name in heavy_files + light_files}
    seg1_files = {name: self.make_file_with_data(seg1, name, preserve_xattr=deleter.PRESERVE_ATTR_VALUE) for name in heavy_files + light_files}
    seg0_dir = seg0_files["qcamera.ts"].parent
    seg1_dir = seg1_files["qcamera.ts"].parent

    # Under critical disk pressure (only preserved segments left), tier-1 prunes oldest preserved segment first
    assert deleter.deleter_step() == (True, str(seg0_dir))
    for name in heavy_files:
      assert not seg0_files[name].exists()
    for name in light_files:
      assert seg0_files[name].exists()

    # Next step prunes heavy files from seg1 before deleting seg0's preserved qcamera.ts
    assert deleter.deleter_step() == (True, str(seg1_dir))
    for name in heavy_files:
      assert not seg1_files[name].exists()
    for name in light_files:
      assert seg1_files[name].exists()
      assert seg0_files[name].exists()

    # Only after all heavy files are pruned from preserved segments does tier-2 evict oldest preserved segment
    assert deleter.deleter_step() == (True, str(seg0_dir))
    assert not seg0_dir.exists()
    assert seg1_dir.exists()

    assert deleter.deleter_step() == (True, str(seg1_dir))
    assert not seg1_dir.exists()

  def test_locked_segments_skipped_in_both_tiers(self):
    seg0 = self.seg_format.format(0)
    seg1 = self.seg_format.format(1)

    locked_heavy = self.make_file_with_data(seg0, "fcamera.hevc", lock=True)
    locked_light = self.make_file_with_data(seg0, "qcamera.ts")

    unlocked_heavy = self.make_file_with_data(seg1, "fcamera.hevc")
    unlocked_light = self.make_file_with_data(seg1, "qcamera.ts")

    # Tier 1 skips locked seg0 and prunes unlocked seg1
    assert deleter.deleter_step() == (True, str(unlocked_heavy.parent))
    assert locked_heavy.exists() and locked_light.exists()
    assert not unlocked_heavy.exists() and unlocked_light.exists()

    # Tier 2 skips locked seg0 and deletes unlocked seg1
    assert deleter.deleter_step() == (True, str(unlocked_light.parent))
    assert locked_heavy.exists() and locked_light.exists()
    assert not unlocked_light.parent.exists()

    # Only locked seg0 remains; deleter_step skips it in both tiers
    assert deleter.deleter_step() == (True, None)
    assert locked_heavy.exists() and locked_light.exists()
