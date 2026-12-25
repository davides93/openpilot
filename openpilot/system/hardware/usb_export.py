from __future__ import annotations

import bisect
import datetime
import errno
import fcntl
import logging
import os
import re
import socket
import struct
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from openpilot.common.hardware.usb import UDC_PATH, chestnut_on_primary_usb, get_udc_name, usb_host_connected
from openpilot.common.settings_backup import (
  BACKUP_FILENAME,
  MAX_BACKUP_BYTES,
  USB_EXPORT_SETTINGS_DIR,
  SettingsBackupError,
  get_backup_path,
  validate_backup_bytes,
)
from openpilot.system.loggerd.xattr_cache import getxattr

logger = logging.getLogger(__name__)

# Video filenames produced by encoderd (openpilot/system/loggerd/loggerd.h:L98-L160)
DASHCAM_FILENAMES: tuple[str, ...] = (
  "fcamera.hevc",
  "ecamera.hevc",
  "dcamera.hevc",
  "qcamera.ts",
)

PRESERVE_ATTR_NAME = "user.preserve"
PRESERVE_ATTR_VALUE = b"1"
NON_SEGMENT_DIRS = frozenset({"boot", "crash"})

# Linux USB ConfigFS Mass Storage Gadget defaults
CONFIGFS_GADGET_ROOT = Path("/sys/kernel/config/usb_gadget")
USB_EXPORT_GADGET_NAME = "openpilot_usb_export"
USB_VENDOR_ID = "0x1d6b"   # Linux Foundation
USB_PRODUCT_ID = "0x0104"  # Multifunction Composite / Mass Storage Gadget
USB_BCD_DEVICE = "0x0100"
USB_BCD_USB = "0x0200"

# Virtual FAT32 geometry constants
VOLUME_LABEL = "OPENPILOT  "
SECTOR_SIZE = 512
SECTORS_PER_CLUSTER = 8  # 4 KiB clusters
CLUSTER_SIZE = SECTOR_SIZE * SECTORS_PER_CLUSTER
RESERVED_SECTORS = 32
NUM_FATS = 2
MIN_FAT32_CLUSTERS = 65525
FAT32_EOC = 0x0FFFFFFF
ATTR_READ_ONLY = 0x01
ATTR_VOLUME_ID = 0x08
ATTR_DIRECTORY = 0x10
ATTR_ARCHIVE = 0x20
ATTR_LFN = 0x0F

# Linux NBD ioctl & protocol constants (include/uapi/linux/nbd.h)
NBD_SET_SOCK = 0xAB00
NBD_SET_BLKSIZE = 0xAB01
NBD_SET_SIZE = 0xAB02
NBD_DO_IT = 0xAB03
NBD_CLEAR_SOCK = 0xAB04
NBD_CLEAR_QUE = 0xAB05
NBD_SET_SIZE_BLOCKS = 0xAB07
NBD_DISCONNECT = 0xAB08
NBD_SET_FLAGS = 0xAB0A
NBD_FLAG_HAS_FLAGS = 1 << 0
NBD_FLAG_READ_ONLY = 1 << 1
NBD_REQUEST_MAGIC = 0x25609513
NBD_REPLY_MAGIC = 0x67446698
NBD_CMD_READ = 0
NBD_CMD_WRITE = 1
NBD_CMD_DISC = 2
NBD_CMD_FLUSH = 3
NBD_CMD_TRIM = 4

_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})--")

USB_EXPORT_STATUS_PARAM = "UsbExportStatus"
USB_EXPORT_STATUS_STARTING = "starting"
USB_EXPORT_STATUS_READY_PREFIX = "ready:"
USB_EXPORT_STATUS_ERROR_PREFIX = "error:"
USB_ACCESSORY_BLOCKED_MSG = "Disconnect the USB accessory from the primary USB-C port before using USB Export Mode."


class ParamsLike(Protocol):
  def get(self, key: str, block: bool = False) -> Any: ...
  def put(self, key: str, dat: Any, block: bool = False) -> None: ...
  def remove(self, key: str) -> None: ...
  def get_bool(self, key: str, block: bool = False) -> bool: ...
  def put_bool(self, key: str, val: bool, block: bool = False) -> None: ...


@dataclass(frozen=True)
class UsbExportStatus:
  state: Literal["idle", "starting", "ready", "error"]
  summary: ExportSummary | None = None
  error: str | None = None


def format_usb_export_ready_status(summary: ExportSummary) -> str:
  return f"{USB_EXPORT_STATUS_READY_PREFIX}{summary.segment_count}:{summary.bookmarked_count}:{summary.file_count}"


def format_usb_export_error_status(message: str) -> str:
  cleaned = " ".join(part.strip() for part in str(message).splitlines() if part.strip())
  return f"{USB_EXPORT_STATUS_ERROR_PREFIX}{cleaned or 'USB export failed.'}"


def parse_usb_export_status(raw: str | bytes | None) -> UsbExportStatus:
  if raw is None:
    return UsbExportStatus(state="idle")
  text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
  text = text.strip()
  if not text:
    return UsbExportStatus(state="idle")
  if text == USB_EXPORT_STATUS_STARTING:
    return UsbExportStatus(state="starting")
  if text.startswith(USB_EXPORT_STATUS_READY_PREFIX):
    parts = text[len(USB_EXPORT_STATUS_READY_PREFIX):].split(":")
    if len(parts) == 3:
      try:
        seg_count, bm_count, file_count = (int(p) for p in parts)
        return UsbExportStatus(
          state="ready",
          summary=ExportSummary(
            segment_count=seg_count,
            bookmarked_count=bm_count,
            file_count=file_count,
            total_bytes=0,
          ),
        )
      except ValueError:
        pass
    return UsbExportStatus(state="starting")
  if text.startswith(USB_EXPORT_STATUS_ERROR_PREFIX):
    msg = text[len(USB_EXPORT_STATUS_ERROR_PREFIX):].strip() or "USB export failed."
    return UsbExportStatus(state="error", error=msg)
  return UsbExportStatus(state="idle")


