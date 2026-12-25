#!/usr/bin/env python3
"""
CLI tool for downloading files and querying the comma API.
Called by C++ replay/cabana via subprocess.

Subcommands:
  route-files <route>    - Get route file URLs as JSON
  resolve-route-files <route> - Resolve logs and cameras from API and internal storage
  download <url>         - Download/decompress URL to local cache, print local path
  decompress <path>      - Decompress a local log file, print temporary path
  worker                 - Persistent line-delimited JSON batch download/decompress worker
  devices                - List user's devices as JSON
  device-routes <did>    - List routes for a device as JSON
"""
import argparse
import bz2
import concurrent.futures
import hashlib
import json
import os
import signal
import stat
import sys
import tempfile
import threading
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

DEFAULT_MAX_DECOMPRESSED_BYTES = 1024 * 1024 * 1024  # 1 GiB
DEFAULT_MAX_DECOMPRESSION_RATIO = 100.0
DEFAULT_DECOMPRESSION_RATIO_GRACE_BYTES = 1024 * 1024  # 1 MiB
DECOMPRESS_OUTPUT_CHUNK_SIZE = 64 * 1024  # 64 KiB
# zstd has no per-call output cap, so small input slices bound how much one call can expand to
ZSTD_INPUT_SLICE_SIZE = 512
_pool_lock = threading.Lock()


def default_download_cache_root() -> str:
  if (xdg_cache_home := os.environ.get("XDG_CACHE_HOME")) and os.path.isabs(xdg_cache_home):
    return os.path.join(xdg_cache_home.rstrip("/") or "/", "comma_download_cache")
  if (home := os.environ.get("HOME")) and os.path.isabs(home):
    return os.path.join(home.rstrip("/") or "/", ".cache", "comma_download_cache")
  return os.path.join(tempfile.gettempdir(), f"comma_download_cache_{os.geteuid()}")


DEFAULT_DOWNLOAD_CACHE_ROOT = default_download_cache_root()


def download_cache_root() -> str:
  if comma_cache := os.environ.get("COMMA_CACHE"):
    return comma_cache.rstrip("/") + "/"
  return default_download_cache_root() + os.environ.get("OPENPILOT_PREFIX", "") + "/"


def ensure_cache_dir(cache_dir: str) -> str:
  cache_path = cache_dir.rstrip("/") or "/"
  try:
    st = os.lstat(cache_path)
  except FileNotFoundError:
    os.makedirs(cache_path, mode=0o700, exist_ok=True)
    st = os.lstat(cache_path)

  if stat.S_ISLNK(st.st_mode):
    raise PermissionError(f"Cache directory must not be a symlink: {cache_path}")
  if not stat.S_ISDIR(st.st_mode):
    raise NotADirectoryError(f"Cache path is not a directory: {cache_path}")
  if st.st_uid != os.geteuid():
    raise PermissionError(f"Cache directory {cache_path} is owned by uid {st.st_uid}, expected {os.geteuid()}")
  return cache_path + "/"


def get_pool_manager():
  with _pool_lock:
    from openpilot.tools.lib.url_file import URLFile
    return URLFile.pool_manager()

TAIL_PROBE_WINDOW = 16


def api_call(func):
  """Run an API call, outputting JSON result or error to stdout."""
  from openpilot.tools.lib.api import CommaApi, UnauthorizedError, APIError
  from openpilot.tools.lib.auth_config import get_token

  try:
    result = func(CommaApi(get_token()))
    json.dump(result, sys.stdout)
  except UnauthorizedError:
    json.dump({"error": "unauthorized"}, sys.stdout)
  except APIError as e:
    error = "not_found" if getattr(e, 'status_code', 0) == 404 else str(e)
    json.dump({"error": error}, sys.stdout)
  except Exception as e:
    json.dump({"error": str(e)}, sys.stdout)
  sys.stdout.write("\n")
  sys.stdout.flush()


def cache_file_path(url, compression=None):
  url_without_query = url.split("?")[0]
  if compression:
    url_without_query = f"decompressed-{compression}:{url_without_query}"
  return os.path.join(download_cache_root(), hashlib.sha256(url_without_query.encode()).hexdigest())


def compression_type(data):
  if data.startswith(b'BZh'):
    return 'bz2'
  if data.startswith(b'\x28\xb5\x2f\xfd'):
    return 'zst'
  return None


