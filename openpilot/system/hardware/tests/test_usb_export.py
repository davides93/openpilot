import os
import struct
import tempfile
import tracemalloc
import unittest
from pathlib import Path
from unittest import mock

from openpilot.common.hardware import usb
from openpilot.system.hardware import usb_exportd
from openpilot.system.hardware.usb_export import (
  ATTR_DIRECTORY,
  ATTR_LFN,
  ATTR_READ_ONLY,
  ATTR_VOLUME_ID,
  CLUSTER_SIZE,
  FAT32_EOC,
  MIN_FAT32_CLUSTERS,
  PRESERVE_ATTR_NAME,
  PRESERVE_ATTR_VALUE,
  RESERVED_SECTORS,
  SECTOR_SIZE,
  USB_EXPORT_STATUS_PARAM,
  USB_EXPORT_STATUS_STARTING,
  DashcamFile,
  DashcamSegment,
  ExportDirNode,
  ExportFileNode,
  ExportSummary,
  UsbExportController,
  UsbMassStorageGadget,
  VirtualFat32Image,
  build_export_tree,
  format_usb_export_error_status,
  format_usb_export_ready_status,
  parse_usb_export_status,
  scan_dashcam_segments,
)


class FakeParams:
  def __init__(self, initial: dict[str, object] | None = None):
    self.data: dict[str, object] = dict(initial or {})
    self.events: list[tuple[str, object]] = []

  def get(self, key: str, block: bool = False):
    return self.data.get(key)

  def put(self, key: str, dat: object, block: bool = False) -> None:
    self.events.append((key, dat))
    self.data[key] = dat

  def remove(self, key: str) -> None:
    self.events.append((key, None))
    self.data.pop(key, None)

  def get_bool(self, key: str, block: bool = False) -> bool:
    return bool(self.data.get(key, False))

  def put_bool(self, key: str, val: bool, block: bool = False) -> None:
    self.events.append((key, bool(val)))
    self.data[key] = bool(val)


class FakeBackingDevice:
  def __init__(self, image: VirtualFat32Image, device_path: Path):
    self.image = image
    self.device_path = device_path
    self.started = False
    self.stopped = False

  def start(self) -> Path:
    self.started = True
    return self.device_path

  def stop(self) -> None:
    self.stopped = True


def _read_fat_entry(img: VirtualFat32Image, cluster: int) -> int:
  fat_offset = RESERVED_SECTORS * SECTOR_SIZE + cluster * 4
  return struct.unpack("<I", img.read(fat_offset, 4))[0] & 0x0FFFFFFF


def _read_cluster_chain(img: VirtualFat32Image, first_cluster: int) -> bytes:
  out = bytearray()
  cluster = first_cluster
  data_start = img.data_start_sector * SECTOR_SIZE
  visited = set()
  while 2 <= cluster < 0x0FFFFFF8:
    assert cluster not in visited, "cycle in FAT chain"
    visited.add(cluster)
    out += img.read(data_start + (cluster - 2) * CLUSTER_SIZE, CLUSTER_SIZE)
    cluster = _read_fat_entry(img, cluster)
  return bytes(out)


def _parse_directory(img: VirtualFat32Image, first_cluster: int) -> dict[str, tuple[int, int, int]]:
  """Parse a FAT32 directory (including VFAT LFN entries) -> {name: (attr, first_cluster, size)}."""
  raw = _read_cluster_chain(img, first_cluster)
  entries: dict[str, tuple[int, int, int]] = {}
  lfn_parts: list[tuple[int, str]] = []

  for off in range(0, len(raw), 32):
    rec = raw[off : off + 32]
    if rec[0] == 0x00:
      break
    if rec[0] == 0xE5:
      lfn_parts.clear()
      continue
    attr = rec[11]
    if attr == ATTR_LFN:
      seq = rec[0] & 0x3F
      chars_raw = rec[1:11] + rec[14:26] + rec[28:32]
      text = chars_raw.decode("utf-16-le").split("\x00", 1)[0]
      lfn_parts.append((seq, text))
      continue
    if attr & ATTR_VOLUME_ID:
      lfn_parts.clear()
      continue

    if lfn_parts:
      lfn_parts.sort(key=lambda x: x[0])
      name = "".join(part for _, part in lfn_parts)
      lfn_parts.clear()
    else:
      stem = rec[0:8].decode("ascii").rstrip()
      ext = rec[8:11].decode("ascii").rstrip()
      name = f"{stem}.{ext}" if ext else stem

    hi, lo, size = struct.unpack_from("<H", rec, 20)[0], struct.unpack_from("<H", rec, 26)[0], struct.unpack_from("<I", rec, 28)[0]
    cluster = (hi << 16) | lo
    entries[name] = (attr, cluster, size)

  return entries


