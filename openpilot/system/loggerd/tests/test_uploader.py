import http.server
import os
import shutil
import socket
import threading
import logging
import json
from pathlib import Path
from unittest import mock

import requests
from openpilot.common.hardware.hw import Paths
from openpilot.selfdrive.test.helpers import http_server_context

from openpilot.common.swaglog import cloudlog
import openpilot.system.loggerd.uploader as uploader_mod
import openpilot.system.loggerd.xattr_cache as xattr_cache
from openpilot.system.loggerd.uploader import clear_locks, main, Uploader, UPLOAD_ATTR_NAME, UPLOAD_ATTR_VALUE
from openpilot.system.loggerd.xattr_cache import setxattr

from openpilot.system.loggerd.tests.loggerd_tests_common import MockResponse, UploaderTestCase


class FakeLogHandler(logging.Handler):
  def __init__(self):
    logging.Handler.__init__(self)
    self.condition = threading.Condition()
    self.reset()

  def reset(self):
    with self.condition:
      self.upload_order = []
      self.upload_ignored = []

  def emit(self, record):
    try:
      j = json.loads(record.getMessage())
      with self.condition:
        if j["event"] == "upload_success":
          self.upload_order.append(j["key"])
        if j["event"] == "upload_ignored":
          self.upload_ignored.append(j["key"])
        self.condition.notify_all()
    except Exception:
      pass

  def wait_for_uploads(self, count: int, ignored: bool = False):
    uploads = self.upload_ignored if ignored else self.upload_order
    with self.condition:
      assert self.condition.wait_for(lambda: len(uploads) >= count, timeout=1), "Uploader did not process all files"

log_handler = FakeLogHandler()
cloudlog.addHandler(log_handler)