def _env_int(name: str, default: int, *, min_value: int = 1) -> int:
  raw = os.environ.get(name)
  if raw is None or raw == "":
    return default
  value = int(raw)
  if value < min_value:
    raise ValueError(f"{name} must be >= {min_value}, got {value}")
  return value


def _env_float(name: str, default: float, *, min_value: float = 0.0) -> float:
  raw = os.environ.get(name)
  if raw is None or raw == "":
    return default
  value = float(raw)
  if value <= min_value:
    raise ValueError(f"{name} must be > {min_value}, got {value}")
  return value


def get_decompression_limits(
  max_bytes: int | None = None,
  max_ratio: float | None = None,
  ratio_grace_bytes: int | None = None,
) -> tuple[int, float, int]:
  resolved_max_bytes = (
    _env_int("OPENPILOT_MAX_DECOMPRESSED_BYTES", DEFAULT_MAX_DECOMPRESSED_BYTES, min_value=1)
    if max_bytes is None
    else max_bytes
  )
  resolved_max_ratio = (
    _env_float("OPENPILOT_MAX_DECOMPRESSION_RATIO", DEFAULT_MAX_DECOMPRESSION_RATIO, min_value=0.0)
    if max_ratio is None
    else max_ratio
  )
  resolved_grace_bytes = (
    _env_int("OPENPILOT_DECOMPRESSION_RATIO_GRACE_BYTES", DEFAULT_DECOMPRESSION_RATIO_GRACE_BYTES, min_value=0)
    if ratio_grace_bytes is None
    else ratio_grace_bytes
  )
  if resolved_max_bytes < 1:
    raise ValueError(f"max_bytes must be >= 1, got {resolved_max_bytes}")
  if resolved_max_ratio <= 0:
    raise ValueError(f"max_ratio must be > 0, got {resolved_max_ratio}")
  if resolved_grace_bytes < 0:
    raise ValueError(f"ratio_grace_bytes must be >= 0, got {resolved_grace_bytes}")
  return resolved_max_bytes, resolved_max_ratio, resolved_grace_bytes


def check_decompression_limits(
  compression: str,
  compressed_bytes: int,
  decompressed_bytes: int,
  max_bytes: int,
  max_ratio: float,
  ratio_grace_bytes: int,
) -> None:
  if decompressed_bytes > max_bytes:
    raise ValueError(
      f"Decompressed {compression} output exceeded limit of {max_bytes} bytes (got {decompressed_bytes} bytes)"
    )
  if decompressed_bytes > ratio_grace_bytes and decompressed_bytes > compressed_bytes * max_ratio:
    ratio = decompressed_bytes / max(1, compressed_bytes)
    raise ValueError(
      f"Decompressed {compression} expansion ratio {ratio:.1f}x exceeded limit of {max_ratio:.1f}x "
      + f"({decompressed_bytes} bytes from {compressed_bytes} compressed bytes)"
    )


