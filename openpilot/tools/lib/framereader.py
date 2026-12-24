import os
import subprocess
import json
import logging
import threading
from collections.abc import Generator, Iterator
from collections import OrderedDict

import numpy as np
from openpilot.tools.lib.filereader import FileReader, resolve_name
from openpilot.tools.lib.exceptions import DataUnreadableError
from openpilot.tools.lib.vidindex import hevc_index_bytes

logger = logging.getLogger("tools")

HEVC_SLICE_B = 0
HEVC_SLICE_P = 1
HEVC_SLICE_I = 2

STREAM_CHUNK_SIZE = 256 * 1024
MAX_FORWARD_SEEK = 60

class LRUCache:
  def __init__(self, capacity: int):
    self._cache: OrderedDict = OrderedDict()
    self.capacity = capacity

  def __getitem__(self, key):
    self._cache.move_to_end(key)
    return self._cache[key]

  def __setitem__(self, key, value):
    self._cache[key] = value
    if len(self._cache) > self.capacity:
      self._cache.popitem(last=False)

  def __contains__(self, key):
    return key in self._cache

def _validate_hevc_header(fn: str, header: bytes) -> None:
  if len(header) == 0:
    raise DataUnreadableError(f"{fn} is empty")
  elif header == b"\x00\x00\x00\x01":
    if 'hevc' not in fn:
      raise NotImplementedError(fn)

def assert_hvec(fn: str) -> None:
  with FileReader(fn) as f:
    header = f.read(4)
  _validate_hevc_header(fn, header)

def _ffmpeg_args(pix_fmt: str = "rgb24", vid_fmt: str = "hevc", hwaccel: str = "auto", loglevel: str = "info") -> list[str]:
  threads = os.getenv("FFMPEG_THREADS", "0")
  return ["ffmpeg", "-v", loglevel,
          "-threads", threads,
          "-hwaccel", hwaccel,
          "-c:v", "hevc",
          "-vsync", "0",
          "-f", vid_fmt,
          "-flags2", "showall",
          "-i", "pipe:0",
          "-f", "rawvideo",
          "-pix_fmt", pix_fmt,
          "pipe:1"]

def _frame_layout(w: int, h: int, pix_fmt: str) -> tuple[int, tuple[int, ...]]:
  if pix_fmt == "rgb24":
    return h * w * 3, (h, w, 3)
  elif pix_fmt in ["nv12", "yuv420p"]:
    size = h * w * 3 // 2
    return size, (size,)
  else:
    raise NotImplementedError(f"Unsupported pixel format: {pix_fmt}")