@dataclass(frozen=True)
class DashcamFile:
  name: str
  path: Path
  size: int
  mtime: float


@dataclass(frozen=True)
class DashcamSegment:
  name: str
  route: str
  segment_num: int
  date: str
  path: Path
  bookmarked: bool
  files: tuple[DashcamFile, ...]


@dataclass
class ExportFileNode:
  name: str
  size: int
  mtime: float
  source_path: Path | None = None
  data: bytes | None = None


@dataclass
class ExportDirNode:
  name: str
  mtime: float = 0.0
  dirs: dict[str, ExportDirNode] = field(default_factory=dict)
  files: list[ExportFileNode] = field(default_factory=list)

  def get_or_create_dir(self, name: str, mtime: float = 0.0) -> ExportDirNode:
    if name not in self.dirs:
      self.dirs[name] = ExportDirNode(name=name, mtime=mtime)
    return self.dirs[name]


@dataclass(frozen=True)
class ExportSummary:
  segment_count: int
  bookmarked_count: int
  file_count: int
  total_bytes: int


def is_segment_preserved(segment_path: Path) -> bool:
  try:
    return getxattr(str(segment_path), PRESERVE_ATTR_NAME) == PRESERVE_ATTR_VALUE
  except OSError:
    return False


def _extract_segment_date(route_name: str, fallback_mtime: float) -> str:
  if match := _DATE_PREFIX_RE.match(route_name):
    return match.group(1)
  return datetime.datetime.fromtimestamp(fallback_mtime, tz=datetime.UTC).strftime("%Y-%m-%d")


def scan_dashcam_segments(log_root: Path | str) -> list[DashcamSegment]:
  """Scan log_root for completed dashcam segments containing video files."""
  root = Path(log_root)
  if not root.is_dir():
    return []

  segments: list[DashcamSegment] = []
  try:
    entries = sorted(root.iterdir(), key=lambda p: p.name)
  except OSError:
    return []

  for seg_dir in entries:
    if not seg_dir.is_dir() or seg_dir.name.startswith(".") or seg_dir.name in NON_SEGMENT_DIRS:
      continue

    route_name, sep, seg_str = seg_dir.name.rpartition("--")
    if not sep or not route_name:
      continue
    try:
      seg_num = int(seg_str)
    except ValueError:
      continue

    try:
      dir_entries = list(seg_dir.iterdir())
    except OSError:
      continue

    # Never expose in-progress segments that still hold a .lock file
    if any(p.name.endswith(".lock") for p in dir_entries):
      continue

    files_by_name = {p.name: p for p in dir_entries if p.is_file()}
    video_files: list[DashcamFile] = []
    earliest_mtime: float | None = None
    for filename in DASHCAM_FILENAMES:
      fpath = files_by_name.get(filename)
      if fpath is None:
        continue
      try:
        st = fpath.stat()
      except OSError:
        continue
      if st.st_size <= 0 or st.st_size > 0xFFFFFFFF:
        continue
      video_files.append(DashcamFile(name=filename, path=fpath, size=st.st_size, mtime=st.st_mtime))
      if earliest_mtime is None or st.st_mtime < earliest_mtime:
        earliest_mtime = st.st_mtime

    if not video_files:
      continue

    if earliest_mtime is None:
      earliest_mtime = seg_dir.stat().st_mtime

    segments.append(DashcamSegment(
      name=seg_dir.name,
      route=route_name,
      segment_num=seg_num,
      date=_extract_segment_date(route_name, earliest_mtime),
      path=seg_dir,
      bookmarked=is_segment_preserved(seg_dir),
      files=tuple(video_files),
    ))

  return segments


def summarize_segments(segments: list[DashcamSegment]) -> ExportSummary:
  bookmarked = sum(1 for s in segments if s.bookmarked)
  file_count = sum(len(s.files) for s in segments)
  total_bytes = sum(f.size for s in segments for f in s.files)
  return ExportSummary(
    segment_count=len(segments),
    bookmarked_count=bookmarked,
    file_count=file_count,
    total_bytes=total_bytes,
  )


def _load_validated_settings_backup_for_export(settings_backup_path: Path | str | None) -> tuple[bytes, float] | None:
  if settings_backup_path is None:
    return None
  p = Path(settings_backup_path)
  try:
    st = p.stat()
    if not p.is_file() or st.st_size <= 0 or st.st_size > MAX_BACKUP_BYTES:
      return None
    raw = p.read_bytes()
    validate_backup_bytes(raw, path=p)
    return raw, st.st_mtime
  except (OSError, SettingsBackupError):
    return None


