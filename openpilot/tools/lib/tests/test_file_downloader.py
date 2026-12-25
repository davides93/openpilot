import bz2
import http.server
import json
import os
import signal
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import zstandard as zstd

from openpilot.common.hardware.hw import Paths
from openpilot.tools.lib import file_downloader


class _KeepAliveHandler(http.server.BaseHTTPRequestHandler):
  protocol_version = "HTTP/1.1"
  files: dict[str, bytes] = {}
  delay_s: float = 0.0
  lock = threading.Lock()
  sockets: set[int] = set()
  requests_count: int = 0

  def log_message(self, format, *args):  # noqa: A002
    pass

  def do_GET(self):
    with self.lock:
      _KeepAliveHandler.sockets.add(self.connection.fileno())
      _KeepAliveHandler.requests_count += 1
    if self.delay_s > 0:
      time.sleep(self.delay_s)
    data = self.files.get(self.path)
    if data is None:
      self.send_response(404)
      self.send_header("Content-Length", "0")
      self.end_headers()
      return
    self.send_response(200)
    self.send_header("Content-Length", str(len(data)))
    self.send_header("Connection", "keep-alive")
    self.end_headers()
    try:
      self.wfile.write(data)
    except (BrokenPipeError, ConnectionResetError):
      pass


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
  daemon_threads = True
  allow_reuse_address = True