def decompress_video_data(rawdat, w, h, pix_fmt="rgb24", vid_fmt='hevc', hwaccel="auto", loglevel="info") -> np.ndarray:
  args = _ffmpeg_args(pix_fmt=pix_fmt, vid_fmt=vid_fmt, hwaccel=hwaccel, loglevel=loglevel)
  dat = subprocess.check_output(args, input=rawdat)

  ret: np.ndarray
  if pix_fmt == "rgb24":
    ret = np.frombuffer(dat, dtype=np.uint8).reshape(-1, h, w, 3)
  elif pix_fmt in ["nv12", "yuv420p"]:
    ret = np.frombuffer(dat, dtype=np.uint8).reshape(-1, (h*w*3//2))
  else:
    raise NotImplementedError(f"Unsupported pixel format: {pix_fmt}")
  return ret

def _ffprobe_bytes(fn: str, data: bytes, fmt: str | None = None):
  fn = resolve_name(fn)
  cmd = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams"]
  if fmt:
    cmd += ["-f", fmt]
  cmd += ["-i", "pipe:0"]

  try:
    ffprobe_output = subprocess.check_output(cmd, input=data)
  except subprocess.CalledProcessError as e:
    raise DataUnreadableError(fn) from e
  return json.loads(ffprobe_output)

def ffprobe(fn, fmt=None):
  fn = resolve_name(fn)
  with FileReader(fn) as f:
    data = f.read(4096)
  return _ffprobe_bytes(fn, data, fmt=fmt)

def get_index_data(fn: str, index_data: dict|None = None):
  if index_data is None:
    index_data = get_video_index(fn)
    if index_data is None:
      raise DataUnreadableError(f"Failed to index {fn!r}")
  stream = index_data["probe"]["streams"][0]
  return index_data["index"], index_data["global_prefix"], stream["width"], stream["height"]

def get_video_index(fn):
  with FileReader(fn) as f:
    header = f.read(4)
    _validate_hevc_header(fn, header)
    dat = header + f.read()
  frame_types, dat_len, prefix = hevc_index_bytes(dat)
  index = np.array(frame_types + [(0xFFFFFFFF, dat_len)], dtype=np.uint32)
  probe = _ffprobe_bytes(fn, dat[:4096], "hevc")
  return {
    'index': index,
    'global_prefix': prefix,
    'probe': probe
  }

def _read_exact(stream, size: int) -> bytes:
  buf = stream.read(size)
  if not buf or len(buf) == size:
    return buf
  chunks = [buf]
  remaining = size - len(buf)
  while remaining > 0:
    chunk = stream.read(remaining)
    if not chunk:
      break
    chunks.append(chunk)
    remaining -= len(chunk)
  return b"".join(chunks)

def _feed_ffmpeg(file_obj, stdin, prefix: bytes, off_b: int, off_e: int,
                 stop_event: threading.Event, error_box: list[BaseException]) -> None:
  try:
    file_obj.seek(off_b)
    if prefix and not stop_event.is_set():
      stdin.write(prefix)
    remaining = off_e - off_b
    while remaining > 0 and not stop_event.is_set():
      chunk = file_obj.read(min(STREAM_CHUNK_SIZE, remaining))
      if not chunk:
        break
      stdin.write(chunk)
      remaining -= len(chunk)
    if not stop_event.is_set():
      stdin.flush()
  except (BrokenPipeError, ValueError):
    pass
  except OSError as e:
    if not stop_event.is_set():
      error_box.append(e)
  except BaseException as e:
    if not stop_event.is_set():
      error_box.append(e)
  finally:
    try:
      stdin.close()
    except OSError:
      pass
    try:
      file_obj.close()
    except OSError:
      pass

class _FfmpegStreamIterator(Iterator[tuple[int, np.ndarray]]):
  def __init__(self, fn: str, prefix: bytes, w: int, h: int, pix_fmt: str, hwaccel: str, loglevel: str,
               f_b: int, off_b: int, off_e: int, start_fidx: int, end_fidx: int, frame_skip: int):
    self._frame_bytes, self._frame_shape = _frame_layout(w, h, pix_fmt)
    self._start_fidx = start_fidx
    self._end_fidx = end_fidx
    self._frame_skip = frame_skip
    self._next_fidx = f_b
    self._closed = False
    self._stop_event = threading.Event()
    self._error_box: list[BaseException] = []
    self._args = _ffmpeg_args(pix_fmt=pix_fmt, hwaccel=hwaccel, loglevel=loglevel)
    self._file = None
    self._proc: subprocess.Popen[bytes] | None = None
    self._feeder: threading.Thread | None = None

    if start_fidx >= end_fidx or off_e <= off_b:
      self._closed = True
      return

    file_obj = FileReader(fn)
    try:
      proc = subprocess.Popen(self._args, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    except BaseException:
      try:
        file_obj.close()
      except OSError:
        pass
      raise

    assert proc.stdin is not None and proc.stdout is not None
    self._file = file_obj
    self._proc = proc
    self._feeder = threading.Thread(
      target=_feed_ffmpeg,
      args=(file_obj, proc.stdin, prefix, off_b, off_e, self._stop_event, self._error_box),
      daemon=True,
    )
    self._feeder.start()

  def __iter__(self) -> Iterator[tuple[int, np.ndarray]]:
    return self

  def __next__(self) -> tuple[int, np.ndarray]:
    if self._closed or self._proc is None or self._proc.stdout is None:
      raise StopIteration

    while self._next_fidx < self._end_fidx:
      buf = _read_exact(self._proc.stdout, self._frame_bytes)
      if len(buf) < self._frame_bytes:
        self._handle_eof()
        raise StopIteration

      fidx = self._next_fidx
      self._next_fidx += 1
      if fidx >= self._start_fidx and (fidx - self._start_fidx) % self._frame_skip == 0:
        frame = np.frombuffer(buf, dtype=np.uint8).reshape(self._frame_shape)
        return fidx, frame

    self.close()
    raise StopIteration

  def _handle_eof(self) -> None:
    proc = self._proc
    feeder = self._feeder
    if feeder is not None:
      feeder.join(timeout=5.0)
    returncode = proc.wait() if proc is not None else 0
    error = self._error_box[0] if self._error_box else None
    self.close()
    if error is not None:
      raise error
    if returncode != 0:
      raise subprocess.CalledProcessError(returncode, self._args)

  def close(self) -> None:
    if self._closed:
      return
    self._closed = True
    self._stop_event.set()

    proc = self._proc
    self._proc = None
    if proc is not None:
      if proc.stdout is not None:
        try:
          proc.stdout.close()
        except OSError:
          pass
      if proc.poll() is None:
        try:
          proc.terminate()
        except OSError:
          pass
        try:
          proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
          try:
            proc.kill()
          except OSError:
            pass
          proc.wait()
      else:
        proc.wait()

    feeder = self._feeder
    self._feeder = None
    if feeder is not None and feeder.is_alive():
      feeder.join(timeout=5.0)

    if proc is not None and proc.stdin is not None:
      try:
        proc.stdin.close()
      except OSError:
        pass

    file_obj = self._file
    self._file = None
    if file_obj is not None:
      try:
        file_obj.close()
      except OSError:
        pass

  def __enter__(self) -> "_FfmpegStreamIterator":
    return self

  def __exit__(self, exc_type, exc_value, traceback) -> None:
    self.close()

  def __del__(self) -> None:
    try:
      self.close()
    except Exception:
      pass

class FfmpegDecoder:
  def __init__(self, fn: str, index_data: dict|None = None,
               pix_fmt: str = "rgb24", hwaccel="auto", loglevel="quiet"):
    self.fn = fn
    self.index, self.prefix, self.w, self.h = get_index_data(fn, index_data)
    self.frame_count = len(self.index) - 1          # sentinel row at the end
    self.iframes = np.where(self.index[:, 0] == HEVC_SLICE_I)[0]
    self.pix_fmt = pix_fmt
    self.loglevel, self.hwaccel = loglevel, hwaccel

  def _gop_bounds(self, frame_idx: int):
    f_b = frame_idx
    while f_b > 0 and self.index[f_b, 0] != HEVC_SLICE_I:
      f_b -= 1
    f_e = frame_idx + 1
    while f_e < self.frame_count and self.index[f_e, 0] != HEVC_SLICE_I:
      f_e += 1
    return f_b, f_e, self.index[f_b, 1], self.index[f_e, 1]

  def get_gop_start(self, frame_idx: int):
    return self.iframes[np.searchsorted(self.iframes, frame_idx, side="right") - 1]

  def get_iterator(self, start_fidx: int = 0, end_fidx: int|None = None,
                   frame_skip: int = 1) -> _FfmpegStreamIterator:
    end_fidx = self.frame_count if end_fidx is None else min(end_fidx, self.frame_count)
    if start_fidx >= end_fidx or self.frame_count == 0:
      return _FfmpegStreamIterator(self.fn, self.prefix, self.w, self.h, self.pix_fmt, self.hwaccel, self.loglevel,
                                   start_fidx, 0, 0, start_fidx, end_fidx, frame_skip)
    f_b, _, off_b, _ = self._gop_bounds(start_fidx)
    _, _, _, off_e = self._gop_bounds(end_fidx - 1)
    return _FfmpegStreamIterator(self.fn, self.prefix, self.w, self.h, self.pix_fmt, self.hwaccel, self.loglevel,
                                 int(f_b), int(off_b), int(off_e), start_fidx, end_fidx, frame_skip)

def FrameIterator(fn: str, index_data: dict|None=None, pix_fmt: str = "rgb24",
                  start_fidx:int=0, end_fidx=None, frame_skip:int=1, hwaccel="auto", loglevel="quiet") -> Generator[np.ndarray, None, None]:
  dec = FfmpegDecoder(fn, pix_fmt=pix_fmt, index_data=index_data, hwaccel=hwaccel, loglevel=loglevel)
  it = dec.get_iterator(start_fidx=start_fidx, end_fidx=end_fidx, frame_skip=frame_skip)
  try:
    for _, frame in it:
      yield frame
  finally:
    close = getattr(it, "close", None)
    if callable(close):
      close()

class FrameReader:
  def __init__(self, fn: str, index_data: dict|None = None, cache_size: int = 30,
               pix_fmt: str = "rgb24", hwaccel="auto", loglevel="quiet"):
    self.decoder = FfmpegDecoder(fn, index_data=index_data, pix_fmt=pix_fmt, hwaccel=hwaccel, loglevel=loglevel)
    self.iframes = self.decoder.iframes
    self._cache: LRUCache = LRUCache(cache_size)
    self.w, self.h, self.frame_count, = self.decoder.w, self.decoder.h, self.decoder.frame_count
    self.pix_fmt = pix_fmt

    self._it: Iterator[tuple[int, np.ndarray]] | None = None
    self.fidx = -1

  @property
  def it(self) -> Iterator[tuple[int, np.ndarray]] | None:
    return self._it

  @it.setter
  def it(self, value: Iterator[tuple[int, np.ndarray]] | None) -> None:
    old_it = getattr(self, "_it", None)
    self._it = value
    if old_it is not None and old_it is not value:
      close = getattr(old_it, "close", None)
      if callable(close):
        close()

  def close(self) -> None:
    self.it = None

  def __del__(self) -> None:
    try:
      self.close()
    except Exception:
      pass

  def get(self, fidx:int):
    if fidx in self._cache:  # If frame is cached, return it
      return self._cache[fidx]
    read_start = self.decoder.get_gop_start(fidx)
    if (
      not self.it
      or fidx <= self.fidx
      or (read_start > self.decoder.get_gop_start(self.fidx) and fidx - self.fidx > MAX_FORWARD_SEEK)
    ):
      self.it = self.decoder.get_iterator(read_start)
      self.fidx = -1
    assert self.it is not None
    while self.fidx < fidx:
      self.fidx, frame = next(self.it)
      self._cache[self.fidx] = frame
    return self._cache[fidx]
