import http.server
import os
import re
import shutil
import socket
import stat
import tempfile

from openpilot.common.parameterized import parameterized
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.test.helpers import http_server_context
from openpilot.common.hardware.hw import Paths
from openpilot.tools.lib.url_file import CHUNK_SIZE, URLFile, ensure_cache_dir, hash_url, prune_cache
import openpilot.tools.lib.url_file as url_file_module


class CachingTestRequestHandler(http.server.BaseHTTPRequestHandler):
  FILE_EXISTS = True

  def do_GET(self):
    if self.FILE_EXISTS:
      self.send_response(206 if "Range" in self.headers else 200, '1234')
    else:
      self.send_response(404)
    self.end_headers()

  def do_HEAD(self):
    if self.FILE_EXISTS:
      self.send_response(200)
      self.send_header("Content-Length", "4")
    else:
      self.send_response(404)
    self.end_headers()


def make_range_handler(payload: bytes, ignore_range: bool = False):
  requests_log: dict[str, list[str | None]] = {"HEAD": [], "GET": []}

  class RangeTestRequestHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
      pass

    def do_HEAD(self):
      requests_log["HEAD"].append(self.headers.get("Range"))
      self.send_response(200)
      self.send_header("Content-Length", str(len(payload)))
      self.send_header("Accept-Ranges", "bytes")
      self.end_headers()

    def do_GET(self):
      range_hdr = self.headers.get("Range")
      requests_log["GET"].append(range_hdr)
      total = len(payload)
      if not ignore_range and range_hdr:
        m = re.match(r"bytes=(\d+)-(\d*)", range_hdr)
        if m:
          start = int(m.group(1))
          end = int(m.group(2)) if m.group(2) else total - 1
          end = min(end, total - 1)
          body = payload[start:end + 1]
          self.send_response(206)
          self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
          self.send_header("Content-Length", str(len(body)))
          self.end_headers()
          self.wfile.write(body)
          return
      self.send_response(200)
      self.send_header("Content-Length", str(total))
      self.end_headers()
      try:
        self.wfile.write(payload)
      except (BrokenPipeError, ConnectionResetError):
        pass

  return RangeTestRequestHandler, requests_log


def host():
  with http_server_context(handler=CachingTestRequestHandler) as (host, port):
    yield f"http://{host}:{port}"

