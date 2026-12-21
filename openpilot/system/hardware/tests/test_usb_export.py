import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openpilot.common.hardware import usb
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
  UsbExportController,
  UsbMassStorageGadget,
  VirtualFat32Image,
  build_export_tree,
  scan_dashcam_segments,
)


class FakeParams:
  def __init__(self, initial: dict[str, bool] | None = None):
    self.data: dict[str, bool] = dict(initial or {})

  def get_bool(self, key: str, block: bool = False) -> bool:
    return bool(self.data.get(key, False))

  def put_bool(self, key: str, val: bool, block: bool = False) -> None:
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

      params.put_bool("IsOffroad", True)
      ctrl_chestnut = UsbExportController(
        params=params,
        log_root=tmp,
        gadget=mock.MagicMock(),
        is_chestnut_on_primary_fn=lambda: True,
        backing_factory=FakeBackingDevice,
      )
      with self.assertRaisesRegex(RuntimeError, "Chestnut"):
        ctrl_chestnut.start()
      assert params.get_bool("AdbEnabled") is True
      assert params.get_bool("UsbExportMode") is False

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
      gadget.start.assert_called_once()

      ctrl.stop()
      assert ctrl.active is False
      assert params.get_bool("UsbExportMode") is False
      assert params.get_bool("AdbEnabled") is True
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
    assert '"UsbExportMode"' in params_keys_h
    line = next(l for l in params_keys_h.splitlines() if '"UsbExportMode"' in l)
    assert "CLEAR_ON_MANAGER_START" in line
    assert "CLEAR_ON_ONROAD_TRANSITION" in line
    assert "CLEAR_ON_IGNITION_ON" in line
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