def _create_sample_log_root(base: Path) -> tuple[Path, bytes, bytes]:
  fcam_bytes = b"HEVC-FRONT-DATA-" * 600  # > 1 cluster (9600 bytes)
  qcam_bytes = b"TS-QCAM-DATA-" * 200      # 2600 bytes

  # Bookmarked segment
  seg_bm = base / "2026-03-14--09-15-00--3"
  seg_bm.mkdir()
  (seg_bm / "fcamera.hevc").write_bytes(fcam_bytes)
  (seg_bm / "qcamera.ts").write_bytes(qcam_bytes)
  (seg_bm / "rlog.zst").write_bytes(b"not-a-video")

  # Regular segment
  seg_reg = base / "2026-03-14--09-15-00--4"
  seg_reg.mkdir()
  (seg_reg / "ecamera.hevc").write_bytes(b"WIDE-CAM")
  (seg_reg / "dcamera.hevc").write_bytes(b"CABIN-CAM")

  # Locked (in-progress) segment -> must be skipped
  seg_locked = base / "2026-03-14--09-15-00--5"
  seg_locked.mkdir()
  (seg_locked / "fcamera.hevc").write_bytes(b"IN-PROGRESS")
  (seg_locked / "fcamera.hevc.lock").write_bytes(b"")

  # Non-segment directories -> must be skipped
  (base / "boot").mkdir()
  (base / "boot" / "fcamera.hevc").write_bytes(b"BOOT")
  (base / "crash").mkdir()

  return seg_bm, fcam_bytes, qcam_bytes