class TestFileDownload(OpenpilotTestCase):

  def test_pipeline_defaults(self, host):
    # TODO: parameterize the defaults so we don't rely on hard-coded values in xx

    assert URLFile.pool_manager().pools._maxsize == 10# PoolManager num_pools param
    pool_manager_defaults = {
      "maxsize": 100,
      "socket_options": [(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),],
    }
    for k, v in pool_manager_defaults.items():
      assert URLFile.pool_manager().connection_pool_kw.get(k) == v

    retry_defaults = {
      "total": 5,
      "backoff_factor": 0.5,
      "status_forcelist": [409, 429, 503, 504],
    }
    for k, v in retry_defaults.items():
      assert getattr(URLFile.pool_manager().connection_pool_kw["retries"], k) == v

    # ensure caching on by default and cache dir gets created
    os.environ.pop("DISABLE_FILEREADER_CACHE", None)
    if os.path.exists(Paths.download_cache_root()):
      shutil.rmtree(Paths.download_cache_root(), ignore_errors=True)
    URLFile(f"{host}/test.txt").get_length()
    URLFile(f"{host}/test.txt").read()
    assert os.path.exists(Paths.download_cache_root())

  def compare_loads(self, url, start=0, length=None):
    """Compares range between cached and non cached version"""
    file_cached = URLFile(url, cache=True)
    file_downloaded = URLFile(url, cache=False)

    file_cached.seek(start)
    file_downloaded.seek(start)

    assert file_cached.get_length() == file_downloaded.get_length()
    assert length + start if length is not None else 0 <= file_downloaded.get_length()

    response_cached = file_cached.read(ll=length)
    response_downloaded = file_downloaded.read(ll=length)

    assert response_cached == response_downloaded

    # Now test with cache in place
    file_cached = URLFile(url, cache=True)
    file_cached.seek(start)
    response_cached = file_cached.read(ll=length)

    assert file_cached.get_length() == file_downloaded.get_length()
    assert response_cached == response_downloaded

  def test_small_file(self):
    # Make sure we don't force cache
    os.environ.pop("DISABLE_FILEREADER_CACHE", None)
    small_file_url = "https://raw.githubusercontent.com/commaai/openpilot/master/docs/SAFETY.md"
    #  If you want large file to be larger than a chunk
    #  large_file_url = "https://commadataci.blob.core.windows.net/openpilotci/0375fdf7b1ce594d/2019-06-13--08-32-25/3/fcamera.hevc"

    #  Load full small file
    self.compare_loads(small_file_url)

    file_small = URLFile(small_file_url)
    length = file_small.get_length()

    self.compare_loads(small_file_url, length - 100, 100)
    self.compare_loads(small_file_url, 50, 100)

    #  Load small file 100 bytes at a time from the cache, checked against one full download
    data = URLFile(small_file_url, cache=False).read()
    assert len(data) == length
    for i in range(length // 100):
      file_cached = URLFile(small_file_url, cache=True)
      file_cached.seek(100 * i)
      assert file_cached.read(ll=100) == data[100 * i:100 * (i + 1)]

  def test_large_file(self):
    large_file_url = "https://commadataci.blob.core.windows.net/openpilotci/0375fdf7b1ce594d/2019-06-13--08-32-25/3/qlog.bz2"
    #  Load the end 100 bytes of both files
    file_large = URLFile(large_file_url)
    length = file_large.get_length()

    self.compare_loads(large_file_url, length - 100, 100)
    self.compare_loads(large_file_url)

  @parameterized.expand([True, False], names=("cache_enabled",))
  def test_recover_from_missing_file(self, host, cache_enabled):
    if cache_enabled:
      os.environ.pop("DISABLE_FILEREADER_CACHE", None)
    else:
      os.environ["DISABLE_FILEREADER_CACHE"] = "1"

    file_url = f"{host}/test.png"

    CachingTestRequestHandler.FILE_EXISTS = False
    length = URLFile(file_url).get_length()
    assert length == -1

    CachingTestRequestHandler.FILE_EXISTS = True
    length = URLFile(file_url).get_length()
    assert length == 4

  def test_coalesced_cold_read(self, monkeypatch):
    payload = bytes(i % 251 for i in range(3 * CHUNK_SIZE + CHUNK_SIZE // 2))
    handler, requests_log = make_range_handler(payload)
    prune_calls = []
    orig_prune = url_file_module.prune_cache

    def spy_prune(new_entry=None):
      prune_calls.append(new_entry)
      return orig_prune(new_entry)

    monkeypatch.setattr(url_file_module, "prune_cache", spy_prune)
    os.environ.pop("DISABLE_FILEREADER_CACHE", None)

    with http_server_context(handler=handler) as (srv_host, srv_port):
      url = f"http://{srv_host}:{srv_port}/multi_chunk.bin"
      f = URLFile(url, cache=True)
      data = f.read()

    assert data == payload
    assert f.tell() == len(payload)
    assert len(requests_log["HEAD"]) == 1
    assert requests_log["GET"] == [f"bytes=0-{4 * CHUNK_SIZE - 1}"]
    assert len(prune_calls) == 1

    url_hash = hash_url(url)
    for chunk_idx in range(4):
      chunk_path = os.path.join(Paths.download_cache_root(), f"{url_hash}_{float(chunk_idx)}")
      assert os.path.exists(chunk_path)
      with open(chunk_path, "rb") as cf:
        assert cf.read() == payload[chunk_idx * CHUNK_SIZE:(chunk_idx + 1) * CHUNK_SIZE]

  def test_partial_read_mixed_cache(self, monkeypatch):
    payload = bytes((i * 7) % 251 for i in range(6 * CHUNK_SIZE))
    handler, requests_log = make_range_handler(payload)
    prune_calls = []
    orig_prune = url_file_module.prune_cache

    def spy_prune(new_entry=None):
      prune_calls.append(new_entry)
      return orig_prune(new_entry)

    monkeypatch.setattr(url_file_module, "prune_cache", spy_prune)
    os.environ.pop("DISABLE_FILEREADER_CACHE", None)

    with http_server_context(handler=handler) as (srv_host, srv_port):
      url = f"http://{srv_host}:{srv_port}/mixed_cache.bin"
      url_hash = hash_url(url)
      os.makedirs(Paths.download_cache_root(), exist_ok=True)
      for cached_chunk in (1, 4):
        chunk_path = os.path.join(Paths.download_cache_root(), f"{url_hash}_{float(cached_chunk)}")
        with open(chunk_path, "wb") as cf:
          cf.write(payload[cached_chunk * CHUNK_SIZE:(cached_chunk + 1) * CHUNK_SIZE])

      start = 250_000
      read_len = 5 * CHUNK_SIZE
      f_cached = URLFile(url, cache=True)
      f_cached.seek(start)
      cached_data = f_cached.read(ll=read_len)

      assert requests_log["GET"] == [
        f"bytes=0-{CHUNK_SIZE - 1}",
        f"bytes={2 * CHUNK_SIZE}-{4 * CHUNK_SIZE - 1}",
        f"bytes={5 * CHUNK_SIZE}-{6 * CHUNK_SIZE - 1}",
      ]
      assert len(prune_calls) == 1
      assert f_cached.tell() == start + read_len

      f_direct = URLFile(url, cache=False)
      f_direct.seek(start)
      assert cached_data == f_direct.read(ll=read_len)

  def test_http_200_fallback(self):
    payload = bytes((i * 13) % 251 for i in range(3 * CHUNK_SIZE + 500_000))
    handler, requests_log = make_range_handler(payload, ignore_range=True)
    os.environ.pop("DISABLE_FILEREADER_CACHE", None)

    with http_server_context(handler=handler) as (srv_host, srv_port):
      url = f"http://{srv_host}:{srv_port}/no_range.bin"
      f = URLFile(url, cache=True)
      f.seek(CHUNK_SIZE + 250_000)
      part1 = f.read(ll=CHUNK_SIZE + 500_000)
      assert part1 == payload[CHUNK_SIZE + 250_000:2 * CHUNK_SIZE + 750_000]

      # Subsequent read on the same pool must succeed cleanly even after early close of a 200 response
      f.seek(0)
      part2 = f.read(ll=500_000)
      assert part2 == payload[:500_000]
      assert len(requests_log["GET"]) == 2


class TestCache(OpenpilotTestCase):
  def test_prune_cache(self, monkeypatch):
    with tempfile.TemporaryDirectory() as tmpdir:
      monkeypatch.setattr(Paths, 'download_cache_root', staticmethod(lambda: tmpdir + "/"))

      # setup test files and manifest
      manifest_lines = []
      for i in range(3):
        fname = f"hash_{i}"
        with open(tmpdir + "/" + fname, "wb") as f:
          f.truncate(1000)
        manifest_lines.append(f"{fname} {1000 + i}")
      with open(tmpdir + "/manifest.txt", "w") as f:
        f.write('\n'.join(manifest_lines))

      # under limit, shouldn't prune
      assert len(os.listdir(tmpdir)) == 4
      prune_cache()
      assert len(os.listdir(tmpdir)) == 4

      # set a tiny cache limit to force eviction (1.5 chunks worth)
      monkeypatch.setattr(url_file_module, 'CACHE_SIZE', url_file_module.CHUNK_SIZE + url_file_module.CHUNK_SIZE // 2)

      # prune_cache should evict oldest files to get under limit
      prune_cache()
      remaining = os.listdir(tmpdir)
      # should have evicted at least one file + manifest
      assert len(remaining) < 4
      # newest file should remain
      assert manifest_lines[2].split()[0] in remaining

  def test_prune_cache_batch(self, monkeypatch):
    with tempfile.TemporaryDirectory() as tmpdir:
      monkeypatch.setattr(Paths, 'download_cache_root', staticmethod(lambda: tmpdir + "/"))

      prune_cache(["hash_a", "hash_b"])
      prune_cache("hash_c")
      with open(tmpdir + "/manifest.txt") as f:
        entries = {line.split()[0] for line in f if line.strip()}
      assert entries == {"hash_a", "hash_b", "hash_c"}

  def test_prune_cache_ignores_traversal_absolute_and_symlinks(self, monkeypatch):
    with tempfile.TemporaryDirectory() as parent:
      cache_dir = os.path.join(parent, "cache")
      os.makedirs(cache_dir, mode=0o700)
      monkeypatch.setattr(Paths, 'download_cache_root', staticmethod(lambda: cache_dir + "/"))
      monkeypatch.setattr(url_file_module, 'CACHE_SIZE', CHUNK_SIZE + CHUNK_SIZE // 2)

      canary_rel = os.path.join(parent, "canary_outside_cache.txt")
      canary_abs = os.path.join(parent, "abs_canary.txt")
      symlink_target = os.path.join(parent, "symlink_target.txt")
      for path in (canary_rel, canary_abs, symlink_target):
        with open(path, "w") as f:
          f.write("preserve me")

      symlink_in_cache = os.path.join(cache_dir, "evil_link")
      os.symlink(symlink_target, symlink_in_cache)

      for i in range(3):
        with open(os.path.join(cache_dir, f"dummy_{i}"), "wb") as f:
          f.truncate(100)

      manifest_lines = [
        "../canary_outside_cache.txt 1",
        f"{canary_abs} 2",
        "subdir/nested 3",
        "manifest.txt 4",
        "malformed_single_token",
        "bad_timestamp notanint",
        "evil_link 5",
        "dummy_0 10",
        "dummy_1 20",
        "dummy_2 30",
      ]
      manifest_path = os.path.join(cache_dir, "manifest.txt")
      with open(manifest_path, "w") as f:
        f.write("\n".join(manifest_lines) + "\n")

      prune_cache()

      assert os.path.exists(canary_rel)
      assert os.path.exists(canary_abs)
      assert os.path.exists(symlink_target)
      assert os.path.islink(symlink_in_cache)
      assert os.path.exists(manifest_path)
      assert not os.path.exists(os.path.join(cache_dir, "dummy_0"))
      assert os.path.exists(os.path.join(cache_dir, "dummy_2"))

      with open(manifest_path) as f:
        remaining_keys = {line.split()[0] for line in f if line.strip()}
      assert remaining_keys == {"dummy_2"}

  def test_url_file_read_eviction_preserves_outside_canary(self, monkeypatch):
    with tempfile.TemporaryDirectory() as parent:
      cache_dir = os.path.join(parent, "cache")
      os.makedirs(cache_dir, mode=0o700)
      canary_path = os.path.join(parent, "canary_outside_cache.txt")
      with open(canary_path, "w") as f:
        f.write("do not delete")

      monkeypatch.setattr(Paths, 'download_cache_root', staticmethod(lambda: cache_dir + "/"))
      monkeypatch.setattr(url_file_module, 'CACHE_SIZE', 2 * CHUNK_SIZE)
      os.environ.pop("DISABLE_FILEREADER_CACHE", None)

      entries_needed = (url_file_module.CACHE_SIZE // CHUNK_SIZE) + 1
      with open(os.path.join(cache_dir, "manifest.txt"), "w") as f:
        f.write("../canary_outside_cache.txt 1\n")
        for i in range(entries_needed):
          f.write(f"dummy_{i} 1000\n")

      payload = b"hello world" * 100
      handler, _ = make_range_handler(payload)
      with http_server_context(handler=handler) as (srv_host, srv_port):
        with URLFile(f"http://{srv_host}:{srv_port}/test_segment.bin", cache=True) as uf:
          assert uf.read() == payload

      assert os.path.exists(canary_path)

  def test_ensure_cache_dir_permissions_symlink_and_ownership(self, monkeypatch):
    with tempfile.TemporaryDirectory() as parent:
      new_cache = os.path.join(parent, "new_cache")
      resolved = ensure_cache_dir(new_cache + "/")
      assert resolved == new_cache + "/"
      assert stat.S_IMODE(os.lstat(new_cache).st_mode) == 0o700

      target_dir = os.path.join(parent, "real_dir")
      os.makedirs(target_dir, mode=0o700)
      symlink_dir = os.path.join(parent, "symlink_cache")
      os.symlink(target_dir, symlink_dir)
      with self.assertRaises(PermissionError):
        ensure_cache_dir(symlink_dir + "/")

      real_uid = os.geteuid()
      monkeypatch.setattr(os, "geteuid", lambda: real_uid + 1)
      with self.assertRaises(PermissionError):
        ensure_cache_dir(new_cache + "/")
