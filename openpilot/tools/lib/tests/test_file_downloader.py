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
    self._orig_env = {k: os.environ.get(k) for k in ("COMMA_CACHE", "OPENPILOT_PREFIX", "XDG_CACHE_HOME", "HOME")}
    os.environ["COMMA_CACHE"] = self.cache_dir
    os.environ.pop("OPENPILOT_PREFIX", None)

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