class TestUsbExportScannerAndFat32(unittest.TestCase):
  def test_scan_and_virtual_fat32_read_only_image(self):
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      seg_bm, fcam_bytes, qcam_bytes = _create_sample_log_root(root)

      def fake_getxattr(path: str, attr_name: str) -> bytes | None:
        if attr_name == PRESERVE_ATTR_NAME and Path(path) == seg_bm:
          return PRESERVE_ATTR_VALUE
        return None

      with mock.patch("openpilot.system.hardware.usb_export.getxattr", side_effect=fake_getxattr):
        segments = scan_dashcam_segments(root)

      assert len(segments) == 2
      assert segments[0].name == "2026-03-14--09-15-00--3"
      assert segments[0].bookmarked is True
      assert [f.name for f in segments[0].files] == ["fcamera.hevc", "qcamera.ts"]
      assert segments[1].name == "2026-03-14--09-15-00--4"
      assert segments[1].bookmarked is False
      assert [f.name for f in segments[1].files] == ["ecamera.hevc", "dcamera.hevc"]

      tree = build_export_tree(segments, now=1773480000.0)
      img = VirtualFat32Image(tree)

      # Verify FAT32 boot sector & FSInfo signatures
      boot = img.read(0, SECTOR_SIZE)
      assert boot[510:512] == b"\x55\xAA"
      assert boot[82:90] == b"FAT32   "
      assert boot[71:82] == b"OPENPILOT  "
      assert img.total_sectors >= MIN_FAT32_CLUSTERS * 8

      fsinfo = img.read(SECTOR_SIZE, SECTOR_SIZE)
      assert struct.unpack_from("<I", fsinfo, 0)[0] == 0x41615252
      assert struct.unpack_from("<I", fsinfo, 484)[0] == 0x61417272
      assert fsinfo[510:512] == b"\x55\xAA"

      # Walk root directory
      root_cluster = struct.unpack_from("<I", boot, 44)[0]
      root_entries = _parse_directory(img, root_cluster)
      assert "README.txt" in root_entries
      assert "Bookmarked" in root_entries
      assert "Routes" in root_entries

      # Verify README.txt is read-only and readable
      readme_attr, readme_cluster, readme_size = root_entries["README.txt"]
      assert readme_attr & ATTR_READ_ONLY
      readme_data = _read_cluster_chain(img, readme_cluster)[:readme_size]
      assert b"Bookmarked segments: 1" in readme_data
      assert b"Total segments: 2" in readme_data

      # Walk Bookmarked/2026-03-14/2026-03-14--09-15-00/2026-03-14--09-15-00--3/fcamera.hevc
      bm_attr, bm_cluster, _ = root_entries["Bookmarked"]
      assert bm_attr & ATTR_DIRECTORY
      bm_dates = _parse_directory(img, bm_cluster)
      assert "2026-03-14" in bm_dates
      bm_routes = _parse_directory(img, bm_dates["2026-03-14"][1])
      assert "2026-03-14--09-15-00" in bm_routes
      bm_segs = _parse_directory(img, bm_routes["2026-03-14--09-15-00"][1])
      assert "2026-03-14--09-15-00--3" in bm_segs
      assert "2026-03-14--09-15-00--4" not in bm_segs

      bm_files = _parse_directory(img, bm_segs["2026-03-14--09-15-00--3"][1])
      fcam_attr, fcam_cluster, fcam_size = bm_files["fcamera.hevc"]
      assert fcam_attr & ATTR_READ_ONLY
      assert fcam_size == len(fcam_bytes)
      assert _read_cluster_chain(img, fcam_cluster)[:fcam_size] == fcam_bytes

      qcam_attr, qcam_cluster, qcam_size = bm_files["qcamera.ts"]
      assert qcam_attr & ATTR_READ_ONLY
      assert qcam_size == len(qcam_bytes)
      assert _read_cluster_chain(img, qcam_cluster)[:qcam_size] == qcam_bytes

      # Walk Routes/ and verify both segments are present
      routes_dates = _parse_directory(img, root_entries["Routes"][1])
      routes_list = _parse_directory(img, routes_dates["2026-03-14"][1])
      all_segs = _parse_directory(img, routes_list["2026-03-14--09-15-00"][1])
      assert "2026-03-14--09-15-00--3" in all_segs
      assert "2026-03-14--09-15-00--4" in all_segs
      assert _read_fat_entry(img, qcam_cluster) == FAT32_EOC

      # Bookmarked/ and Routes/ must use distinct, non-cross-linked cluster chains
      routes_bm_files = _parse_directory(img, all_segs["2026-03-14--09-15-00--3"][1])
      routes_fcam_cluster = routes_bm_files["fcamera.hevc"][1]
      assert routes_fcam_cluster != fcam_cluster

  def test_virtual_fat32_exposes_validated_settings_backup_read_only(self):
    import json

    with tempfile.TemporaryDirectory() as tmp:
      backup_path = Path(tmp) / "settings_backup.json"
      valid_payload = {
        "schema_version": 1,
        "created_at": "2026-12-21T14:15:30Z",
        "openpilot_version": "0.9.9",
        "device_type": "tizi",
        "params": {
          "IsMetric": True,
          "GsmApn": "internet",
        },
      }
      backup_bytes = (json.dumps(valid_payload, indent=2) + "\n").encode("utf-8")
      backup_path.write_bytes(backup_bytes)

      tree = build_export_tree([], now=1773480000.0, settings_backup_path=backup_path)
      img = VirtualFat32Image(tree)
      boot = img.read(0, SECTOR_SIZE)
      root_cluster = struct.unpack_from("<I", boot, 44)[0]
      root_entries = _parse_directory(img, root_cluster)

      assert "Settings" in root_entries
      settings_attr, settings_cluster, _ = root_entries["Settings"]
      assert settings_attr & ATTR_DIRECTORY
      assert settings_attr & ATTR_READ_ONLY

      settings_files = _parse_directory(img, settings_cluster)
      assert "settings_backup.json" in settings_files
      file_attr, file_cluster, file_size = settings_files["settings_backup.json"]
      assert file_attr & ATTR_READ_ONLY
      assert file_size == len(backup_bytes)
      assert _read_cluster_chain(img, file_cluster)[:file_size] == backup_bytes

      # README.txt documents Settings/ folder
      _, readme_cluster, readme_size = root_entries["README.txt"]
      readme_text = _read_cluster_chain(img, readme_cluster)[:readme_size].decode("utf-8")
      assert "Settings/" in readme_text
      assert "settings_backup.json" in readme_text

      # Invalid/sensitive backup must NOT be exposed in USB Export Mode
      bad_payload = dict(valid_payload)
      bad_payload["params"] = {"DongleId": "secret-dongle"}
      backup_path.write_text(json.dumps(bad_payload), encoding="utf-8")
      tree_bad = build_export_tree([], now=1773480000.0, settings_backup_path=backup_path)
      img_bad = VirtualFat32Image(tree_bad)
      boot_bad = img_bad.read(0, SECTOR_SIZE)
      root_bad = _parse_directory(img_bad, struct.unpack_from("<I", boot_bad, 44)[0])
      assert "Settings" not in root_bad

  def test_read_fat_slice_parity_boundaries_and_unaligned_reads(self):
    # Build a tree with a multi-cluster directory (>100 long-name entries) and multi-cluster files
    ts = 1773480000.0
    root = ExportDirNode(name="", mtime=ts)
    big_dir = root.get_or_create_dir("ManySegments", mtime=ts)
    for i in range(60):
      big_dir.files.append(ExportFileNode(
        name=f"2026-03-14--09-15-00--{i:03d}_fcamera.hevc",
        size=CLUSTER_SIZE * 3 + 17 if i == 0 else (CLUSTER_SIZE if i % 2 == 0 else 512),
        mtime=ts,
        data=b"A" * 512 if i != 0 else None,
      ))
    img = VirtualFat32Image(root)

    # Materialize reference FAT32 table from the recorded chains
    boot = img.read(0, SECTOR_SIZE)
    fat_sectors = struct.unpack_from("<I", boot, 36)[0]
    fat_byte_len = fat_sectors * SECTOR_SIZE
    ref_entries = [0x0FFFFFF8, 0x0FFFFFFF]
    for start, end in zip(img._chain_starts, img._chain_ends, strict=True):
      assert start == len(ref_entries)
      for c in range(start, end):
        ref_entries.append(c + 1)
      ref_entries.append(FAT32_EOC)
    ref_fat = struct.pack(f"<{len(ref_entries)}I", *ref_entries)
    ref_fat += b"\x00" * (fat_byte_len - len(ref_fat))

    # Reserved clusters 0 & 1
    assert _read_fat_entry(img, 0) == 0x0FFFFFF8
    assert _read_fat_entry(img, 1) == 0x0FFFFFFF

    # Multi-cluster directory chain
    root_cluster = struct.unpack_from("<I", boot, 44)[0]
    root_entries = _parse_directory(img, root_cluster)
    big_dir_cluster = root_entries["ManySegments"][1]
    assert _read_fat_entry(img, big_dir_cluster) == big_dir_cluster + 1
    big_dir_entries = _parse_directory(img, big_dir_cluster)
    assert len(big_dir_entries) == 60 + 2  # 60 files + "." and ".."

    # Multi-cluster file chain (4 clusters)
    file0_cluster = big_dir_entries["2026-03-14--09-15-00--000_fcamera.hevc"][1]
    assert _read_fat_entry(img, file0_cluster) == file0_cluster + 1
    assert _read_fat_entry(img, file0_cluster + 1) == file0_cluster + 2
    assert _read_fat_entry(img, file0_cluster + 2) == file0_cluster + 3
    assert _read_fat_entry(img, file0_cluster + 3) == FAT32_EOC

    # FAT1 and FAT2 full byte-for-byte parity with reference table
    fat1_start = RESERVED_SECTORS * SECTOR_SIZE
    fat2_start = fat1_start + fat_byte_len
    fat1 = img.read(fat1_start, fat_byte_len)
    fat2 = img.read(fat2_start, fat_byte_len)
    assert fat1 == ref_fat
    assert fat2 == ref_fat

    # Unallocated tail zeros
    tail_off = img._next_cluster * 4
    assert img._read_fat_slice(tail_off, 4096) == b"\x00" * 4096
    assert img._read_fat_slice(tail_off + 1000, 13) == b"\x00" * 13

    # Unaligned byte offsets and lengths across reserved, chains, boundaries, and tail
    test_windows = [
      (0, 1),
      (1, 2),
      (3, 3),
      (5, 7),
      (big_dir_cluster * 4 - 1, 10),
      (file0_cluster * 4 + 2, 17),
      (tail_off - 3, 10),
      (tail_off - 1, 1),
      (tail_off - 2, 4096),
      (0, tail_off + 25),
    ]
    for off, length in test_windows:
      assert img._read_fat_slice(off, length) == ref_fat[off : off + length], f"mismatch at ({off}, {length})"

    # Read straddling the FAT1 -> FAT2 boundary
    cross_off = fat2_start - 11
    assert img.read(cross_off, 29) == ref_fat[-11:] + ref_fat[:18]

  def test_large_virtual_image_does_not_materialize_fat(self):
    # 256 x 64 MiB = 16 GiB of virtual video metadata
    seg_bytes = 64 * 1024 * 1024
    segs = []
    for i in range(256):
      route = f"2026-03-14--09-{i // 60:02d}-00"
      name = f"{route}--{i % 60}"
      p = Path(f"/fake/{name}")
      segs.append(DashcamSegment(
        name=name,
        route=route,
        segment_num=i % 60,
        date="2026-03-14",
        path=p,
        bookmarked=False,
        files=(DashcamFile(name="fcamera.hevc", path=p / "fcamera.hevc", size=seg_bytes, mtime=1773480000.0),),
      ))

    tracemalloc.start()
    try:
      tree = build_export_tree(segs, now=1773480000.0)
      img = VirtualFat32Image(tree)
      _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
      tracemalloc.stop()

    assert not hasattr(img, "_fat_entries")
    assert not hasattr(img, "_fat_bytes")
    assert peak_bytes < 10 * 1024 * 1024, f"peak RAM too high: {peak_bytes / (1024 * 1024):.2f} MiB"

    # Spot-check a 64 MiB (16,384-cluster) file chain
    first_file_ext = img._extents[-1]
    assert first_file_ext.cluster_count == seg_bytes // CLUSTER_SIZE
    start = first_file_ext.start_cluster
    mid = start + first_file_ext.cluster_count // 2
    end = start + first_file_ext.cluster_count - 1
    assert _read_fat_entry(img, start) == start + 1
    assert _read_fat_entry(img, mid) == mid + 1
    assert _read_fat_entry(img, end) == FAT32_EOC
    assert _read_fat_entry(img, end + 1) == 0