class BoundedDecompressor:
  def __init__(
    self,
    compression: str | None,
    write_cb: Callable[[bytes], object],
    *,
    max_bytes: int | None = None,
    max_ratio: float | None = None,
    ratio_grace_bytes: int | None = None,
    output_chunk_size: int = DECOMPRESS_OUTPUT_CHUNK_SIZE,
  ):
    if compression not in ('bz2', 'zst'):
      raise ValueError(f"Unsupported compression type: {compression}")
    self.compression = compression
    self._write_cb = write_cb
    self.max_bytes, self.max_ratio, self.ratio_grace_bytes = get_decompression_limits(
      max_bytes, max_ratio, ratio_grace_bytes
    )
    self._output_chunk_size = max(1, output_chunk_size)
    self.compressed_bytes = 0
    self.decompressed_bytes = 0
    self._bz2: bz2.BZ2Decompressor | None = None
    self._zstd_dctx = None
    self._zstd_frame = None  # decompressobj of the frame being read, None between frames

    if compression == 'bz2':
      self._bz2 = bz2.BZ2Decompressor()
    else:
      import zstandard as zstd
      self._zstd_dctx = zstd.ZstdDecompressor()

  def __enter__(self):
    return self

  def __exit__(self, exc_type, exc_val, exc_tb):
    self.close()
    return False

  def close(self) -> None:
    self._zstd_frame = None

  def _record_output(self, n: int) -> None:
    self.decompressed_bytes += n
    check_decompression_limits(
      self.compression,
      self.compressed_bytes,
      self.decompressed_bytes,
      self.max_bytes,
      self.max_ratio,
      self.ratio_grace_bytes,
    )

  def _chunk_limit(self) -> int:
    remaining = self.max_bytes - self.decompressed_bytes
    return min(self._output_chunk_size, max(1, remaining + 1))

  def feed(self, data: bytes | memoryview) -> None:
    if not data:
      return
    self.compressed_bytes += len(data)
    if self.compression == 'bz2':
      assert self._bz2 is not None
      buf: bytes | memoryview = data
      while True:
        if self._bz2.eof:
          trailing = self._bz2.unused_data
          if trailing:
            self._bz2 = bz2.BZ2Decompressor()
            buf = trailing + bytes(buf) if buf else trailing
          elif buf:
            self._bz2 = bz2.BZ2Decompressor()
          else:
            break
        out = self._bz2.decompress(buf, max_length=self._chunk_limit())
        buf = b""
        if out:
          self._record_output(len(out))
          self._write_cb(out)
        if self._bz2.eof:
          if self._bz2.unused_data:
            continue
          break
        if self._bz2.needs_input:
          break
    else:
      self._feed_zstd(memoryview(data))

  def _feed_zstd(self, data: memoryview) -> None:
    assert self._zstd_dctx is not None
    for offset in range(0, len(data), ZSTD_INPUT_SLICE_SIZE):
      chunk: bytes | memoryview = data[offset:offset + ZSTD_INPUT_SLICE_SIZE]
      while chunk:
        if self._zstd_frame is None:
          self._zstd_frame = self._zstd_dctx.decompressobj()
        out = self._zstd_frame.decompress(chunk)
        if out:
          self._record_output(len(out))
          self._write_cb(out)
        if not self._zstd_frame.eof:
          break
        chunk = self._zstd_frame.unused_data
        self._zstd_frame = None

  def finish(self) -> None:
    if self.compression == 'bz2':
      assert self._bz2 is not None
      if not self._bz2.eof:
        raise EOFError("Compressed bz2 file ended before the end-of-stream marker")
    elif self.compressed_bytes == 0 or self._zstd_frame is not None:
      # every frame must be complete, whether or not its header declares the content size
      raise EOFError("Compressed zst file ended before the end-of-stream marker")


def decompress_bytes(
  data: bytes,
  compression: str,
  *,
  max_bytes: int | None = None,
  max_ratio: float | None = None,
  ratio_grace_bytes: int | None = None,
) -> bytes:
  if not data:
    return b""
  chunks: list[bytes] = []
  with BoundedDecompressor(
    compression,
    chunks.append,
    max_bytes=max_bytes,
    max_ratio=max_ratio,
    ratio_grace_bytes=ratio_grace_bytes,
  ) as decompressor:
    view = memoryview(data)
    step = 1024 * 1024
    for offset in range(0, len(view), step):
      decompressor.feed(view[offset:offset + step])
    decompressor.finish()
  return b"".join(chunks)


def make_decompressor(compression):
  if compression == 'bz2':
    return bz2.BZ2Decompressor()
  if compression == 'zst':
    import zstandard as zstd
    return zstd.ZstdDecompressor().decompressobj()
  raise ValueError(f"Unsupported compression type: {compression}")


class _RequestCanceled(Exception):
  pass


def _check_canceled(cancel_event):
  if cancel_event is not None and cancel_event.is_set():
    raise _RequestCanceled("aborted")


def decompress_file(
  source,
  destination,
  compression=None,
  *,
  max_bytes: int | None = None,
  max_ratio: float | None = None,
  ratio_grace_bytes: int | None = None,
  cancel_event=None,
):
  _check_canceled(cancel_event)
  try:
    with open(source, 'rb') as src, open(destination, 'wb') as dst:
      first_chunk = src.read(1024 * 1024)
      compression = compression or compression_type(first_chunk)
      with BoundedDecompressor(
        compression,
        dst.write,
        max_bytes=max_bytes,
        max_ratio=max_ratio,
        ratio_grace_bytes=ratio_grace_bytes,
      ) as decompressor:
        if first_chunk:
          decompressor.feed(first_chunk)
        while data := src.read(1024 * 1024):
          _check_canceled(cancel_event)
          decompressor.feed(data)
        decompressor.finish()
  except Exception:
    try:
      os.unlink(destination)
    except OSError:
      pass
    raise