class TestFileDownloader(unittest.TestCase):
  def setUp(self):
    self.tmpdir = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmpdir.cleanup)
    self.cache_dir = os.path.join(self.tmpdir.name, "cache")
    os.makedirs(self.cache_dir, exist_ok=True)
    self._orig_env = {
      k: os.environ.get(k)
      for k in (
        "COMMA_CACHE",
        "OPENPILOT_PREFIX",
        "XDG_CACHE_HOME",
        "HOME",
        "OPENPILOT_MAX_DECOMPRESSED_BYTES",
        "OPENPILOT_MAX_DECOMPRESSION_RATIO",
        "OPENPILOT_DECOMPRESSION_RATIO_GRACE_BYTES",
      )
    }
    os.environ["COMMA_CACHE"] = self.cache_dir
    os.environ.pop("OPENPILOT_PREFIX", None)
    os.environ.pop("OPENPILOT_MAX_DECOMPRESSED_BYTES", None)
    os.environ.pop("OPENPILOT_MAX_DECOMPRESSION_RATIO", None)
    os.environ.pop("OPENPILOT_DECOMPRESSION_RATIO_GRACE_BYTES", None)

  def tearDown(self):
    for k, v in self._orig_env.items():
      if v is None:
        os.environ.pop(k, None)
      else:
        os.environ[k] = v

  def test_download_cache_root_matches_paths(self):
    os.environ.pop("COMMA_CACHE", None)
    os.environ.pop("OPENPILOT_PREFIX", None)

    os.environ["XDG_CACHE_HOME"] = os.path.join(self.tmpdir.name, "xdg_cache")
    self.assertEqual(file_downloader.download_cache_root(), Paths.download_cache_root())
    self.assertEqual(file_downloader.download_cache_root(), os.path.join(self.tmpdir.name, "xdg_cache", "comma_download_cache") + "/")

    os.environ["OPENPILOT_PREFIX"] = "_test_prefix"
    self.assertEqual(file_downloader.download_cache_root(), Paths.download_cache_root())
    self.assertEqual(file_downloader.download_cache_root(), os.path.join(self.tmpdir.name, "xdg_cache", "comma_download_cache_test_prefix") + "/")

    os.environ.pop("OPENPILOT_PREFIX", None)
    os.environ.pop("XDG_CACHE_HOME", None)
    os.environ["HOME"] = os.path.join(self.tmpdir.name, "user_home")
    self.assertEqual(file_downloader.download_cache_root(), Paths.download_cache_root())
    self.assertEqual(file_downloader.download_cache_root(), os.path.join(self.tmpdir.name, "user_home", ".cache", "comma_download_cache") + "/")

    os.environ.pop("HOME", None)
    expected_fallback = os.path.join(tempfile.gettempdir(), f"comma_download_cache_{os.geteuid()}") + "/"
    self.assertEqual(file_downloader.download_cache_root(), Paths.download_cache_root())
    self.assertEqual(file_downloader.download_cache_root(), expected_fallback)

    os.environ["COMMA_CACHE"] = self.cache_dir
    self.assertEqual(file_downloader.download_cache_root(), self.cache_dir.rstrip("/") + "/")
    self.assertEqual(
      file_downloader.cache_file_path("https://example.com/a/qlog.bz2?sig=123", "bz2"),
      file_downloader.cache_file_path("https://example.com/a/qlog.bz2?sig=456", "bz2"),
    )

  def test_ensure_cache_dir_permissions_symlink_and_ownership(self):
    new_cache = os.path.join(self.tmpdir.name, "private_cache")
    resolved = file_downloader.ensure_cache_dir(new_cache + "/")
    self.assertEqual(resolved, new_cache + "/")
    self.assertEqual(stat.S_IMODE(os.lstat(new_cache).st_mode), 0o700)

    symlink_cache = os.path.join(self.tmpdir.name, "symlink_cache")
    os.symlink(new_cache, symlink_cache)
    with self.assertRaises(PermissionError):
      file_downloader.ensure_cache_dir(symlink_cache + "/")

    with mock.patch("os.geteuid", return_value=os.geteuid() + 1):
      with self.assertRaises(PermissionError):
        file_downloader.ensure_cache_dir(new_cache + "/")

  def test_no_heavy_hw_import_at_startup(self):
    code = "; ".join([
      "import sys, openpilot.tools.lib.file_downloader as fd",
      "assert 'openpilot.common.hardware.hw' not in sys.modules, 'hw imported eagerly'",
      "assert fd.download_cache_root().endswith('/')",
    ])
    subprocess.check_call([sys.executable, "-c", code])

  def test_worker_remote_parallel_cache_and_reuse(self):
    cctx = zstd.ZstdCompressor(level=3)
    payloads = {}
    files = {}
    for i in range(12):
      raw = f"segment-{i}-payload-".encode() * 100
      payloads[i] = raw
      if i % 2 == 0:
        files[f"/seg/{i}/qlog.bz2"] = bz2.compress(raw)
      else:
        files[f"/seg/{i}/qlog.zst"] = cctx.compress(raw)

    _KeepAliveHandler.files = files
    _KeepAliveHandler.delay_s = 0.01
    _KeepAliveHandler.sockets = set()
    _KeepAliveHandler.requests_count = 0

    server = _ThreadingHTTPServer(("127.0.0.1", 0), _KeepAliveHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    self.addCleanup(server.server_close)
    self.addCleanup(server.shutdown)

    requests = []
    for i in range(12):
      ext = "bz2" if i % 2 == 0 else "zst"
      requests.append({"seg": i, "op": "download", "path": f"http://127.0.0.1:{port}/seg/{i}/qlog.{ext}", "cache": True})
    stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"

    env = os.environ.copy()
    env["COMMA_CACHE"] = self.cache_dir
    proc = subprocess.run(
      [sys.executable, "-m", "openpilot.tools.lib.file_downloader", "worker", "--workers", "4"],
      input=stdin_payload, text=True, capture_output=True, env=env, check=True,
    )
    results = [json.loads(line) for line in proc.stdout.strip().splitlines()]
    self.assertEqual(len(results), 12)
    by_seg = {r["seg"]: r for r in results}
    for i in range(12):
      self.assertNotIn("error", by_seg[i])
      self.assertFalse(by_seg[i]["temp"])
      with open(by_seg[i]["path"], "rb") as f:
        self.assertEqual(f.read(), payloads[i])

    # Connection reuse: 12 requests across 4 workers should use far fewer than 12 sockets
    self.assertEqual(_KeepAliveHandler.requests_count, 12)
    self.assertLessEqual(len(_KeepAliveHandler.sockets), 6)

    # Warm cache pass: zero additional HTTP requests
    prev_requests = _KeepAliveHandler.requests_count
    proc_warm = subprocess.run(
      [sys.executable, "-m", "openpilot.tools.lib.file_downloader", "worker", "--workers", "4"],
      input=stdin_payload, text=True, capture_output=True, env=env, check=True,
    )
    warm_results = [json.loads(line) for line in proc_warm.stdout.strip().splitlines()]
    self.assertEqual(len(warm_results), 12)
    self.assertEqual(_KeepAliveHandler.requests_count, prev_requests)

  def test_worker_local_decompress_and_errors(self):
    cctx = zstd.ZstdCompressor(level=3)
    raw0 = b"hello-bz2" * 50
    raw1 = b"hello-zst" * 50
    p0 = os.path.join(self.tmpdir.name, "0.bz2")
    p1 = os.path.join(self.tmpdir.name, "1.zst")
    p_bad = os.path.join(self.tmpdir.name, "bad.zst")
    with open(p0, "wb") as f:
      f.write(bz2.compress(raw0))
    with open(p1, "wb") as f:
      f.write(cctx.compress(raw1))
    with open(p_bad, "wb") as f:
      f.write(b"\x28\xb5\x2f\xfdcorrupt_payload")

    reqs = [
      {"seg": 0, "op": "decompress", "path": p0},
      {"seg": 1, "op": "decompress", "path": p1},
      {"seg": 2, "op": "decompress", "path": p_bad},
      {"seg": 3, "op": "decompress", "path": os.path.join(self.tmpdir.name, "missing.bz2")},
    ]
    env = os.environ.copy()
    env["COMMA_CACHE"] = self.cache_dir
    proc = subprocess.run(
      [sys.executable, "-m", "openpilot.tools.lib.file_downloader", "worker", "--workers", "4"],
      input="\n".join(json.dumps(r) for r in reqs) + "\n",
      text=True, capture_output=True, env=env, check=True,
    )
    by_seg = {r["seg"]: r for r in (json.loads(line) for line in proc.stdout.strip().splitlines())}
    self.assertEqual(set(by_seg.keys()), {0, 1, 2, 3})

    for seg, expected in ((0, raw0), (1, raw1)):
      self.assertTrue(by_seg[seg]["temp"])
      with open(by_seg[seg]["path"], "rb") as f:
        self.assertEqual(f.read(), expected)
      os.unlink(by_seg[seg]["path"])

    assert "error" in by_seg[2]
    assert "error" in by_seg[3]
    # All temp files cleaned up (no leftovers from failed items)
    self.assertEqual(os.listdir(self.cache_dir), [])

  def test_worker_sigterm_cleans_up_temp_files(self):
    raw = b"sigterm-test-data" * 100
    p0 = os.path.join(self.tmpdir.name, "0.bz2")
    with open(p0, "wb") as f:
      f.write(bz2.compress(raw))

    env = os.environ.copy()
    env["COMMA_CACHE"] = self.cache_dir
    proc = subprocess.Popen(
      [sys.executable, "-m", "openpilot.tools.lib.file_downloader", "worker", "--workers", "2"],
      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(json.dumps({"seg": 0, "op": "decompress", "path": p0}) + "\n")
    proc.stdin.flush()

    line = proc.stdout.readline()
    resp = json.loads(line)
    self.assertTrue(resp["temp"])
    self.assertTrue(os.path.exists(resp["path"]))

    # Send SIGTERM while worker is still open waiting on stdin; temp file should be cleaned up
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=5)
    proc.stdin.close()
    proc.stdout.close()
    if proc.stderr is not None:
      proc.stderr.close()
    self.assertFalse(os.path.exists(resp["path"]))
    self.assertEqual(os.listdir(self.cache_dir), [])

  def test_cli_download_and_decompress_preserved(self):
    raw = b"cli-compat-payload" * 40
    bz2_path = os.path.join(self.tmpdir.name, "cli.bz2")
    with open(bz2_path, "wb") as f:
      f.write(bz2.compress(raw))

    env = os.environ.copy()
    env["COMMA_CACHE"] = self.cache_dir
    out = subprocess.check_output(
      [sys.executable, "-m", "openpilot.tools.lib.file_downloader", "decompress", bz2_path],
      text=True, env=env,
    ).strip()
    with open(out, "rb") as f:
      self.assertEqual(f.read(), raw)
    os.unlink(out)

  def test_decompress_valid_multiframe_and_grace_window(self):
    cctx = zstd.ZstdCompressor(level=3)
    # Multi-frame zst and multi-stream bz2
    part_a = b"frame-a-" * 500
    part_b = b"frame-b-" * 500
    multi_zst = cctx.compress(part_a) + cctx.compress(part_b)
    multi_bz2 = bz2.compress(part_a) + bz2.compress(part_b)
    # High-ratio payload under the 1 MiB grace window should succeed
    small_zeros = b"\x00" * (512 * 1024)
    small_zst = cctx.compress(small_zeros)
    small_bz2 = bz2.compress(small_zeros)

    for name, compressed, expected in (
      ("multi.rlog.zst", multi_zst, part_a + part_b),
      ("multi.qlog.bz2", multi_bz2, part_a + part_b),
      ("grace.rlog.zst", small_zst, small_zeros),
      ("grace.qlog.bz2", small_bz2, small_zeros),
    ):
      src = os.path.join(self.tmpdir.name, name)
      dst = os.path.join(self.tmpdir.name, name + ".out")
      with open(src, "wb") as f:
        f.write(compressed)
      file_downloader.decompress_file(src, dst)
      with open(dst, "rb") as f:
        self.assertEqual(f.read(), expected)

  def test_decompress_rejects_ratio_bomb_and_cleans_temp_files(self):
    raw_size = 64 * 1024 * 1024
    zst_bomb = zstd.ZstdCompressor(level=3).compress(b"\x00" * raw_size)
    bz2_bomb = bz2.compress(b"\x00" * raw_size)

    zst_path = os.path.join(self.tmpdir.name, "bomb.rlog.zst")
    bz2_path = os.path.join(self.tmpdir.name, "bomb.qlog.bz2")
    with open(zst_path, "wb") as f:
      f.write(zst_bomb)
    with open(bz2_path, "wb") as f:
      f.write(bz2_bomb)

    for path, comp in ((zst_path, "zst"), (bz2_path, "bz2")):
      dst = os.path.join(self.tmpdir.name, f"direct_{comp}.out")
      with self.assertRaises(ValueError):
        file_downloader.decompress_file(path, dst)
      self.assertFalse(os.path.exists(dst))

      with self.assertRaises(ValueError):
        file_downloader.decompress_to_temp(path)
      self.assertEqual(os.listdir(self.cache_dir), [])

      with self.assertRaises(ValueError):
        file_downloader.materialize_cached_file(path, f"https://example.com/{comp}", comp)
      self.assertEqual(os.listdir(self.cache_dir), [])

    # CLI decompress subcommand
    env = os.environ.copy()
    env["COMMA_CACHE"] = self.cache_dir
    for path in (zst_path, bz2_path):
      proc = subprocess.run(
        [sys.executable, "-m", "openpilot.tools.lib.file_downloader", "decompress", path],
        text=True, capture_output=True, env=env, check=False,
      )
      self.assertNotEqual(proc.returncode, 0)
      assert "ERROR:" in proc.stderr
      self.assertEqual(proc.stdout.strip(), "")
      self.assertEqual(os.listdir(self.cache_dir), [])

    # CLI worker subcommand
    reqs = [
      {"seg": 0, "op": "decompress", "path": zst_path},
      {"seg": 1, "op": "decompress", "path": bz2_path},
    ]
    proc = subprocess.run(
      [sys.executable, "-m", "openpilot.tools.lib.file_downloader", "worker", "--workers", "1"],
      input="\n".join(json.dumps(r) for r in reqs) + "\n",
      text=True, capture_output=True, env=env, check=True,
    )
    by_seg = {r["seg"]: r for r in (json.loads(line) for line in proc.stdout.strip().splitlines())}
    assert "error" in by_seg[0]
    assert "error" in by_seg[1]
    self.assertEqual(os.listdir(self.cache_dir), [])

  def test_download_rejects_ratio_bomb_and_cleans_temp_files(self):
    raw_size = 64 * 1024 * 1024
    _KeepAliveHandler.files = {
      "/bomb/rlog.zst": zstd.ZstdCompressor(level=3).compress(b"\x00" * raw_size),
      "/bomb/qlog.bz2": bz2.compress(b"\x00" * raw_size),
    }
    _KeepAliveHandler.delay_s = 0.0
    _KeepAliveHandler.sockets = set()
    _KeepAliveHandler.requests_count = 0

    server = _ThreadingHTTPServer(("127.0.0.1", 0), _KeepAliveHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    self.addCleanup(server.server_close)
    self.addCleanup(server.shutdown)

    for path in ("/bomb/rlog.zst", "/bomb/qlog.bz2"):
      url = f"http://127.0.0.1:{port}{path}"
      with self.assertRaises(ValueError):
        file_downloader.download_to_path(url, use_cache=True)
      self.assertEqual(os.listdir(self.cache_dir), [])

    reqs = [
      {"seg": 0, "op": "download", "path": f"http://127.0.0.1:{port}/bomb/rlog.zst", "cache": True},
      {"seg": 1, "op": "download", "path": f"http://127.0.0.1:{port}/bomb/qlog.bz2", "cache": True},
    ]
    env = os.environ.copy()
    env["COMMA_CACHE"] = self.cache_dir
    proc = subprocess.run(
      [sys.executable, "-m", "openpilot.tools.lib.file_downloader", "worker", "--workers", "2"],
      input="\n".join(json.dumps(r) for r in reqs) + "\n",
      text=True, capture_output=True, env=env, check=True,
    )
    by_seg = {r["seg"]: r for r in (json.loads(line) for line in proc.stdout.strip().splitlines())}
    assert "error" in by_seg[0]
    assert "error" in by_seg[1]
    self.assertEqual(os.listdir(self.cache_dir), [])

  def test_decompress_max_bytes_limit_and_env_override(self):
    raw = os.urandom(256 * 1024)
    zst_path = os.path.join(self.tmpdir.name, "rand.rlog.zst")
    bz2_path = os.path.join(self.tmpdir.name, "rand.qlog.bz2")
    with open(zst_path, "wb") as f:
      f.write(zstd.ZstdCompressor(level=3).compress(raw))
    with open(bz2_path, "wb") as f:
      f.write(bz2.compress(raw))

    os.environ["OPENPILOT_MAX_DECOMPRESSED_BYTES"] = str(128 * 1024)
    for path in (zst_path, bz2_path):
      with self.assertRaises(ValueError):
        file_downloader.decompress_to_temp(path)
      self.assertEqual(os.listdir(self.cache_dir), [])

    os.environ["OPENPILOT_MAX_DECOMPRESSED_BYTES"] = str(512 * 1024)
    for path in (zst_path, bz2_path):
      out_path, is_temp = file_downloader.decompress_to_temp(path)
      self.assertTrue(is_temp)
      with open(out_path, "rb") as f:
        self.assertEqual(f.read(), raw)
      os.unlink(out_path)

  def test_decompress_truncated_streaming_zst_raise_eof(self):
    # loggerd writes logs as a stream, so the frame header does not declare the content size
    def stream_frame(data: bytes) -> bytes:
      cobj = zstd.ZstdCompressor(level=3).compressobj()
      return cobj.compress(data) + cobj.flush()

    raw = os.urandom(64 * 1024)
    whole = stream_frame(raw)
    self.assertEqual(zstd.get_frame_parameters(whole).content_size, zstd.CONTENTSIZE_UNKNOWN)
    self.assertEqual(file_downloader.decompress_bytes(whole + whole, "zst"), raw + raw)

    declared = zstd.ZstdCompressor(level=3).compress(raw)
    cases = {
      "streamed frame cut short": whole[:-10],
      "second streamed frame cut short": whole + whole[:-10],
      "streamed frame after a complete declared one, cut short": declared + whole[:-10],
      "partial magic after a complete frame": whole + whole[:3],
    }
    for name, data in cases.items():
      with self.subTest(name):
        path = os.path.join(self.tmpdir.name, "trunc.rlog.zst")
        with open(path, "wb") as f:
          f.write(data)
        with self.assertRaises(EOFError):
          file_downloader.decompress_to_temp(path)
        self.assertEqual(os.listdir(self.cache_dir), [])

  def test_decompress_truncated_streams_raise_eof(self):
    raw = os.urandom(64 * 1024)
    zst_trunc = os.path.join(self.tmpdir.name, "trunc.rlog.zst")
    bz2_trunc = os.path.join(self.tmpdir.name, "trunc.qlog.bz2")
    with open(zst_trunc, "wb") as f:
      f.write(zstd.ZstdCompressor(level=3).compress(raw)[:-10])
    with open(bz2_trunc, "wb") as f:
      f.write(bz2.compress(raw)[:-10])

    for path in (zst_trunc, bz2_trunc):
      with self.assertRaises(EOFError):
        file_downloader.decompress_to_temp(path)
      self.assertEqual(os.listdir(self.cache_dir), [])

  def test_worker_id_multiplexing_progress_and_cancel(self):
    chunk_count = 20
    slow_chunk = b"S" * 65536

    class _StreamHandler(http.server.BaseHTTPRequestHandler):
      protocol_version = "HTTP/1.1"

      def log_message(self, format, *args):  # noqa: A002
        pass

      def do_GET(self):
        if self.path == "/slow":
          self.send_response(200)
          self.send_header("Content-Length", str(len(slow_chunk) * chunk_count))
          self.send_header("Connection", "keep-alive")
          self.end_headers()
          try:
            for _ in range(chunk_count):
              self.wfile.write(slow_chunk)
              self.wfile.flush()
              time.sleep(0.05)
          except (BrokenPipeError, ConnectionResetError):
            pass
          return
        payload = f"fast-payload-{self.path}".encode() * 100
        self.send_response(200)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
          self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
          pass

    server = _ThreadingHTTPServer(("127.0.0.1", 0), _StreamHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    self.addCleanup(server.server_close)
    self.addCleanup(server.shutdown)

    env = os.environ.copy()
    env["COMMA_CACHE"] = self.cache_dir
    proc = subprocess.Popen(
      [sys.executable, "-m", "openpilot.tools.lib.file_downloader", "worker", "--workers", "4"],
      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None

    # Submit one slow uncached request (id=1) and four fast cached requests (id=2..5)
    proc.stdin.write(json.dumps({"id": 1, "op": "download", "path": f"http://127.0.0.1:{port}/slow", "cache": False, "progress": True}) + "\n")
    for req_id in range(2, 6):
      proc.stdin.write(json.dumps({"id": req_id, "op": "download", "path": f"http://127.0.0.1:{port}/fast/{req_id}", "cache": True, "progress": True}) + "\n")
    proc.stdin.flush()

    # Cancel request 1 after a short delay
    time.sleep(0.08)
    proc.stdin.write(json.dumps({"op": "cancel", "id": 1}) + "\n")
    proc.stdin.flush()
    proc.stdin.close()

    progress_ids: set[int] = set()
    final_by_id: dict[int, dict] = {}
    for line in proc.stdout:
      msg = json.loads(line)
      if msg.get("type") == "progress":
        progress_ids.add(msg["id"])
        self.assertGreater(msg["total"], 0)
        self.assertGreater(msg["cur"], 0)
      else:
        final_by_id[msg["id"]] = msg

    proc.wait(timeout=10)
    proc.stdout.close()
    if proc.stderr is not None:
      proc.stderr.close()

    self.assertEqual(set(final_by_id.keys()), {1, 2, 3, 4, 5})
    self.assertEqual(final_by_id[1].get("error"), "aborted")
    for req_id in range(2, 6):
      self.assertNotIn("error", final_by_id[req_id])
      assert req_id in progress_ids
      with open(final_by_id[req_id]["path"], "rb") as f:
        self.assertEqual(f.read(), f"fast-payload-/fast/{req_id}".encode() * 100)


if __name__ == "__main__":
  unittest.main()