def build_export_tree(
  segments: list[DashcamSegment],
  now: float | None = None,
  settings_backup_path: Path | str | None = None,
) -> ExportDirNode:
  """Build a read-only virtual directory tree organized by Bookmarked/, Routes/, and Settings/."""
  ts = datetime.datetime.now(datetime.UTC).timestamp() if now is None else now
  root = ExportDirNode(name="", mtime=ts)

  summary = summarize_segments(segments)
  backup_export = _load_validated_settings_backup_for_export(settings_backup_path)
  readme_lines = [
    "openpilot Dashcam USB Export (Read-Only)",
    "========================================",
    "",
    "This drive is mounted strictly read-only to protect your device's recordings.",
    "Copy the video files you need to your computer, then safely eject this drive",
    "before exiting USB Export Mode on your comma device.",
    "",
    f"Total segments: {summary.segment_count}",
    f"Bookmarked segments: {summary.bookmarked_count}",
    f"Video files: {summary.file_count}",
    f"Settings backup: {'Included' if backup_export is not None else 'Not found'}",
    "",
    "Folders:",
    "  Bookmarked/ - Segments saved with a driver bookmark (user.preserve)",
    "  Routes/     - All recorded segments organized by date and route",
    f"  {USB_EXPORT_SETTINGS_DIR}/   - Local settings backup ({BACKUP_FILENAME}, if created)",
    "",
    "Camera files:",
    "  fcamera.hevc - Narrow road camera",
    "  ecamera.hevc - Wide road camera",
    "  dcamera.hevc - Cabin camera (if enabled)",
    "  qcamera.ts   - Low-resolution road preview (with audio if enabled)",
    "",
  ]
  readme_text = "\n".join(readme_lines).encode()
  root.files.append(ExportFileNode(name="README.txt", size=len(readme_text), mtime=ts, data=readme_text))

  bookmarked_root = root.get_or_create_dir("Bookmarked", mtime=ts)
  routes_root = root.get_or_create_dir("Routes", mtime=ts)

  if backup_export is not None:
    backup_bytes, backup_mtime = backup_export
    settings_root = root.get_or_create_dir(USB_EXPORT_SETTINGS_DIR, mtime=backup_mtime)
    settings_root.files.append(ExportFileNode(
      name=BACKUP_FILENAME,
      size=len(backup_bytes),
      mtime=backup_mtime,
      data=backup_bytes,
    ))

  for seg in segments:
    seg_mtime = seg.files[0].mtime if seg.files else ts
    date_dir = routes_root.get_or_create_dir(seg.date, mtime=seg_mtime)
    route_dir = date_dir.get_or_create_dir(seg.route, mtime=seg_mtime)
    seg_dir = route_dir.get_or_create_dir(seg.name, mtime=seg_mtime)
    for f in seg.files:
      seg_dir.files.append(ExportFileNode(name=f.name, size=f.size, mtime=f.mtime, source_path=f.path))

    if seg.bookmarked:
      bm_date = bookmarked_root.get_or_create_dir(seg.date, mtime=seg_mtime)
      bm_route = bm_date.get_or_create_dir(seg.route, mtime=seg_mtime)
      bm_seg = bm_route.get_or_create_dir(seg.name, mtime=seg_mtime)
      for f in seg.files:
        bm_seg.files.append(ExportFileNode(name=f.name, size=f.size, mtime=f.mtime, source_path=f.path))

  return root