def materialize_cached_file(source, url, compression):
  local_path = cache_file_path(url, compression)
  if os.path.exists(local_path):
    return local_path

  cache_dir = ensure_cache_dir(download_cache_root())
  tmp_fd, tmp_path = tempfile.mkstemp(dir=cache_dir)
  os.close(tmp_fd)
  try:
    decompress_file(source, tmp_path, compression)
    os.replace(tmp_path, local_path)
  except Exception:
    try:
      os.unlink(tmp_path)
    except OSError:
      pass
    raise
  return local_path


def cmd_route_files(args):
  api_call(lambda api: api.get(f"v1/route/{args.route}/files"))


def resolve_route_files(route_name: str, begin: int = 0, end: int = -1, selector: str = "a") -> dict[int, dict[str, str]]:
  from openpilot.tools.lib.filereader import DATA_ENDPOINT
  from openpilot.tools.lib.file_sources import InternalUnavailableException, internal_source
  from openpilot.tools.lib.route import FileName, SegmentRange
  from openpilot.tools.lib.api import CommaApi
  from openpilot.tools.lib.auth_config import get_token

  sr = SegmentRange(route_name)
  api_error = None
  try:
    route_files = CommaApi(get_token()).get(f"v1/route/{sr.route_name}/files")
  except Exception as e:
    api_error = e
    route_files = {}
  fields = {"rlog": FileName.RLOG, "qlog": FileName.QLOG,
            "narrow_road": FileName.FCAMERA, "cabin": FileName.DCAMERA, "wide_road": FileName.ECAMERA, "qcamera": FileName.QCAMERA}
  names = {name: key for key, fns in fields.items() for name in fns}
  names.update({"rlog": "rlog", "qlog": "qlog"})
  api_files: dict[int, dict[str, str]] = {}
  for url in (url for urls in route_files.values() for url in urls):
    _, number, name = urlparse(url).path.rsplit("/", 2)
    if name in names:
      api_files.setdefault(int(number), {})[names[name]] = url
  # Preserve replay's inclusive segment bounds.
  open_ended = end < 0
  local_internal = os.path.isdir(DATA_ENDPOINT)
  if open_ended:
    end = max(begin, max(api_files, default=0))
    if local_internal:
      internal_dir = os.path.join(DATA_ENDPOINT, sr.dongle_id, sr.log_id)
      if os.path.isdir(internal_dir):
        end = max(end, max((int(name) for name in os.listdir(internal_dir) if name.isdigit()), default=0))
  indices = list(range(max(0, begin), end + 1))
  segments: dict[int, dict[str, str]] = {seg: {} for seg in indices}
  internal_errors: dict[str, Exception] = {}

  def fetch(key: str, requested: list[int]) -> tuple[dict[int, str], Exception | None]:
    files = {seg: api_files[seg][key] for seg in requested if key in api_files.get(seg, {})}
    missing = [seg for seg in requested if seg not in files]
    error: Exception | None = None
    if missing:
      try:
        files.update(internal_source(sr, missing, fields[key]))
      except Exception as e:
        if e is not InternalUnavailableException:
          error = e
    return files, error

  def resolve(key: str, requested: list[int]) -> None:
    files, error = fetch(key, requested)
    if error is not None:
      internal_errors[key] = error
    for seg, path in files.items():
      segments[seg][key] = path

  log_types = ["qlog"] if selector == "q" else ["rlog"]
  if selector == "a":
    log_types.append("qlog")
  for key in log_types:
    resolve(key, [seg for seg in indices if not segments[seg]])
  if open_ended and not local_internal:
    # Remote internal storage exposes individual files, not a segment listing.
    # Probe contiguous windows beyond the API's last segment until no selected log exists.
    number = end + 1
    while True:
      window = list(range(number, number + TAIL_PROBE_WINDOW))
      window_segments: dict[int, dict[str, str]] = {seg: {} for seg in window}
      window_error = False
      for key in log_types:
        needed = [seg for seg in window if not window_segments[seg]]
        if not needed:
          break
        files, error = fetch(key, needed)
        if error is not None:
          window_error = True
          break
        for seg, path in files.items():
          window_segments[seg][key] = path

      if window_error:
        # Fall back to per-segment probing so partial segments before the failing segment are preserved
        # and the exact stopping segment/error is reported.
        while True:
          internal_errors.clear()
          segments[number] = {}
          for key in log_types:
            if not segments[number]:
              resolve(key, [number])
          if not segments[number]:
            if internal_errors:
              print(f"Internal discovery stopped at segment {number}; keeping resolved logs", file=sys.stderr)
              traceback.print_exception(next(iter(internal_errors.values())))
            del segments[number]
            break
          indices.append(number)
          number += 1
        break

      stopped = False
      for seg in window:
        if not window_segments[seg]:
          stopped = True
          break
        segments[seg] = window_segments[seg]
        indices.append(seg)
      if stopped:
        break
      number += TAIL_PROBE_WINDOW
  available = [seg for seg in indices if segments[seg]]
  if not available:
    if api_error is not None:
      raise api_error
    raise FileNotFoundError(f"No {selector} logs found for {sr.route_name} in segments {indices} through the API or internal storage")
  camera_keys = ("narrow_road", "cabin", "wide_road", "qcamera")
  with ThreadPoolExecutor(max_workers=len(camera_keys)) as executor:
    camera_results = list(executor.map(lambda key: fetch(key, available), camera_keys))
  for key, (files, error) in zip(camera_keys, camera_results, strict=True):
    if error is not None:
      internal_errors[key] = error
    for seg, path in files.items():
      segments[seg][key] = path
  return {seg: segments[seg] for seg in available}