class TestUsbGadgetAndController(unittest.TestCase):
  def test_gadget_read_only_bind_and_restore_previous_gadget(self):
    with tempfile.TemporaryDirectory() as tmp:
      tmp_path = Path(tmp)
      configfs = tmp_path / "usb_gadget"
      udc_path = tmp_path / "udc"
      (udc_path / "a600000.dwc3").mkdir(parents=True)

      # Existing ADB gadget bound to the UDC
      prev_gadget = configfs / "g1"
      prev_gadget.mkdir(parents=True)
      (prev_gadget / "UDC").write_text("a600000.dwc3\n")

      gadget = UsbMassStorageGadget(gadget_root=configfs, udc_path=udc_path, serial_number="test123")
      backing = Path("/dev/nbd0")
      gadget.start(backing)

      assert (prev_gadget / "UDC").read_text().strip() == ""
      gdir = configfs / "openpilot_usb_export"
      assert (gdir / "UDC").read_text().strip() == "a600000.dwc3"
      assert (gdir / "functions" / "mass_storage.usb0" / "lun.0" / "ro").read_text().strip() == "1"
      assert (gdir / "functions" / "mass_storage.usb0" / "lun.0" / "removable").read_text().strip() == "1"
      assert (gdir / "functions" / "mass_storage.usb0" / "lun.0" / "file").read_text().strip() == "/dev/nbd0"

      gadget.stop()
      assert not (gdir / "configs" / "c.1" / "mass_storage.usb0").exists()
      assert (prev_gadget / "UDC").read_text().strip() == "a600000.dwc3"

  def test_controller_blocks_onroad_and_chestnut(self):
    with tempfile.TemporaryDirectory() as tmp:
      params = FakeParams({"IsOffroad": False, "AdbEnabled": True})
      ctrl = UsbExportController(
        params=params,
        log_root=tmp,
        gadget=mock.MagicMock(),
        is_chestnut_on_primary_fn=lambda: False,
        backing_factory=FakeBackingDevice,
      )
      with self.assertRaisesRegex(RuntimeError, "offroad"):
        ctrl.start()
      assert params.get_bool("AdbEnabled") is True
      assert params.get_bool("UsbExportMode") is False
      status = parse_usb_export_status(params.get(USB_EXPORT_STATUS_PARAM))
      assert status.state == "error"
      assert status.error is not None and "offroad" in status.error

      params.put_bool("IsOffroad", True)
      ctrl_chestnut = UsbExportController(
        params=params,
        log_root=tmp,
        gadget=mock.MagicMock(),
        is_chestnut_on_primary_fn=lambda: True,
        backing_factory=FakeBackingDevice,
      )
      with self.assertRaisesRegex(RuntimeError, "USB accessory"):
        ctrl_chestnut.start()
      assert ctrl_chestnut.error is not None
      assert "Chestnut" not in ctrl_chestnut.error
      assert params.get_bool("AdbEnabled") is True
      assert params.get_bool("UsbExportMode") is False
      status = parse_usb_export_status(params.get(USB_EXPORT_STATUS_PARAM))
      assert status.state == "error"
      assert status.error is not None and "USB accessory" in status.error

  def test_controller_suspends_and_restores_adb(self):
    with tempfile.TemporaryDirectory() as tmp:
      params = FakeParams({"IsOffroad": True, "AdbEnabled": True})
      gadget = mock.MagicMock()
      ctrl = UsbExportController(
        params=params,
        log_root=tmp,
        gadget=gadget,
        is_chestnut_on_primary_fn=lambda: False,
        usb_host_connected_fn=lambda: True,
        backing_factory=FakeBackingDevice,
      )
      ctrl.start()
      assert ctrl.active is True
      assert ctrl.host_connected is True
      assert params.get_bool("UsbExportMode") is True
      assert params.get_bool("AdbEnabled") is False
      assert params.get(USB_EXPORT_STATUS_PARAM) == "ready:0:0:0"
      gadget.start.assert_called_once()

      ctrl.stop()
      assert ctrl.active is False
      assert params.get_bool("UsbExportMode") is False
      assert params.get_bool("AdbEnabled") is True
      assert params.get(USB_EXPORT_STATUS_PARAM) is None
      gadget.stop.assert_called_once()

  def test_controller_rollback_restores_adb_on_gadget_error(self):
    with tempfile.TemporaryDirectory() as tmp:
      params = FakeParams({"IsOffroad": True, "AdbEnabled": True})
      gadget = mock.MagicMock()
      gadget.start.side_effect = RuntimeError("UDC busy")
      ctrl = UsbExportController(
        params=params,
        log_root=tmp,
        gadget=gadget,
        is_chestnut_on_primary_fn=lambda: False,
        backing_factory=FakeBackingDevice,
      )
      with self.assertRaisesRegex(RuntimeError, "UDC busy"):
        ctrl.start()
      assert ctrl.active is False
      assert params.get_bool("UsbExportMode") is False
      assert params.get_bool("AdbEnabled") is True
      assert params.get(USB_EXPORT_STATUS_PARAM) == "error:UDC busy"

  def test_status_formatting_and_parsing(self):
    summary = ExportSummary(segment_count=12, bookmarked_count=3, file_count=28, total_bytes=1024)
    ready_raw = format_usb_export_ready_status(summary)
    assert ready_raw == "ready:12:3:28"
    parsed_ready = parse_usb_export_status(ready_raw)
    assert parsed_ready.state == "ready"
    assert parsed_ready.summary is not None
    assert parsed_ready.summary.segment_count == 12
    assert parsed_ready.summary.bookmarked_count == 3
    assert parsed_ready.summary.file_count == 28

    err_raw = format_usb_export_error_status("line 1\nline 2")
    assert err_raw == "error:line 1 line 2"
    parsed_err = parse_usb_export_status(err_raw)
    assert parsed_err.state == "error"
    assert parsed_err.error == "line 1 line 2"

    assert parse_usb_export_status(USB_EXPORT_STATUS_STARTING).state == "starting"
    assert parse_usb_export_status(None).state == "idle"
    assert parse_usb_export_status("").state == "idle"

  def test_usb_exportd_publishes_error_before_clearing_mode(self):
    params = FakeParams({"IsOffroad": True, "UsbExportMode": True})

    fake_gadget = mock.MagicMock()
    fake_gadget.start.side_effect = RuntimeError("NBD init failed")

    with (
      tempfile.TemporaryDirectory() as tmp,
      mock.patch.object(usb_exportd, "Params", return_value=params),
      mock.patch.object(usb_exportd.Paths, "log_root", return_value=tmp),
      mock.patch.object(usb_exportd, "UsbMassStorageGadget", return_value=fake_gadget),
      mock.patch.object(usb_exportd.signal, "signal"),
      mock.patch("openpilot.system.hardware.usb_export.chestnut_on_primary_usb", return_value=False),
      mock.patch("openpilot.system.hardware.usb_export.NbdBackingDevice.start", return_value=Path("/dev/nbd0")),
      mock.patch("openpilot.system.hardware.usb_export.NbdBackingDevice.stop"),
    ):
      usb_exportd.main()

    assert params.get_bool("UsbExportMode") is False
    assert params.get(USB_EXPORT_STATUS_PARAM) == "error:NBD init failed"
    err_idx = params.events.index((USB_EXPORT_STATUS_PARAM, "error:NBD init failed"))
    clear_idx = params.events.index(("UsbExportMode", False))
    assert err_idx < clear_idx