def _encode_dos_datetime(ts: float) -> tuple[int, int]:
  dt = datetime.datetime.fromtimestamp(max(ts, 315532800.0), tz=datetime.UTC)
  year = min(max(dt.year, 1980), 2107)
  dos_date = ((year - 1980) << 9) | (dt.month << 5) | dt.day
  dos_time = (dt.hour << 11) | (dt.minute << 5) | (dt.second // 2)
  return dos_time, dos_date


def _lfn_checksum(short_name: bytes) -> int:
  checksum = 0
  for b in short_name:
    checksum = (((checksum & 1) << 7) + (checksum >> 1) + b) & 0xFF
  return checksum


def _make_short_name(long_name: str, used: set[bytes]) -> tuple[bytes, bool]:
  """Generate a unique 11-byte FAT 8.3 short name and return (short_name, needs_lfn)."""
  clean = long_name.strip().lstrip(".")
  stem, dot, ext = clean.rpartition(".") if "." in clean else (clean, "", "")
  if not stem and dot:
    stem, ext = ext, ""

  def _sanitize(s: str) -> str:
    return "".join(c for c in s.upper() if c.isalnum() or c in "_-$!#%&{}@`'^()")

  s_stem = _sanitize(stem) or "FILE"
  s_ext = _sanitize(ext)[:3]

  simple_valid = (
    1 <= len(stem) <= 8
    and len(ext) <= 3
    and stem == s_stem
    and ext == s_ext
    and long_name == (f"{s_stem}.{s_ext}" if s_ext else s_stem)
  )
  if simple_valid:
    candidate = f"{s_stem:<8}{s_ext:<3}".encode("ascii")
    if candidate not in used:
      used.add(candidate)
      return candidate, False

  for idx in range(1, 1000000):
    suffix = f"~{idx}"
    prefix = s_stem[: max(1, 8 - len(suffix))]
    candidate = f"{prefix + suffix:<8}{s_ext:<3}".encode("ascii")
    if candidate not in used:
      used.add(candidate)
      return candidate, True

  raise RuntimeError(f"Could not generate unique short name for {long_name}")


def _build_lfn_entries(long_name: str, short_name: bytes) -> bytes:
  checksum = _lfn_checksum(short_name)
  encoded = long_name.encode("utf-16-le")
  code_units = [struct.unpack_from("<H", encoded, i)[0] for i in range(0, len(encoded), 2)]
  num_entries = (len(code_units) + 12) // 13
  entries = bytearray()
  for seq in range(num_entries, 0, -1):
    start = (seq - 1) * 13
    chunk = code_units[start : start + 13]
    if len(chunk) < 13:
      chunk.append(0x0000)
      chunk.extend([0xFFFF] * (13 - len(chunk)))
    order = seq | (0x40 if seq == num_entries else 0)
    entries += struct.pack(
      "<B5HBBB6HH2H",
      order,
      *chunk[0:5],
      ATTR_LFN,
      0,
      checksum,
      *chunk[5:11],
      0,
      *chunk[11:13],
    )
  return bytes(entries)


def _build_dir_entry(short_name: bytes, attr: int, first_cluster: int, size: int, mtime: float) -> bytes:
  dos_time, dos_date = _encode_dos_datetime(mtime)
  return struct.pack(
    "<11sBBBHHHHHHHL",
    short_name,
    attr,
    0,
    0,
    dos_time,
    dos_date,
    dos_date,
    (first_cluster >> 16) & 0xFFFF,
    dos_time,
    dos_date,
    first_cluster & 0xFFFF,
    size,
  )


@dataclass(frozen=True)
class _ClusterExtent:
  start_cluster: int
  cluster_count: int
  size: int
  source_path: Path | None = None
  data: bytes | None = None


class VirtualFat32Image:
  """Read-only virtual FAT32 filesystem image backed directly by on-disk dashcam files."""

  def __init__(self, root: ExportDirNode, volume_label: str = VOLUME_LABEL):
    self._volume_label = volume_label.encode("ascii", errors="ignore")[:11].ljust(11, b" ")
    self._dir_clusters: dict[int, bytes] = {}
    self._extents: list[_ClusterExtent] = []
    self._extent_starts: list[int] = []
    self._next_cluster: int = 2  # clusters 0 & 1 reserved
    self._chain_starts: list[int] = []
    self._chain_ends: list[int] = []

    self._build_layout(root)

  def _alloc_chain(self, cluster_count: int) -> int:
    if cluster_count <= 0:
      return 0
    first = self._next_cluster
    last = first + cluster_count - 1
    self._chain_starts.append(first)
    self._chain_ends.append(last)
    self._next_cluster = last + 1
    return first

  def _measure_dir_entries(self, node: ExportDirNode, is_root: bool) -> int:
    used: set[bytes] = set()
    # volume label for root, or "." and ".." for subdirs
    count = 1 if is_root else 2
    for d in sorted(node.dirs.values(), key=lambda x: x.name):
      _, needs_lfn = _make_short_name(d.name, used)
      if needs_lfn:
        count += (len(d.name) + 12) // 13
      count += 1
    for f in sorted(node.files, key=lambda x: x.name):
      _, needs_lfn = _make_short_name(f.name, used)
      if needs_lfn:
        count += (len(f.name) + 12) // 13
      count += 1
    return max(1, (count * 32 + CLUSTER_SIZE - 1) // CLUSTER_SIZE)

  def _build_layout(self, root: ExportDirNode) -> None:
    dir_first_cluster: dict[int, int] = {}

    def _reserve_dirs(node: ExportDirNode, is_root: bool) -> None:
      clusters_needed = self._measure_dir_entries(node, is_root)
      dir_first_cluster[id(node)] = self._alloc_chain(clusters_needed)
      for child in sorted(node.dirs.values(), key=lambda x: x.name):
        _reserve_dirs(child, is_root=False)

    _reserve_dirs(root, is_root=True)

    def _populate_dir(node: ExportDirNode, parent_cluster: int, is_root: bool) -> None:
      first_cluster = dir_first_cluster[id(node)]
      used: set[bytes] = set()
      buf = bytearray()

      if is_root:
        buf += _build_dir_entry(self._volume_label, ATTR_VOLUME_ID, 0, 0, node.mtime)
      else:
        buf += _build_dir_entry(b".          ", ATTR_DIRECTORY, first_cluster, 0, node.mtime)
        buf += _build_dir_entry(b"..         ", ATTR_DIRECTORY, parent_cluster, 0, node.mtime)

      for child in sorted(node.dirs.values(), key=lambda x: x.name):
        child_cluster = dir_first_cluster[id(child)]
        short_name, needs_lfn = _make_short_name(child.name, used)
        if needs_lfn:
          buf += _build_lfn_entries(child.name, short_name)
        buf += _build_dir_entry(short_name, ATTR_DIRECTORY | ATTR_READ_ONLY, child_cluster, 0, child.mtime)

      for fnode in sorted(node.files, key=lambda x: x.name):
        n_clusters = (fnode.size + CLUSTER_SIZE - 1) // CLUSTER_SIZE
        f_cluster = self._alloc_chain(n_clusters) if n_clusters > 0 else 0
        if n_clusters > 0:
          self._extents.append(_ClusterExtent(
            start_cluster=f_cluster,
            cluster_count=n_clusters,
            size=fnode.size,
            source_path=fnode.source_path,
            data=fnode.data,
          ))
          self._extent_starts.append(f_cluster)

        short_name, needs_lfn = _make_short_name(fnode.name, used)
        if needs_lfn:
          buf += _build_lfn_entries(fnode.name, short_name)
        buf += _build_dir_entry(short_name, ATTR_ARCHIVE | ATTR_READ_ONLY, f_cluster, fnode.size, fnode.mtime)

      # Pad directory payload to cluster boundary and split across its allocated chain
      total_dir_clusters = (len(buf) + CLUSTER_SIZE - 1) // CLUSTER_SIZE or 1
      buf.extend(b"\x00" * (total_dir_clusters * CLUSTER_SIZE - len(buf)))
      for idx in range(total_dir_clusters):
        self._dir_clusters[first_cluster + idx] = bytes(buf[idx * CLUSTER_SIZE : (idx + 1) * CLUSTER_SIZE])

      for child in sorted(node.dirs.values(), key=lambda x: x.name):
        _populate_dir(child, parent_cluster=0 if is_root else first_cluster, is_root=False)

    _populate_dir(root, parent_cluster=0, is_root=True)

    used_data_clusters = self._next_cluster - 2
    self._total_clusters = max(used_data_clusters, MIN_FAT32_CLUSTERS)
    self._fat_sectors = ((self._total_clusters + 2) * 4 + SECTOR_SIZE - 1) // SECTOR_SIZE
    self._data_start_sector = RESERVED_SECTORS + NUM_FATS * self._fat_sectors
    self._total_sectors = self._data_start_sector + self._total_clusters * SECTORS_PER_CLUSTER
    self._total_size = self._total_sectors * SECTOR_SIZE
    self._root_cluster = dir_first_cluster[id(root)]

    self._boot_sector = self._build_boot_sector()
    self._fsinfo_sector = self._build_fsinfo_sector()

  def _build_boot_sector(self) -> bytes:
    sector = bytearray(SECTOR_SIZE)
    struct.pack_into(
      "<3s8sHBHBHHBHHHLL",
      sector,
      0,
      b"\xeb\x58\x90",
      b"OPENPILT",
      SECTOR_SIZE,
      SECTORS_PER_CLUSTER,
      RESERVED_SECTORS,
      NUM_FATS,
      0,
      0,
      0xF8,
      0,
      63,
      255,
      0,
      self._total_sectors,
    )
    struct.pack_into(
      "<LHHLHH12sBBBL11s8s",
      sector,
      36,
      self._fat_sectors,
      0,
      0,
      self._root_cluster,
      1,  # FSInfo sector
      6,  # Backup boot sector
      b"\x00" * 12,
      0x80,
      0,
      0x29,
      0x4F504443,  # Volume serial 'OPDC'
      self._volume_label,
      b"FAT32   ",
    )
    sector[510] = 0x55
    sector[511] = 0xAA
    return bytes(sector)

  def _build_fsinfo_sector(self) -> bytes:
    sector = bytearray(SECTOR_SIZE)
    struct.pack_into("<L", sector, 0, 0x41615252)
    struct.pack_into("<L", sector, 484, 0x61417272)
    free_clusters = max(0, self._total_clusters - (self._next_cluster - 2))
    struct.pack_into("<LL", sector, 488, free_clusters, 0xFFFFFFFF)
    sector[510] = 0x55
    sector[511] = 0xAA
    return bytes(sector)

  @property
  def total_size(self) -> int:
    return self._total_size

  @property
  def total_sectors(self) -> int:
    return self._total_sectors

  @property
  def data_start_sector(self) -> int:
    return self._data_start_sector

  def _read_fat_slice(self, fat_offset: int, length: int) -> bytes:
    if length <= 0:
      return b""
    first_cluster = fat_offset // 4
    if first_cluster >= self._next_cluster:
      return b"\x00" * length

    last_cluster = (fat_offset + length - 1) // 4
    end_cluster = min(last_cluster, self._next_cluster - 1)
    entries: list[int] = []

    cluster = first_cluster
    if cluster == 0:
      entries.append(0x0FFFFFF8)
      cluster += 1
    if cluster == 1 and cluster <= end_cluster:
      entries.append(0x0FFFFFFF)
      cluster += 1

    if cluster <= end_cluster:
      chain_idx = bisect.bisect_right(self._chain_starts, cluster) - 1
      num_chains = len(self._chain_starts)
      while cluster <= end_cluster:
        if 0 <= chain_idx < num_chains:
          c_start = self._chain_starts[chain_idx]
          c_end = self._chain_ends[chain_idx]
          if cluster < c_start:
            gap_end = min(end_cluster, c_start - 1)
            entries.extend([0] * (gap_end - cluster + 1))
            cluster = gap_end + 1
            continue
          if cluster <= c_end:
            span_end = min(end_cluster, c_end)
            if span_end < c_end:
              entries.extend(range(cluster + 1, span_end + 2))
            else:
              if cluster < c_end:
                entries.extend(range(cluster + 1, c_end + 1))
              entries.append(FAT32_EOC)
            cluster = span_end + 1
            chain_idx += 1
            continue
          chain_idx += 1
        else:
          if chain_idx < 0 and num_chains > 0:
            chain_idx = 0
            continue
          entries.extend([0] * (end_cluster - cluster + 1))
          break

    raw = struct.pack(f"<{len(entries)}I", *entries)
    lead = fat_offset - first_cluster * 4
    chunk = raw[lead : lead + length]
    if len(chunk) < length:
      return chunk + b"\x00" * (length - len(chunk))
    return chunk

  def _read_data_region(self, data_offset: int, length: int) -> bytes:
    out = bytearray(length)
    pos = 0
    while pos < length:
      abs_data_off = data_offset + pos
      cluster = 2 + abs_data_off // CLUSTER_SIZE
      cluster_off = abs_data_off % CLUSTER_SIZE
      step = min(length - pos, CLUSTER_SIZE - cluster_off)

      if cluster in self._dir_clusters:
        out[pos : pos + step] = self._dir_clusters[cluster][cluster_off : cluster_off + step]
        pos += step
        continue

      idx = bisect.bisect_right(self._extent_starts, cluster) - 1
      if idx >= 0:
        ext = self._extents[idx]
        if ext.start_cluster <= cluster < ext.start_cluster + ext.cluster_count:
          file_off = (cluster - ext.start_cluster) * CLUSTER_SIZE + cluster_off
          # Read as much contiguous data as possible within this extent
          extent_remaining = (ext.start_cluster + ext.cluster_count - cluster) * CLUSTER_SIZE - cluster_off
          chunk_len = min(length - pos, extent_remaining)
          if file_off < ext.size:
            readable = min(chunk_len, ext.size - file_off)
            if ext.data is not None:
              out[pos : pos + readable] = ext.data[file_off : file_off + readable]
            elif ext.source_path is not None:
              try:
                with open(ext.source_path, "rb") as f:
                  f.seek(file_off)
                  data = f.read(readable)
                out[pos : pos + len(data)] = data
              except OSError:
                pass
          pos += chunk_len
          continue

      # Unallocated cluster -> zeros
      pos += step

    return bytes(out)

  def read(self, offset: int, length: int) -> bytes:
    """Read raw bytes from the virtual FAT32 image at [offset, offset + length)."""
    if length <= 0 or offset < 0 or offset >= self._total_size:
      return b""
    length = min(length, self._total_size - offset)
    out = bytearray(length)
    pos = 0

    fat1_start = RESERVED_SECTORS * SECTOR_SIZE
    fat_byte_len = self._fat_sectors * SECTOR_SIZE
    fat2_start = fat1_start + fat_byte_len
    data_start = self._data_start_sector * SECTOR_SIZE

    while pos < length:
      cur = offset + pos
      rem = length - pos

      if cur < fat1_start:
        sec_idx = cur // SECTOR_SIZE
        sec_off = cur % SECTOR_SIZE
        step = min(rem, SECTOR_SIZE - sec_off)
        if sec_idx in (0, 6):
          out[pos : pos + step] = self._boot_sector[sec_off : sec_off + step]
        elif sec_idx == 1:
          out[pos : pos + step] = self._fsinfo_sector[sec_off : sec_off + step]
        pos += step
      elif cur < fat2_start:
        step = min(rem, fat2_start - cur)
        out[pos : pos + step] = self._read_fat_slice(cur - fat1_start, step)
        pos += step
      elif cur < data_start:
        step = min(rem, data_start - cur)
        out[pos : pos + step] = self._read_fat_slice(cur - fat2_start, step)
        pos += step
      else:
        out[pos : pos + rem] = self._read_data_region(cur - data_start, rem)
        pos += rem

    return bytes(out)


class NbdBackingDevice:
  """In-process read-only Linux NBD server exposing a VirtualFat32Image as /dev/nbdX without copying video files."""

  def __init__(self, image: VirtualFat32Image, device_path: Path = Path("/dev/nbd0")):
    self._image = image
    self._device_path = device_path
    self._nbd_fd: int | None = None
    self._kernel_sock: socket.socket | None = None
    self._server_sock: socket.socket | None = None
    self._do_it_thread: threading.Thread | None = None
    self._server_thread: threading.Thread | None = None
    self._stop_event = threading.Event()

  @property
  def device_path(self) -> Path:
    return self._device_path

  def start(self) -> Path:
    if not self._device_path.exists():
      raise FileNotFoundError(f"NBD device {self._device_path} not available")

    self._stop_event.clear()
    self._kernel_sock, self._server_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    self._nbd_fd = os.open(str(self._device_path), os.O_RDWR)
    try:
      fcntl.ioctl(self._nbd_fd, NBD_SET_BLKSIZE, SECTOR_SIZE)
      fcntl.ioctl(self._nbd_fd, NBD_SET_SIZE_BLOCKS, self._image.total_sectors)
      fcntl.ioctl(self._nbd_fd, NBD_SET_FLAGS, NBD_FLAG_HAS_FLAGS | NBD_FLAG_READ_ONLY)
      fcntl.ioctl(self._nbd_fd, NBD_SET_SOCK, self._kernel_sock.fileno())
    except OSError:
      self.stop()
      raise

    self._server_thread = threading.Thread(target=self._serve_loop, name="usb_export_nbd_srv", daemon=True)
    self._server_thread.start()
    self._do_it_thread = threading.Thread(target=self._do_it_loop, name="usb_export_nbd_io", daemon=True)
    self._do_it_thread.start()
    return self._device_path

  def _do_it_loop(self) -> None:
    if self._nbd_fd is None:
      return
    try:
      fcntl.ioctl(self._nbd_fd, NBD_DO_IT)
    except OSError:
      pass
    finally:
      try:
        fcntl.ioctl(self._nbd_fd, NBD_CLEAR_QUE)
        fcntl.ioctl(self._nbd_fd, NBD_CLEAR_SOCK)
      except OSError:
        pass

  def _recv_exact(self, sock: socket.socket, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
      chunk = sock.recv(n - len(buf))
      if not chunk:
        return None
      buf.extend(chunk)
    return bytes(buf)

  def _serve_loop(self) -> None:
    sock = self._server_sock
    if sock is None:
      return
    try:
      while not self._stop_event.is_set():
        header = self._recv_exact(sock, 28)
        if header is None:
          break
        magic, cmd_type, handle, offset, length = struct.unpack(">IIQQL", header)
        if magic != NBD_REQUEST_MAGIC:
          break
        cmd = cmd_type & 0xFFFF
        if cmd == NBD_CMD_READ:
          data = self._image.read(offset, length)
          if len(data) < length:
            data += b"\x00" * (length - len(data))
          sock.sendall(struct.pack(">IIQ", NBD_REPLY_MAGIC, 0, handle) + data)
        elif cmd == NBD_CMD_WRITE:
          # Drain write payload and reject with EPERM to enforce strict read-only
          if length > 0 and self._recv_exact(sock, length) is None:
            break
          sock.sendall(struct.pack(">IIQ", NBD_REPLY_MAGIC, errno.EPERM, handle))
        elif cmd == NBD_CMD_FLUSH:
          sock.sendall(struct.pack(">IIQ", NBD_REPLY_MAGIC, 0, handle))
        elif cmd == NBD_CMD_TRIM:
          sock.sendall(struct.pack(">IIQ", NBD_REPLY_MAGIC, errno.EPERM, handle))
        elif cmd == NBD_CMD_DISC:
          break
        else:
          sock.sendall(struct.pack(">IIQ", NBD_REPLY_MAGIC, errno.EINVAL, handle))
    except OSError:
      pass

  def stop(self) -> None:
    self._stop_event.set()
    if self._nbd_fd is not None:
      try:
        fcntl.ioctl(self._nbd_fd, NBD_DISCONNECT)
      except OSError:
        pass
      try:
        fcntl.ioctl(self._nbd_fd, NBD_CLEAR_SOCK)
      except OSError:
        pass
    for sock in (self._server_sock, self._kernel_sock):
      if sock is not None:
        try:
          sock.shutdown(socket.SHUT_RDWR)
        except OSError:
          pass
        try:
          sock.close()
        except OSError:
          pass
    self._server_sock = None
    self._kernel_sock = None
    if self._do_it_thread is not None:
      self._do_it_thread.join(timeout=2.0)
      self._do_it_thread = None
    if self._server_thread is not None:
      self._server_thread.join(timeout=2.0)
      self._server_thread = None
    if self._nbd_fd is not None:
      try:
        os.close(self._nbd_fd)
      except OSError:
        pass
      self._nbd_fd = None


class UsbMassStorageGadget:
  """Manages a read-only Linux USB ConfigFS Mass Storage gadget on the device UDC."""

  def __init__(
    self,
    gadget_root: Path = CONFIGFS_GADGET_ROOT,
    udc_path: Path = UDC_PATH,
    gadget_name: str = USB_EXPORT_GADGET_NAME,
    serial_number: str = "openpilot",
  ):
    self._gadget_root = gadget_root
    self._udc_path = udc_path
    self._gadget_name = gadget_name
    self._serial_number = serial_number
    self._gadget_dir = self._gadget_root / self._gadget_name
    self._previous_gadget_udc: Path | None = None
    self._udc_name: str | None = None
    self._bound = False

  def _find_bound_gadget_udc(self, udc_name: str) -> Path | None:
    if not self._gadget_root.is_dir():
      return None
    for entry in self._gadget_root.iterdir():
      if entry.name == self._gadget_name or not entry.is_dir():
        continue
      udc_file = entry / "UDC"
      try:
        if udc_file.read_text().strip() == udc_name:
          return udc_file
      except OSError:
        continue
    return None

  def start(self, backing_file: Path) -> None:
    udc_name = get_udc_name(self._udc_path)
    if not udc_name:
      raise RuntimeError("No Linux USB Device Controller (UDC) found")
    self._udc_name = udc_name

    # Unbind any existing gadget occupying the UDC and record it so we can restore on exit
    self._previous_gadget_udc = self._find_bound_gadget_udc(udc_name)
    if self._previous_gadget_udc is not None:
      self._previous_gadget_udc.write_text("\n")

    try:
      self._create_gadget(backing_file, udc_name)
      self._bound = True
    except Exception:
      self.stop()
      raise

  def _create_gadget(self, backing_file: Path, udc_name: str) -> None:
    g = self._gadget_dir
    g.mkdir(parents=True, exist_ok=True)
    (g / "idVendor").write_text(USB_VENDOR_ID)
    (g / "idProduct").write_text(USB_PRODUCT_ID)
    (g / "bcdDevice").write_text(USB_BCD_DEVICE)
    (g / "bcdUSB").write_text(USB_BCD_USB)

    strings_dir = g / "strings" / "0x409"
    strings_dir.mkdir(parents=True, exist_ok=True)
    (strings_dir / "serialnumber").write_text(self._serial_number)
    (strings_dir / "manufacturer").write_text("comma.ai")
    (strings_dir / "product").write_text("openpilot Dashcam")

    func_dir = g / "functions" / "mass_storage.usb0"
    lun_dir = func_dir / "lun.0"
    lun_dir.mkdir(parents=True, exist_ok=True)
    (lun_dir / "ro").write_text("1")
    (lun_dir / "removable").write_text("1")
    (lun_dir / "nofua").write_text("1")
    (lun_dir / "inquiry_string").write_text("comma   openpilot       0100")
    (lun_dir / "file").write_text(str(backing_file))

    cfg_dir = g / "configs" / "c.1"
    cfg_strings = cfg_dir / "strings" / "0x409"
    cfg_strings.mkdir(parents=True, exist_ok=True)
    (cfg_strings / "configuration").write_text("Read-Only Dashcam Export")
    (cfg_dir / "MaxPower").write_text("500")

    link_path = cfg_dir / "mass_storage.usb0"
    if not link_path.exists() and not link_path.is_symlink():
      os.symlink(func_dir, link_path)

    (g / "UDC").write_text(udc_name)

  def stop(self) -> None:
    g = self._gadget_dir
    if g.exists():
      try:
        (g / "UDC").write_text("\n")
      except OSError:
        pass
      lun_file = g / "functions" / "mass_storage.usb0" / "lun.0" / "file"
      if lun_file.exists():
        try:
          lun_file.write_text("\n")
        except OSError:
          pass
      link_path = g / "configs" / "c.1" / "mass_storage.usb0"
      if link_path.is_symlink():
        try:
          link_path.unlink()
        except OSError:
          pass
      for subdir in (
        g / "configs" / "c.1" / "strings" / "0x409",
        g / "configs" / "c.1",
        g / "functions" / "mass_storage.usb0",
        g / "strings" / "0x409",
        g,
      ):
        if subdir.exists():
          try:
            subdir.rmdir()
          except OSError:
            pass

    self._bound = False

    if self._previous_gadget_udc is not None and self._udc_name is not None:
      try:
        self._previous_gadget_udc.write_text(self._udc_name)
      except OSError:
        pass
      self._previous_gadget_udc = None


class UsbExportController:
  """Coordinates offroad read-only USB dashcam export, Chestnut/onroad guards, and ADB suspension."""

  def __init__(
    self,
    params: ParamsLike,
    log_root: Path | str,
    gadget: UsbMassStorageGadget | None = None,
    nbd_device_path: Path = Path("/dev/nbd0"),
    is_offroad_fn=None,
    is_chestnut_on_primary_fn=chestnut_on_primary_usb,
    usb_host_connected_fn=usb_host_connected,
    backing_factory=NbdBackingDevice,
    settings_backup_path: Path | str | None = None,
  ):
    self._params = params
    self._log_root = Path(log_root)
    self._gadget = gadget or UsbMassStorageGadget()
    self._nbd_device_path = nbd_device_path
    self._is_offroad_fn = is_offroad_fn or (lambda: self._params.get_bool("IsOffroad"))
    self._is_chestnut_on_primary_fn = is_chestnut_on_primary_fn
    self._usb_host_connected_fn = usb_host_connected_fn
    self._backing_factory = backing_factory
    self._settings_backup_path = Path(settings_backup_path) if settings_backup_path is not None else get_backup_path()

    self._active = False
    self._prior_adb_enabled = False
    self._backing: NbdBackingDevice | None = None
    self._image: VirtualFat32Image | None = None
    self._summary = ExportSummary(0, 0, 0, 0)
    self._error: str | None = None

  @property
  def active(self) -> bool:
    return self._active

  @property
  def summary(self) -> ExportSummary:
    return self._summary

  @property
  def error(self) -> str | None:
    return self._error

  @property
  def host_connected(self) -> bool:
    return bool(self._usb_host_connected_fn())

  def _write_status(self, status: str) -> None:
    try:
      self._params.put(USB_EXPORT_STATUS_PARAM, status, block=True)
    except Exception:
      logger.exception("Error writing UsbExportStatus param")

  def _clear_status(self) -> None:
    try:
      self._params.remove(USB_EXPORT_STATUS_PARAM)
    except Exception:
      logger.exception("Error clearing UsbExportStatus param")

  def start(self) -> ExportSummary:
    if self._active:
      return self._summary

    self._error = None
    if not self._is_offroad_fn():
      self._error = "USB Export Mode is only available while offroad."
      self._write_status(format_usb_export_error_status(self._error))
      raise RuntimeError(self._error)

    if self._is_chestnut_on_primary_fn():
      self._error = USB_ACCESSORY_BLOCKED_MSG
      self._write_status(format_usb_export_error_status(self._error))
      raise RuntimeError(self._error)

    self._write_status(USB_EXPORT_STATUS_STARTING)

    self._prior_adb_enabled = self._params.get_bool("AdbEnabled")
    if self._prior_adb_enabled:
      self._params.put_bool("AdbEnabled", False, block=True)

    self._params.put_bool("UsbExportMode", True, block=True)

    try:
      segments = scan_dashcam_segments(self._log_root)
      self._summary = summarize_segments(segments)
      tree = build_export_tree(segments, settings_backup_path=self._settings_backup_path)
      self._image = VirtualFat32Image(tree)
      self._backing = self._backing_factory(self._image, self._nbd_device_path)
      backing_path = self._backing.start()
      self._gadget.start(backing_path)
      self._active = True
      self._write_status(format_usb_export_ready_status(self._summary))
      return self._summary
    except Exception as e:
      self._error = str(e) or "Failed to start USB Export Mode."
      self._write_status(format_usb_export_error_status(self._error))
      self.stop(clear_status=False)
      raise

  def stop(self, clear_status: bool = True) -> None:
    try:
      self._gadget.stop()
    except Exception:
      logger.exception("Error stopping USB mass storage gadget")

    if self._backing is not None:
      try:
        self._backing.stop()
      except Exception:
        logger.exception("Error stopping NBD backing device")
      self._backing = None

    self._image = None
    self._active = False

    if clear_status and self._error is None:
      self._clear_status()

    try:
      if self._params.get_bool("UsbExportMode"):
        self._params.put_bool("UsbExportMode", False, block=True)
    except Exception:
      logger.exception("Error clearing UsbExportMode param")

    if self._prior_adb_enabled:
      try:
        self._params.put_bool("AdbEnabled", True, block=True)
      except Exception:
        logger.exception("Error restoring AdbEnabled param")
      self._prior_adb_enabled = False
