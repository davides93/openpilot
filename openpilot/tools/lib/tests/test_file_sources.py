from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import http.server
import io
import json
import threading
import time
from unittest import mock

from openpilot.common.test import OpenpilotTestCase
import openpilot.tools.lib.comma_car_segments as comma_car_segments
from openpilot.tools.lib.file_downloader import TAIL_PROBE_WINDOW, resolve_route_files
from openpilot.tools.lib.file_sources import (
  InternalUnavailableException,
  comma_car_segments_source,
  eval_source,
  internal_source,
)
import openpilot.tools.lib.filereader as filereader
from openpilot.tools.lib.route import FileName, SegmentRange
from openpilot.tools.lib.url_file import URLFile

TEST_ROUTE = "344c5c15b34f2d8a/2024-01-03--09-37-12"


class _ThreadedHTTPServer(http.server.ThreadingHTTPServer):
  request_queue_size = 128


@contextmanager
def threaded_http_server(existing_paths: set[str], delay_s: float = 0.0):
  state: dict[str, int] = {
    "head_count": 0,
    "active": 0,
    "max_active": 0,
  }
  lock = threading.Lock()

  class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
      pass

    def do_HEAD(self):
      with lock:
        state["head_count"] += 1
        state["active"] += 1
        state["max_active"] = max(state["max_active"], state["active"])
      try:
        if delay_s > 0:
          time.sleep(delay_s)
        if self.path in existing_paths:
          self.send_response(200)
          self.send_header("Content-Length", "123")
        else:
          self.send_response(404)
        self.end_headers()
      finally:
        with lock:
          state["active"] -= 1

  server = _ThreadedHTTPServer(("127.0.0.1", 0), Handler)
  server.daemon_threads = True
  thread = threading.Thread(target=server.serve_forever, daemon=True)
  thread.start()
  try:
    yield f"http://127.0.0.1:{server.server_port}", state
  finally:
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


class TestFileSources(OpenpilotTestCase):
  def setUp(self):
    super().setUp()
    filereader.file_exists.cache_clear()
    filereader.internal_source_available.cache_clear()

  def tearDown(self):
    filereader.file_exists.cache_clear()
    filereader.internal_source_available.cache_clear()
    super().tearDown()

  def test_eval_source_preserves_order_and_candidate_priority(self):
    existing = {
      "/seg/5/rlog.bz2",
      "/seg/1/rlog.zst",
      "/seg/1/rlog.bz2",
      "/seg/3/rlog.zst",
    }

    with threaded_http_server(existing, delay_s=0.01) as (base_url, state):
      files: dict[int, list[str] | str] = {
        5: [f"{base_url}/seg/5/rlog.zst", f"{base_url}/seg/5/rlog.bz2"],
        1: [f"{base_url}/seg/1/rlog.zst", f"{base_url}/seg/1/rlog.bz2"],
        9: [f"{base_url}/seg/9/rlog.zst", f"{base_url}/seg/9/rlog.bz2"],
        3: f"{base_url}/seg/3/rlog.zst",
      }
      result = eval_source(files)
      first_head_count = state["head_count"]

      # Repeated call must hit filereader.file_exists cache without extra network requests
      cached_result = eval_source(files)
      second_head_count = state["head_count"]

    assert list(result.keys()) == [5, 1, 3]
    assert result == {
      5: f"{base_url}/seg/5/rlog.bz2",
      1: f"{base_url}/seg/1/rlog.zst",
      3: f"{base_url}/seg/3/rlog.zst",
    }
    assert cached_result == result
    # Segment 1 matched rlog.zst first, so rlog.bz2 should not have been probed
    assert first_head_count == 6
    assert second_head_count == first_head_count

  def test_eval_source_empty_and_single(self):
    assert eval_source({}) == {}
    with threaded_http_server({"/only/rlog.zst"}) as (base_url, _):
      res = eval_source({0: [f"{base_url}/only/rlog.zst"]})
      assert res == {0: f"{base_url}/only/rlog.zst"}

  def test_eval_source_concurrent_regression(self):
    existing = {f"/seg/{i}/rlog.zst" for i in range(12)}
    with threaded_http_server(existing, delay_s=0.03) as (base_url, state):
      files: dict[int, list[str] | str] = {i: [f"{base_url}/seg/{i}/rlog.zst", f"{base_url}/seg/{i}/rlog.bz2"] for i in range(12)}
      result = eval_source(files)

    assert len(result) == 12
    assert list(result.keys()) == list(range(12))
    assert state["max_active"] > 1, f"Expected concurrent HEAD probes, got max_active={state['max_active']}"

  def test_url_file_pool_manager_thread_safe(self):
    URLFile.reset()
    created = []
    orig_pool_manager = URLFile.pool_manager

    with mock.patch("openpilot.tools.lib.url_file.PoolManager", wraps=URLFile.pool_manager.__globals__["PoolManager"]) as pm_cls:
      barrier = threading.Barrier(16)

      def get_pm(_):
        barrier.wait()
        return orig_pool_manager()

      with ThreadPoolExecutor(max_workers=16) as executor:
        managers = list(executor.map(get_pm, range(16)))
      created.append(pm_cls.call_count)

    assert created[0] == 1
    assert len({id(m) for m in managers}) == 1