class TestUsbHelpers(unittest.TestCase):
  def test_get_udc_name_prefers_primary_controller(self):
    with tempfile.TemporaryDirectory() as tmp:
      udc = Path(tmp)
      (udc / "a800000.dwc3").mkdir()
      (udc / "a600000.dwc3").mkdir()
      assert usb.get_udc_name(udc) == "a600000.dwc3"

  def test_chestnut_on_primary_usb(self):
    with tempfile.TemporaryDirectory() as tmp:
      sysfs = Path(tmp)
      primary_dev = sysfs / "a600000.ssusb" / "usb1" / "1-1"
      primary_dev.mkdir(parents=True)
      (primary_dev / "idVendor").write_text("3801")
      (primary_dev / "idProduct").write_text("0001")

      secondary_dev = sysfs / "a800000.ssusb" / "usb2" / "2-1"
      secondary_dev.mkdir(parents=True)
      (secondary_dev / "idVendor").write_text("3801")
      (secondary_dev / "idProduct").write_text("0001")

      with mock.patch.object(usb, "usb_devices", return_value=[secondary_dev]):
        assert usb.chestnut_on_primary_usb() is False

      with mock.patch.object(usb, "usb_devices", return_value=[secondary_dev, primary_dev]):
        assert usb.chestnut_on_primary_usb() is True