def cmd_resolve_route_files(args):
  try:
    result = resolve_route_files(args.route, args.begin, args.end, args.selector)
  except Exception as e:
    error = f"{type(e).__name__} resolving {args.route} (begin={args.begin}, end={args.end}, selector={args.selector}): {e}"
    print(error, file=sys.stderr)
    traceback.print_exc()
    result = {"error": error}
  json.dump(result, sys.stdout)
  sys.stdout.write("\n")
  sys.stdout.flush()


def download_to_path(url, use_cache=True, progress_cb=None, temp_tracker=None, cancel_event=None):
  _check_canceled(cancel_event)
  if use_cache:
    cache_dir = download_cache_root()
    if os.path.lexists(cache_dir.rstrip("/") or "/"):
      ensure_cache_dir(cache_dir)
    for compression in ('bz2', 'zst'):
      decompressed_path = cache_file_path(url, compression)
      if os.path.exists(decompressed_path) and not os.path.islink(decompressed_path):
        return decompressed_path, False

    local_path = cache_file_path(url)
    if os.path.exists(local_path) and not os.path.islink(local_path):
      with open(local_path, 'rb') as f:
        compression = compression_type(f.read(4))
      if compression:
        local_path = materialize_cached_file(local_path, url, compression)
      return local_path, False

  # Stream the file in a single HTTP request instead of making
  # a separate Range request per chunk (which was very slow).
  pool = get_pool_manager()
  r = pool.request("GET", url, preload_content=False)
  stream_complete = False
  try:
    _check_canceled(cancel_event)
    if r.status not in (200, 206):
      raise RuntimeError(f"HTTP {r.status}")

    content_length_hdr = r.headers.get('content-length')
    total = int(content_length_hdr) if content_length_hdr is not None else 0
    if content_length_hdr is not None and total <= 0:
      raise RuntimeError("File not found or empty")

    cache_dir = ensure_cache_dir(download_cache_root())
    tmp_fd, tmp_path = tempfile.mkstemp(dir=cache_dir)
    if temp_tracker is not None:
      temp_tracker.add(tmp_path)
    try:
      downloaded = 0
      chunk_size = 1024 * 1024
      compression = None
      decompressor: BoundedDecompressor | None = None
      try:
        with os.fdopen(tmp_fd, 'wb') as f:
          for data in r.stream(chunk_size):
            _check_canceled(cancel_event)
            if not data:
              continue
            if downloaded == 0:
              compression = compression_type(data)
              if compression:
                decompressor = BoundedDecompressor(compression, f.write)
            if decompressor is not None:
              decompressor.feed(data)
            else:
              f.write(data)
            downloaded += len(data)
            if progress_cb is not None:
              progress_cb(downloaded, total)

          stream_complete = True
          if downloaded == 0:
            raise RuntimeError("File not found or empty")

          if decompressor is not None:
            decompressor.finish()
      finally:
        if decompressor is not None:
          decompressor.close()

      if use_cache:
        output_path = cache_file_path(url, compression) if decompressor else cache_file_path(url)
        os.replace(tmp_path, output_path)
        if temp_tracker is not None:
          temp_tracker.discard(tmp_path)
        return output_path, False

      return tmp_path, True
    except Exception:
      try:
        os.unlink(tmp_path)
      except OSError:
        pass
      if temp_tracker is not None:
        temp_tracker.discard(tmp_path)
      raise
  finally:
    if not stream_complete:
      try:
        r.close()
      except Exception:
        pass
    r.release_conn()