class TestResolveRouteFiles(OpenpilotTestCase):
  def setUp(self):
    super().setUp()
    filereader.file_exists.cache_clear()
    filereader.internal_source_available.cache_clear()

  def tearDown(self):
    filereader.file_exists.cache_clear()
    filereader.internal_source_available.cache_clear()
    super().tearDown()

  def test_tail_stops_at_first_missing_and_spans_windows(self):
    # API has segment 0; internal has contiguous tail 1..18, gap at 19, and 20 present (must not be included).
    sr = SegmentRange(TEST_ROUTE)
    prefix = f"/{sr.dongle_id}/{sr.log_id}"
    tail_end = TAIL_PROBE_WINDOW + 2  # 18, spans > 1 window
    existing = {f"{prefix}/{seg}/rlog.zst" for seg in range(tail_end + 1)}
    existing.add(f"{prefix}/{tail_end + 2}/rlog.zst")  # segment 20 beyond gap at 19
    # Partial camera availability
    for seg in range(tail_end + 1):
      if seg % 2 == 0:
        existing.add(f"{prefix}/{seg}/fcamera.hevc")
      if seg % 3 == 0:
        existing.add(f"{prefix}/{seg}/qcamera.ts")

    with threaded_http_server(existing, delay_s=0.005) as (base_url, _):
      api_response = {
        "logs": [f"{base_url}{prefix}/0/rlog.zst"],
        "cameras": [f"{base_url}{prefix}/0/fcamera.hevc"],
      }
      with (
        mock.patch("openpilot.tools.lib.api.CommaApi.get", return_value=api_response),
        mock.patch("openpilot.tools.lib.auth_config.get_token", return_value="tok"),
        mock.patch("openpilot.tools.lib.filereader.DATA_ENDPOINT", base_url),
        mock.patch("openpilot.tools.lib.file_sources.DATA_ENDPOINT", base_url),
        mock.patch(
          "openpilot.tools.lib.file_sources.internal_source",
          side_effect=lambda sr_, segs, fns: internal_source(sr_, segs, fns, endpoint_url=base_url),
        ),
      ):
        result = resolve_route_files(TEST_ROUTE, begin=0, end=-1, selector="a")

    expected_segs = list(range(tail_end + 1))
    assert list(result.keys()) == expected_segs
    assert (tail_end + 1) not in result
    assert (tail_end + 2) not in result
    for seg in expected_segs:
      assert result[seg]["rlog"] == f"{base_url}{prefix}/{seg}/rlog.zst"
      if seg % 2 == 0:
        assert result[seg]["narrow_road"] == f"{base_url}{prefix}/{seg}/fcamera.hevc"
      else:
        assert "narrow_road" not in result[seg]
      if seg % 3 == 0:
        assert result[seg]["qcamera"] == f"{base_url}{prefix}/{seg}/qcamera.ts"
      else:
        assert "qcamera" not in result[seg]
      assert "cabin" not in result[seg]
      assert "wide_road" not in result[seg]

  def test_tail_and_camera_internal_errors(self):
    # API has segment 0. Tail has segments 1 and 2, then segment 3 raises an internal error.
    # Camera stream 'cabin' also raises an internal error while other cameras succeed.
    sr = SegmentRange(TEST_ROUTE)
    prefix = f"http://internal.test/{sr.dongle_id}/{sr.log_id}"

    def fake_internal_source(sr_, segs, fns):
      if fns == FileName.RLOG:
        if 3 in segs:
          raise RuntimeError("tail failure at seg 3")
        return {s: f"{prefix}/{s}/rlog.zst" for s in segs if s in (1, 2)}
      if fns == FileName.QLOG:
        if 3 in segs:
          raise RuntimeError("qlog failure at seg 3")
        return {}
      if fns == FileName.DCAMERA:
        raise RuntimeError("cabin unavailable")
      if fns == FileName.FCAMERA:
        return {s: f"{prefix}/{s}/fcamera.hevc" for s in segs}
      return {}

    stderr_buf = io.StringIO()
    with (
      mock.patch("openpilot.tools.lib.api.CommaApi.get", return_value={"logs": [f"{prefix}/0/rlog.zst"]}),
      mock.patch("openpilot.tools.lib.auth_config.get_token", return_value="tok"),
      mock.patch("openpilot.tools.lib.filereader.DATA_ENDPOINT", "http://internal.test/"),
      mock.patch("openpilot.tools.lib.file_sources.internal_source", side_effect=fake_internal_source),
      mock.patch("sys.stderr", stderr_buf),
    ):
      result = resolve_route_files(TEST_ROUTE, begin=0, end=-1, selector="a")

    assert list(result.keys()) == [0, 1, 2]
    assert "Internal discovery stopped at segment 3; keeping resolved logs" in stderr_buf.getvalue()
    for seg in (0, 1, 2):
      assert result[seg]["rlog"] == f"{prefix}/{seg}/rlog.zst"
      assert result[seg]["narrow_road"] == f"{prefix}/{seg}/fcamera.hevc"
      assert "cabin" not in result[seg]

  def test_resolve_route_files_concurrent_regression(self):
    sr = SegmentRange(TEST_ROUTE)
    prefix = f"/{sr.dongle_id}/{sr.log_id}"
    num_segs = 10
    existing = set()
    for seg in range(num_segs):
      existing.add(f"{prefix}/{seg}/rlog.zst")
      for cam in ("fcamera.hevc", "dcamera.hevc", "ecamera.hevc", "qcamera.ts"):
        existing.add(f"{prefix}/{seg}/{cam}")

    with threaded_http_server(existing, delay_s=0.02) as (base_url, state):
      with (
        mock.patch("openpilot.tools.lib.api.CommaApi.get", return_value={}),
        mock.patch("openpilot.tools.lib.auth_config.get_token", return_value="tok"),
        mock.patch("openpilot.tools.lib.filereader.DATA_ENDPOINT", base_url),
        mock.patch("openpilot.tools.lib.file_sources.DATA_ENDPOINT", base_url),
        mock.patch(
          "openpilot.tools.lib.file_sources.internal_source",
          side_effect=lambda sr_, segs, fns: internal_source(sr_, segs, fns, endpoint_url=base_url),
        ),
      ):
        result = resolve_route_files(TEST_ROUTE, begin=0, end=num_segs - 1, selector="r")

    assert list(result.keys()) == list(range(num_segs))
    for seg in range(num_segs):
      assert set(result[seg].keys()) == {"rlog", "narrow_road", "cabin", "wide_road", "qcamera"}
    assert state["max_active"] > 1, f"Expected concurrent probes in resolve_route_files, got max_active={state['max_active']}"

  def test_resolve_route_files_internal_unavailable(self):
    sr = SegmentRange(TEST_ROUTE)
    prefix = f"http://api.test/{sr.dongle_id}/{sr.log_id}"
    api_response = {"logs": [f"{prefix}/0/rlog.zst"]}
    with (
      mock.patch("openpilot.tools.lib.api.CommaApi.get", return_value=api_response),
      mock.patch("openpilot.tools.lib.auth_config.get_token", return_value="tok"),
      mock.patch("openpilot.tools.lib.filereader.DATA_ENDPOINT", "http://internal.test/"),
      mock.patch("openpilot.tools.lib.file_sources.internal_source", side_effect=InternalUnavailableException),
    ):
      result = resolve_route_files(TEST_ROUTE, begin=0, end=-1, selector="a")
    assert result == {0: {"rlog": f"{prefix}/0/rlog.zst"}}