class TestParamsKeysAndBookmarkCopy(unittest.TestCase):
  def test_usb_export_param_is_transient_and_cleared_on_boot_and_onroad(self):
    repo_root = Path(__file__).resolve().parents[4]
    params_keys_h = (repo_root / "openpilot" / "common" / "params_keys.h").read_text()
    for key, expected_type in (("UsbExportMode", "BOOL"), ("UsbExportStatus", "STRING")):
      assert f'"{key}"' in params_keys_h
      line = next(l for l in params_keys_h.splitlines() if f'"{key}"' in l)
      assert "CLEAR_ON_MANAGER_START" in line
      assert "CLEAR_ON_ONROAD_TRANSITION" in line
      assert "CLEAR_ON_IGNITION_ON" in line
      assert expected_type in line
      assert "PERSISTENT" not in line

  def test_unpaired_bookmark_event_references_usb_export(self):
    repo_root = Path(__file__).resolve().parents[4]
    events_py = (repo_root / "openpilot" / "selfdrive" / "selfdrived" / "events.py").read_text()
    idx = events_py.index("EventName.userBookmarkNotPaired")
    snippet = events_py[idx : idx + 220]
    assert "USB export" in snippet
    assert "comma connect" in snippet
    assert "pair to connect\\nto view" not in snippet

  def test_usb_exportd_is_executable(self):
    repo_root = Path(__file__).resolve().parents[4]
    daemon_path = repo_root / "openpilot" / "system" / "hardware" / "usb_exportd.py"
    assert os.access(daemon_path, os.X_OK)