def decompress_to_temp(path, temp_tracker=None, cancel_event=None):
  _check_canceled(cancel_event)
  cache_dir = ensure_cache_dir(download_cache_root())
  output_fd, output_path = tempfile.mkstemp(dir=cache_dir)
  os.close(output_fd)
  if temp_tracker is not None:
    temp_tracker.add(output_path)
  try:
    decompress_file(path, output_path, cancel_event=cancel_event)
  except Exception:
    try:
      os.unlink(output_path)
    except OSError:
      pass
    if temp_tracker is not None:
      temp_tracker.discard(output_path)
    raise
  return output_path, True


def cmd_download(args):
  def report_progress(downloaded, total):
    sys.stderr.write(f"PROGRESS:{downloaded}:{total}\n")
    sys.stderr.flush()

  try:
    output_path, _ = download_to_path(args.url, use_cache=not args.no_cache, progress_cb=report_progress)
  except Exception as e:
    sys.stderr.write(f"ERROR:{e}\n")
    sys.stderr.flush()
    sys.exit(1)

  sys.stdout.write(output_path + "\n")
  sys.stdout.flush()


def cmd_decompress(args):
  try:
    output_path, _ = decompress_to_temp(args.path)
  except Exception as e:
    sys.stderr.write(f"ERROR:{e}\n")
    sys.stderr.flush()
    sys.exit(1)
  sys.stdout.write(output_path + "\n")
  sys.stdout.flush()