class TestCommaCarSegmentsBatch(OpenpilotTestCase):
  def setUp(self):
    super().setUp()
    filereader.file_exists.cache_clear()

  def tearDown(self):
    filereader.file_exists.cache_clear()
    super().tearDown()

  def test_comma_car_segments_source_batches_lfs_and_handles_per_object_errors(self):
    # Set up a local HTTP server acting as both huggingface raw repo and Git LFS batch endpoint.
    sr = SegmentRange(TEST_ROUTE)
    route_path = sr.route_name.replace("|", "/")
    pointers = {
      0: ("a" * 64, 1000),
      1: ("b" * 64, 2000),  # will return per-object LFS error
      2: ("c" * 64, 3000),
    }
    raw_seg = 3  # non-LFS raw file (application/octet-stream)

    batch_posts: list[dict] = []
    lock = threading.Lock()
    head_active = {"active": 0, "max_active": 0}

    class LFSHandler(http.server.BaseHTTPRequestHandler):
      def log_message(self, format, *args):  # noqa: A002
        pass

      def do_HEAD(self):
        with lock:
          head_active["active"] += 1
          head_active["max_active"] = max(head_active["max_active"], head_active["active"])
        try:
          time.sleep(0.02)
          if self.path.startswith("/huggingface/raw/main/segments/"):
            seg = int(self.path.split("/")[-2])
            if seg in pointers:
              self.send_response(200)
              self.send_header("Content-Type", "text/plain; charset=utf-8")
              self.end_headers()
              return
            if seg == raw_seg:
              self.send_response(200)
              self.send_header("Content-Type", "application/octet-stream")
              self.send_header("Content-Length", "500")
              self.end_headers()
              return
          if self.path.startswith("/lfs-download/"):
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            return
          self.send_response(404)
          self.end_headers()
        finally:
          with lock:
            head_active["active"] -= 1

      def do_GET(self):
        if self.path.startswith("/huggingface/raw/main/segments/"):
          seg = int(self.path.split("/")[-2])
          if seg in pointers:
            oid, size = pointers[seg]
            body = f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {size}\n".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

      def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode())
        with lock:
          batch_posts.append(payload)

        port = server.server_port
        resp_objects = []
        for obj in payload["objects"]:
          if obj["oid"] == "b" * 64:
            resp_objects.append({
              "oid": obj["oid"],
              "size": obj["size"],
              "error": {"code": 404, "message": "Object does not exist"},
            })
          else:
            resp_objects.append({
              "oid": obj["oid"],
              "size": obj["size"],
              "actions": {"download": {"href": f"http://127.0.0.1:{port}/lfs-download/{obj['oid']}"}},
            })

        body = json.dumps({"transfer": "basic", "objects": resp_objects}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.git-lfs+json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    server = _ThreadedHTTPServer(("127.0.0.1", 0), LFSHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
      port = server.server_port
      repo_base = f"http://127.0.0.1:{port}/huggingface"
      with (
        mock.patch.object(comma_car_segments, "COMMA_CAR_SEGMENTS_REPO", repo_base),
        mock.patch.object(comma_car_segments, "COMMA_CAR_SEGMENTS_LFS_INSTANCE", repo_base),
        mock.patch.object(comma_car_segments, "COMMA_CAR_SEGMENTS_BRANCH", "main"),
      ):
        result = comma_car_segments_source(sr, [0, 1, 2, 3], FileName.RLOG)
    finally:
      server.shutdown()
      server.server_close()
      thread.join(timeout=5)

    # All 3 LFS pointers must be resolved in a single batch POST request
    assert len(batch_posts) == 1
    assert len(batch_posts[0]["objects"]) == 3
    assert head_active["max_active"] > 1

    # Segment 1 had a per-object LFS error and should be cleanly omitted; 0, 2, and raw segment 3 succeed
    assert list(result.keys()) == [0, 2, 3]
    assert result[0] == f"http://127.0.0.1:{port}/lfs-download/{'a' * 64}"
    assert result[2] == f"http://127.0.0.1:{port}/lfs-download/{'c' * 64}"
    assert result[3] == f"{repo_base}/raw/main/segments/{route_path}/3/rlog.zst"