class TestUploader(UploaderTestCase):
  def setup_method(self):
    super().openpilot_setup_method()
    log_handler.reset()

  def start_thread(self):
    self.end_event = threading.Event()
    self.up_thread = threading.Thread(target=main, args=[self.end_event])
    self.up_thread.daemon = True
    self.up_thread.start()

  def join_thread(self):
    self.end_event.set()
    self.up_thread.join()

  def gen_files(self, lock=False, xattr: bytes | None = None, boot=True) -> list[Path]:
    f_paths = []
    for t in ["qlog", "rlog", "dcamera.hevc", "fcamera.hevc"]:
      f_paths.append(self.make_file_with_data(self.seg_dir, t, 1, lock=lock, upload_xattr=xattr))

    if boot:
      f_paths.append(self.make_file_with_data("boot", f"{self.seg_dir}", 1, lock=lock, upload_xattr=xattr))
    return f_paths

  def gen_order(self, seg1: list[int], seg2: list[int], boot=True) -> list[str]:
    keys = []
    if boot:
      keys += [f"boot/{self.seg_format.format(i)}.zst" for i in seg1]
      keys += [f"boot/{self.seg_format2.format(i)}.zst" for i in seg2]
    keys += [f"{self.seg_format.format(i)}/qlog.zst" for i in seg1]
    keys += [f"{self.seg_format2.format(i)}/qlog.zst" for i in seg2]
    return keys

  def test_upload(self):
    self.gen_files(lock=False)
    exp_order = self.gen_order([self.seg_num], [])

    self.start_thread()
    log_handler.wait_for_uploads(len(exp_order))
    self.join_thread()

    assert len(log_handler.upload_ignored) == 0, "Some files were ignored"
    assert not len(log_handler.upload_order) < len(exp_order), "Some files failed to upload"
    assert not len(log_handler.upload_order) > len(exp_order), "Some files were uploaded twice"
    for f_path in exp_order:
      assert os.getxattr((Path(Paths.log_root()) / f_path).with_suffix(""), UPLOAD_ATTR_NAME) == UPLOAD_ATTR_VALUE, "All files not uploaded"

    assert log_handler.upload_order == exp_order, "Files uploaded in wrong order"

  def test_upload_with_wrong_xattr(self):
    self.gen_files(lock=False, xattr=b'0')
    exp_order = self.gen_order([self.seg_num], [])

    self.start_thread()
    log_handler.wait_for_uploads(len(exp_order))
    self.join_thread()

    assert len(log_handler.upload_ignored) == 0, "Some files were ignored"
    assert not len(log_handler.upload_order) < len(exp_order), "Some files failed to upload"
    assert not len(log_handler.upload_order) > len(exp_order), "Some files were uploaded twice"
    for f_path in exp_order:
      assert os.getxattr((Path(Paths.log_root()) / f_path).with_suffix(""), UPLOAD_ATTR_NAME) == UPLOAD_ATTR_VALUE, "All files not uploaded"

    assert log_handler.upload_order == exp_order, "Files uploaded in wrong order"

  def test_upload_ignored(self):
    self.set_ignore()
    self.gen_files(lock=False)
    exp_order = self.gen_order([self.seg_num], [])

    self.start_thread()
    log_handler.wait_for_uploads(len(exp_order), ignored=True)
    self.join_thread()

    assert len(log_handler.upload_order) == 0, "Some files were not ignored"
    assert not len(log_handler.upload_ignored) < len(exp_order), "Some files failed to ignore"
    assert not len(log_handler.upload_ignored) > len(exp_order), "Some files were ignored twice"
    for f_path in exp_order:
      assert os.getxattr((Path(Paths.log_root()) / f_path).with_suffix(""), UPLOAD_ATTR_NAME) == UPLOAD_ATTR_VALUE, "All files not ignored"

    assert log_handler.upload_ignored == exp_order, "Files ignored in wrong order"

  def test_upload_files_in_create_order(self):
    seg1_nums = [0, 1, 2, 10, 20]
    for i in seg1_nums:
      self.seg_dir = self.seg_format.format(i)
      self.gen_files(boot=False)
    seg2_nums = [5, 50, 51]
    for i in seg2_nums:
      self.seg_dir = self.seg_format2.format(i)
      self.gen_files(boot=False)

    exp_order = self.gen_order(seg1_nums, seg2_nums, boot=False)

    self.start_thread()
    log_handler.wait_for_uploads(len(exp_order))
    self.join_thread()

    assert len(log_handler.upload_ignored) == 0, "Some files were ignored"
    assert not len(log_handler.upload_order) < len(exp_order), "Some files failed to upload"
    assert not len(log_handler.upload_order) > len(exp_order), "Some files were uploaded twice"
    for f_path in exp_order:
      assert os.getxattr((Path(Paths.log_root()) / f_path).with_suffix(""), UPLOAD_ATTR_NAME) == UPLOAD_ATTR_VALUE, "All files not uploaded"

    assert log_handler.upload_order == exp_order, "Files uploaded in wrong order"

  def test_no_upload_with_lock_file(self):
    f_paths = self.gen_files(lock=True, boot=False)
    uploader = Uploader("0000000000000000", Paths.log_root())

    for f_path in f_paths:
      fn = f_path.with_suffix(f_path.suffix.replace(".zst", ""))
      assert all(candidate[2] != str(fn) for candidate in uploader.list_upload_files(metered=False)), "Locked file selected for upload"

  def test_no_upload_with_xattr(self):
    f_paths = self.gen_files(lock=False, xattr=UPLOAD_ATTR_VALUE)
    uploader = Uploader("0000000000000000", Paths.log_root())
    upload_candidates = {candidate[2] for candidate in uploader.list_upload_files(metered=False)}
    assert upload_candidates.isdisjoint(map(str, f_paths)), "Uploaded file selected again"

  def test_clear_locks_on_startup(self, mocker):
    f_paths = self.gen_files(lock=True, boot=False)
    locks_cleared = threading.Event()

    def clear_locks_and_signal(root):
      clear_locks(root)
      locks_cleared.set()

    mocker.patch("openpilot.system.loggerd.uploader.clear_locks", side_effect=clear_locks_and_signal)
    self.start_thread()
    assert locks_cleared.wait(timeout=1), "Uploader did not clear locks on startup"
    self.join_thread()

    for f_path in f_paths:
      lock_path = f_path.with_suffix(f_path.suffix + ".lock")
      assert not lock_path.is_file(), "File lock not cleared on startup"

  def test_immediate_folders_priority_over_segments(self):
    self.make_file_with_data(self.seg_dir, "qlog", 0.01)
    self.make_file_with_data(self.seg_dir, "qcamera.ts", 0.01)
    self.make_file_with_data("crash", "crash_0", 0.01)
    self.make_file_with_data("boot", "boot_0", 0.01)

    uploader = Uploader("0000000000000000", Paths.log_root())
    uploaded_keys = []
    while (candidate := uploader.next_file_to_upload(metered=False)) is not None:
      _, key, fn = candidate
      uploaded_keys.append(key)
      setxattr(fn, UPLOAD_ATTR_NAME, UPLOAD_ATTR_VALUE)

    assert uploaded_keys == [
      "boot/boot_0",
      "crash/crash_0",
      f"{self.seg_dir}/qlog",
      f"{self.seg_dir}/qcamera.ts",
    ]
    assert "boot" not in uploader._completed_segments
    assert "crash" not in uploader._completed_segments

    # New boot/crash files added later must still be picked up
    self.make_file_with_data("crash", "crash_1", 0.01)
    next_candidate = uploader.next_file_to_upload(metered=False)
    assert next_candidate is not None and next_candidate[1] == "crash/crash_1"

  def test_qlog_priority_over_qcamera(self):
    seg0 = self.seg_format.format(0)
    seg1 = self.seg_format.format(1)
    self.make_file_with_data(seg0, "qcamera.ts", 0.01)
    self.make_file_with_data(seg0, "qlog", 0.01)
    self.make_file_with_data(seg1, "qcamera.ts", 0.01)
    self.make_file_with_data(seg1, "qlog.zst", 0.01)

    uploader = Uploader("0000000000000000", Paths.log_root())
    uploaded_keys = []
    while (candidate := uploader.next_file_to_upload(metered=False)) is not None:
      _, key, fn = candidate
      uploaded_keys.append(key)
      setxattr(fn, UPLOAD_ATTR_NAME, UPLOAD_ATTR_VALUE)

    assert uploaded_keys == [
      f"{seg0}/qlog",
      f"{seg0}/qcamera.ts",
      f"{seg1}/qlog.zst",
      f"{seg1}/qcamera.ts",
    ]

  def test_metered_deferred_files_upload_on_unmetered(self):
    self.make_file_with_data(self.seg_dir, "qlog", 0.01)
    self.make_file_with_data(self.seg_dir, "qcamera.ts", 0.01)
    self.make_file_with_data("boot", "boot_recent", 0.01)

    uploader = Uploader("0000000000000000", Paths.log_root())

    # On metered connection, qlog uploads while recent boot/ and unrequested qcamera.ts defer
    first = uploader.next_file_to_upload(metered=True)
    assert first is not None and first[1] == f"{self.seg_dir}/qlog"
    setxattr(first[2], UPLOAD_ATTR_NAME, UPLOAD_ATTR_VALUE)

    assert uploader.next_file_to_upload(metered=True) is None
    assert self.seg_dir not in uploader._completed_segments

    # Switching to unmetered uploads the deferred boot/ file and qcamera.ts
    unmetered_keys = []
    while (candidate := uploader.next_file_to_upload(metered=False)) is not None:
      _, key, fn = candidate
      unmetered_keys.append(key)
      setxattr(fn, UPLOAD_ATTR_NAME, UPLOAD_ATTR_VALUE)

    assert unmetered_keys == ["boot/boot_recent", f"{self.seg_dir}/qcamera.ts"]
    assert self.seg_dir in uploader._completed_segments

  def test_completed_segments_pruned_when_deleted(self):
    seg0 = self.seg_format.format(0)
    seg1 = self.seg_format.format(1)
    self.make_file_with_data(seg0, "qlog", 0.01, upload_xattr=UPLOAD_ATTR_VALUE)
    self.make_file_with_data(seg1, "qlog", 0.01, upload_xattr=UPLOAD_ATTR_VALUE)

    uploader = Uploader("0000000000000000", Paths.log_root())
    assert uploader.next_file_to_upload(metered=False) is None
    assert uploader._completed_segments == {seg0, seg1}

    shutil.rmtree(Path(Paths.log_root()) / seg0)
    assert uploader.next_file_to_upload(metered=False) is None
    assert uploader._completed_segments == {seg1}

  def test_unmetered_scan_avoids_getctime_non_eligible_xattr_and_completed_rescan(self, mocker):
    completed_segs = [self.seg_format.format(i) for i in range(5)]
    backlog_segs = [self.seg_format.format(i) for i in range(5, 7)]

    for seg in completed_segs:
      for fname in ("qlog", "qcamera.ts"):
        self.make_file_with_data(seg, fname, 0.01, upload_xattr=UPLOAD_ATTR_VALUE)
      for fname in ("fcamera.hevc", "rlog.zst"):
        self.make_file_with_data(seg, fname, 0.01)

    for seg in backlog_segs:
      for fname in ("qlog", "qcamera.ts", "fcamera.hevc", "rlog.zst"):
        self.make_file_with_data(seg, fname, 0.01)

    xattr_cache._cached_attributes.clear()

    getctime_spy = mocker.patch.object(os.path, "getctime", wraps=os.path.getctime)
    getxattr_spy = mocker.patch.object(uploader_mod, "getxattr", wraps=uploader_mod.getxattr)
    listdir_spy = mocker.patch.object(os, "listdir", wraps=os.listdir)

    uploader = Uploader("0000000000000000", Paths.log_root())
    drained = []
    while (candidate := uploader.next_file_to_upload(metered=False)) is not None:
      _, key, fn = candidate
      drained.append(key)
      setxattr(fn, UPLOAD_ATTR_NAME, UPLOAD_ATTR_VALUE)

    assert len(drained) == 4
    assert getctime_spy.call_count == 0, "Unmetered scan must not call os.path.getctime"

    queried_basenames = {os.path.basename(call.args[0]) for call in getxattr_spy.call_args_list}
    assert "fcamera.hevc" not in queried_basenames, "getxattr must not be called on fcamera.hevc"
    assert "rlog.zst" not in queried_basenames, "getxattr must not be called on rlog.zst"

    cached_basenames = {os.path.basename(path) for path, _ in xattr_cache._cached_attributes}
    assert cached_basenames.isdisjoint({"fcamera.hevc", "rlog.zst"})

    listdir_paths = [call.args[0] for call in listdir_spy.call_args_list]
    for seg in completed_segs:
      seg_path = os.path.join(Paths.log_root(), seg)
      assert listdir_paths.count(seg_path) == 1, f"Completed segment {seg} was rescanned across backlog steps"

  def test_upload_from_tier1_pruned_segment(self, mocker):
    import openpilot.system.loggerd.deleter as deleter

    seg = self.seg_format.format(0)
    heavy_paths = [self.make_file_with_data(seg, name, 0.01) for name in ("rlog.zst", "fcamera.hevc", "ecamera.hevc", "dcamera.hevc")]
    qlog_path = self.make_file_with_data(seg, "qlog.zst", 0.01)
    qcam_path = self.make_file_with_data(seg, "qcamera.ts", 0.01)

    mocker.patch.object(deleter, "get_available_bytes", return_value=0)
    mocker.patch.object(deleter, "get_available_percent", return_value=0)
    assert deleter.deleter_step() == (True, str(qcam_path.parent))

    for p in heavy_paths:
      assert not p.exists()
    assert qlog_path.exists() and qcam_path.exists()

    uploader = Uploader("0000000000000000", Paths.log_root())
    assert uploader.step(uploader_mod.NetworkType.wifi, metered=False) is True
    assert uploader.last_filename == str(qlog_path)
    assert uploader.step(uploader_mod.NetworkType.wifi, metered=False) is True
    assert uploader.last_filename == str(qcam_path)
    assert uploader.step(uploader_mod.NetworkType.wifi, metered=False) is None

    assert os.getxattr(qlog_path, UPLOAD_ATTR_NAME) == UPLOAD_ATTR_VALUE
    assert os.getxattr(qcam_path, UPLOAD_ATTR_NAME) == UPLOAD_ATTR_VALUE
    assert seg in uploader._completed_segments

  def test_do_upload_rejects_unsafe_urls_and_headers(self, mocker):
    uploader_mod.fake_upload = False
    sample = self.make_file_with_data(self.seg_dir, "qlog", 0.01)
    hits: list[str] = []

    class LoopbackHandler(http.server.BaseHTTPRequestHandler):
      def do_PUT(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        hits.append(self.path)
        self.send_response(200)
        self.end_headers()

      def log_message(self, *args, **kwargs) -> None:
        pass

    uploader = Uploader("0000000000000000", Paths.log_root())
    with http_server_context(handler=LoopbackHandler) as (srv_host, srv_port):
      disallowed_urls = [
        f"http://{srv_host}:{srv_port}/ssrf-upload-direct",
        "http://commadata2.blob.core.windows.net/qlog.zst",
        "https://127.0.0.1/qlog.zst",
        "https://localhost/qlog.zst",
        "https://169.254.169.254/latest/meta-data/",
        "https://[::1]/qlog.zst",
        "https://[::ffff:127.0.0.1]/qlog.zst",
        "https://evil.example.com/qlog.zst",
      ]
      for url in disallowed_urls:
        mocker.patch.object(uploader.api, "get", return_value=MockResponse(json.dumps({"url": url, "headers": {}}), 200))
        with self.assertRaises(ValueError, msg=f"do_upload accepted {url}"):
          uploader.do_upload(f"{self.seg_dir}/qlog", str(sample))

      for header in ("Host", "Connection", "Proxy-Authorization", "Transfer-Encoding", "Content-Length"):
        payload = json.dumps({"url": "https://commadata2.blob.core.windows.net/qlog.zst", "headers": {header: "injected"}})
        mocker.patch.object(uploader.api, "get", return_value=MockResponse(payload, 200))
        with self.assertRaises(ValueError, msg=f"do_upload accepted header {header}"):
          uploader.do_upload(f"{self.seg_dir}/qlog", str(sample))

    assert hits == []
    with self.assertRaises(requests.exceptions.InvalidSchema):
      uploader.session.put("http://127.0.0.1:1238/qlog.zst", data=b"", timeout=1)

  def test_do_upload_rejects_dns_rebinding(self, mocker):
    uploader_mod.fake_upload = False
    sample = self.make_file_with_data(self.seg_dir, "qlog", 0.01)
    uploader = Uploader("0000000000000000", Paths.log_root())
    payload = json.dumps({"url": "https://commadata2.blob.core.windows.net/qlog.zst", "headers": {"x-ms-blob-type": "BlockBlob"}})
    mocker.patch.object(uploader.api, "get", return_value=MockResponse(payload, 200))

    mock_socket = mocker.patch("openpilot.common.signed_url.socket.socket")
    for addrs in (
      [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 443))],
      [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("10.0.0.5", 443))],
      [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("169.254.169.254", 443))],
      [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("::ffff:127.0.0.1", 443, 0, 0))],
    ):
      mocker.patch("openpilot.common.signed_url.socket.getaddrinfo", return_value=addrs)
      with self.assertRaises(ValueError):
        uploader.do_upload(f"{self.seg_dir}/qlog", str(sample))
    mock_socket.assert_not_called()

  def test_do_upload_disables_and_rejects_redirects(self, mocker):
    uploader_mod.fake_upload = False
    sample = self.make_file_with_data(self.seg_dir, "qlog", 0.01)
    uploader = Uploader("0000000000000000", Paths.log_root())
    url = "https://commadata2.blob.core.windows.net/qlog.zst"
    mocker.patch.object(uploader.api, "get", return_value=MockResponse(json.dumps({"url": url, "headers": {}}), 200))

    for status in (301, 302, 307, 308):
      fake_resp = mock.MagicMock(status_code=status)
      put_mock = mocker.patch.object(uploader.session, "put", return_value=fake_resp)
      with self.assertRaisesRegex(ValueError, f"upload redirect disallowed: {status}"):
        uploader.do_upload(f"{self.seg_dir}/qlog", str(sample))
      assert put_mock.call_args.kwargs["allow_redirects"] is False
      fake_resp.close.assert_called_once()

    # Also verify against a live local redirect server when local URL is temporarily permitted
    redirect_hits: list[str] = []

    class RedirectHandler(http.server.BaseHTTPRequestHandler):
      def do_PUT(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        if self.path == "/start":
          self.send_response(307)
          self.send_header("Location", "/redirected")
          self.end_headers()
        else:
          redirect_hits.append(self.path)
          self.send_response(201)
          self.end_headers()

      def log_message(self, *args, **kwargs) -> None:
        pass

    uploader.session = requests.Session()
    mocker.patch.object(uploader_mod, "is_valid_upload_url", lambda u: u.startswith("http://127.0.0.1:"))
    with http_server_context(handler=RedirectHandler) as (srv_host, srv_port):
      mocker.patch.object(uploader.api, "get", return_value=MockResponse(json.dumps({"url": f"http://{srv_host}:{srv_port}/start", "headers": {}}), 200))
      with self.assertRaisesRegex(ValueError, "upload redirect disallowed: 307"):
        uploader.do_upload(f"{self.seg_dir}/qlog", str(sample))
    assert redirect_hits == []