def cmd_worker(args):
  temp_files: set[str] = set()
  stdout_lock = threading.Lock()
  cancel_lock = threading.Lock()
  cancel_events: dict[object, threading.Event] = {}

  def cleanup_temp_files():
    for _ in range(3):
      try:
        paths = list(temp_files)
        break
      except RuntimeError:
        continue
    else:
      paths = []
    for p in paths:
      try:
        os.unlink(p)
      except OSError:
        pass

  def prune_temp_files():
    if len(temp_files) <= 256:
      return
    try:
      stale = [p for p in list(temp_files) if not os.path.exists(p)]
    except RuntimeError:
      return
    for p in stale:
      temp_files.discard(p)

  def handle_signal(signum, _frame):
    cleanup_temp_files()
    os._exit(128 + signum)

  signal.signal(signal.SIGTERM, handle_signal)
  signal.signal(signal.SIGINT, handle_signal)

  def emit(payload):
    line = json.dumps(payload, separators=(",", ":")) + "\n"
    with stdout_lock:
      sys.stdout.write(line)
      sys.stdout.flush()

  def process_request(req, cancel_event):
    has_id = "id" in req
    req_id = req.get("id")
    has_seg = "seg" in req
    seg = req.get("seg")
    op = req.get("op")
    path = req.get("path")
    use_cache = bool(req.get("cache", True))
    want_progress = bool(req.get("progress", False))

    def base_payload():
      payload = {}
      if has_id:
        payload["id"] = req_id
      if has_seg or not has_id:
        payload["seg"] = seg
      return payload

    def report_progress(downloaded, total):
      if cancel_event is not None and cancel_event.is_set():
        return
      payload = base_payload()
      payload["type"] = "progress"
      payload["cur"] = downloaded
      payload["total"] = total
      emit(payload)

    try:
      _check_canceled(cancel_event)
      if not path or not isinstance(path, str):
        raise ValueError("Missing or invalid path")
      if op == "download":
        progress_cb = report_progress if want_progress else None
        local_path, is_temp = download_to_path(
          path,
          use_cache=use_cache,
          progress_cb=progress_cb,
          temp_tracker=temp_files,
          cancel_event=cancel_event,
        )
      elif op == "decompress":
        local_path, is_temp = decompress_to_temp(
          path,
          temp_tracker=temp_files,
          cancel_event=cancel_event,
        )
      else:
        raise ValueError(f"Unsupported op: {op}")

      if cancel_event is not None and cancel_event.is_set():
        if is_temp and local_path:
          try:
            os.unlink(local_path)
          except OSError:
            pass
          temp_files.discard(local_path)
        raise _RequestCanceled("aborted")

      payload = base_payload()
      payload["path"] = local_path
      payload["temp"] = is_temp
      emit(payload)
    except Exception as e:
      payload = base_payload()
      payload["error"] = str(e)
      emit(payload)
    finally:
      if has_id:
        with cancel_lock:
          cancel_events.pop(req_id, None)
      prune_temp_files()

  max_workers = max(1, args.workers)
  with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
    while raw_line := sys.stdin.readline():
      line = raw_line.strip()
      if not line:
        continue
      try:
        req = json.loads(line)
        if not isinstance(req, dict):
          raise ValueError("Request must be a JSON object")
      except Exception as e:
        emit({"seg": None, "error": f"Invalid request: {e}"})
        continue

      if req.get("op") == "cancel":
        req_id = req.get("id")
        if req_id is not None:
          with cancel_lock:
            ev = cancel_events.get(req_id)
          if ev is not None:
            ev.set()
        continue

      cancel_event = None
      if "id" in req:
        cancel_event = threading.Event()
        with cancel_lock:
          cancel_events[req["id"]] = cancel_event
      executor.submit(process_request, req, cancel_event)


def cmd_devices(args):
  api_call(lambda api: api.get("v1/me/devices/"))


def cmd_device_routes(args):
  def fetch(api):
    if args.preserved:
      return api.get(f"v1/devices/{args.dongle_id}/routes/preserved")
    params = {}
    if args.start is not None:
      params['start'] = args.start
    if args.end is not None:
      params['end'] = args.end
    return api.get(f"v1/devices/{args.dongle_id}/routes_segments", params=params)
  api_call(fetch)


def main():
  parser = argparse.ArgumentParser(description="File downloader CLI for openpilot tools")
  subparsers = parser.add_subparsers(dest="command", required=True)

  p_rf = subparsers.add_parser("route-files")
  p_rf.add_argument("route")
  p_rf.set_defaults(func=cmd_route_files)

  p_resolve = subparsers.add_parser("resolve-route-files")
  p_resolve.add_argument("route")
  p_resolve.add_argument("--begin", type=int, default=0)
  p_resolve.add_argument("--end", type=int, default=-1, help="Inclusive last segment; negative means open-ended")
  p_resolve.add_argument("--selector", choices=("a", "r", "q"), default="a")
  p_resolve.set_defaults(func=cmd_resolve_route_files)

  p_dl = subparsers.add_parser("download")
  p_dl.add_argument("url")
  p_dl.add_argument("--no-cache", action="store_true")
  p_dl.set_defaults(func=cmd_download)

  p_dc = subparsers.add_parser("decompress")
  p_dc.add_argument("path")
  p_dc.set_defaults(func=cmd_decompress)

  p_worker = subparsers.add_parser("worker")
  p_worker.add_argument("--workers", type=int, default=8)
  p_worker.set_defaults(func=cmd_worker)

  p_dev = subparsers.add_parser("devices")
  p_dev.set_defaults(func=cmd_devices)

  p_dr = subparsers.add_parser("device-routes")
  p_dr.add_argument("dongle_id")
  p_dr.add_argument("--start", type=int, default=None)
  p_dr.add_argument("--end", type=int, default=None)
  p_dr.add_argument("--preserved", action="store_true")
  p_dr.set_defaults(func=cmd_device_routes)

  args = parser.parse_args()
  args.func(args)


if __name__ == "__main__":
  main()
