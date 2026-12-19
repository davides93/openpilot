from functools import wraps
import errno
import http.server
import json
import multiprocessing
import os
import requests
import shutil
import subprocess
import socket
import time
import threading
import queue
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from unittest import mock

from websocket import ABNF
from websocket._exceptions import WebSocketConnectionClosedException

from openpilot.common.parameterized import parameterized
from openpilot.common.test import OpenpilotTestCase
from openpilot.cereal import messaging

from openpilot.common.params import Params
from openpilot.common.timeout import Timeout
from openpilot.system.athena import athenad, rpc
from openpilot.system.athena.athenad import MAX_RETRY_COUNT, dispatcher
from openpilot.system.athena.tests.helpers import HTTPRequestHandler, MockWebsocket, MockApi, EchoSocket
from openpilot.selfdrive.test.helpers import http_server_context
from openpilot.common.hardware.hw import Paths


def seed_athena_server(host, port):
  with Timeout(2, 'HTTP Server seeding failed'):
    while True:
      try:
        requests.put(f'http://{host}:{port}/qlog.zst', data='', timeout=10)
        break
      except requests.exceptions.ConnectionError:
        time.sleep(0.1)

def with_upload_handler(func):
  @wraps(func)
  def wrapper(*args, **kwargs):
    end_event = threading.Event()
    thread = threading.Thread(target=athenad.upload_handler, args=(end_event,))
    thread.start()
    try:
      return func(*args, **kwargs)
    finally:
      end_event.set()
      # wake the handler from its blocking queue get
      athenad.cancelled_uploads.add('wakeup')
      athenad.upload_queue.put_nowait(athenad.UploadItem(path='', url='', headers={}, created_at=0, id='wakeup'))
      thread.join()
  return wrapper

def mock_create_connection(mocker):
  return mocker.patch('openpilot.system.athena.athenad.create_connection')

def host():
  with http_server_context(handler=HTTPRequestHandler, setup=seed_athena_server) as (host, port):
    yield f"http://{host}:{port}"

class TestAthenadMethods(OpenpilotTestCase):
  def setup_method(self):
    self.enterContext(mock.patch.object(athenad, "Api", MockApi))
    self.default_params = {
      "DongleId": "0000000000000000",
      "GithubSshKeys": "ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQC307aE+nuHzTAgaJhzSf5v7ZZQW9gaperjhCmyPyl4PzY7T1mDGenTlVTN7yoVFZ9UfO9oMQqo0n1OwDIiqbIFxqnhrHU0cYfj88rI85m5BEKlNu5RdaVTj1tcbaPpQc5kZEolaI1nDDjzV0lwS7jo5VYDHseiJHlik3HH1SgtdtsuamGR2T80q1SyW+5rHoMOJG73IH2553NnWuikKiuikGHUYBd00K1ilVAK2xSiMWJp55tQfZ0ecr9QjEsJ+J/efL4HqGNXhffxvypCXvbUYAFSddOwXUPo5BTKevpxMtH+2YrkpSjocWA04VnTYFiPG6U4ItKmbLOTFZtPzoez private", # noqa: E501
      "GithubUsername": "commaci",
      "AthenadUploadQueue": [],
    }

    self.params = Params()
    for k, v in self.default_params.items():
      self.params.put(k, v, block=True)
    self.params.put_bool("GsmMetered", True, block=True)

    athenad.upload_queue = queue.PriorityQueue()
    athenad.cur_upload_items.clear()
    athenad.cancelled_uploads.clear()

    for i in os.listdir(Paths.log_root()):
      p = os.path.join(Paths.log_root(), i)
      if os.path.isdir(p):
        shutil.rmtree(p)
      else:
        os.unlink(p)

  # *** test helpers ***

  @staticmethod
  def _wait_for_upload():
    now = time.monotonic()
    while time.monotonic() - now < 5:
      if athenad.upload_queue.qsize() == 0:
        break

  @staticmethod
  def _create_file(file: str, parent: str | None = None, data: bytes = b'') -> str:
    fn = os.path.join(Paths.log_root() if parent is None else parent, file)
    os.makedirs(os.path.dirname(fn), exist_ok=True)
    with open(fn, 'wb') as f:
      f.write(data)
    return fn

  @staticmethod
  def _allow_local_uploads(mocker):
    test_sess = requests.Session()
    mocker.patch.object(athenad, "UPLOAD_SESS", test_sess)
    mocker.patch.object(athenad, "is_valid_upload_url",
                        lambda url: isinstance(url, str) and url.startswith(("http://127.0.0.1:", "http://localhost:")))
    return test_sess


  # *** test cases ***

  def test_nav_destination(self):
    set_destination = dispatcher["setNavDestination"]
    destination = {"latitude": 32.875134, "longitude": -117.209777}
    assert set_destination(**destination) == {"success": 1}
    assert self.params.get("NavDestination") == destination

    # out of range and non-finite coordinates are rejected without touching the destination
    for latitude, longitude in [(91, 0), (0, -181), (float('nan'), 0), (0, float('inf'))]:
      with self.assertRaises(TypeError):
        set_destination(latitude, longitude)
      assert self.params.get("NavDestination") == destination

    assert dispatcher["clearNavDestination"]() == {"success": 1}
    assert dispatcher["clearNavDestination"]() == {"success": 1}
    assert self.params.get("NavDestination") is None

  def test_get_message(self):
    with self.assertRaises(TimeoutError) as _:
      dispatcher["getMessage"]("controlsState", timeout=100)

    end_event = multiprocessing.Event()

    pub_sock = messaging.pub_sock("deviceState")

    def send_deviceState():
      while not end_event.is_set():
        msg = messaging.new_message('deviceState')
        pub_sock.send(msg.to_bytes())
        time.sleep(0.01)

    p = multiprocessing.Process(target=send_deviceState)
    p.start()
    time.sleep(0.1)
    try:
      deviceState = dispatcher["getMessage"]("deviceState")
      assert deviceState['deviceState']
    finally:
      end_event.set()
      p.join()

  def test_list_data_directory(self):
    route = '2021-03-29--13-32-47'
    segments = [0, 1, 2, 3, 11]

    filenames = ['qlog.zst', 'qcamera.ts', 'rlog.zst', 'fcamera.hevc', 'ecamera.hevc', 'dcamera.hevc']
    files = [f'{route}--{s}/{f}' for s in segments for f in filenames]
    for file in files:
      self._create_file(file)

    resp = dispatcher["listDataDirectory"]()
    assert resp, 'list empty!'
    assert len(resp) == len(files)

    resp = dispatcher["listDataDirectory"](f'{route}--123')
    assert len(resp) == 0

    prefix = f'{route}'
    expected = list(filter(lambda f: f.startswith(prefix), files))
    resp = dispatcher["listDataDirectory"](prefix)
    assert resp, 'list empty!'
    assert len(resp) == len(expected)

    prefix = f'{route}--1'
    expected = list(filter(lambda f: f.startswith(prefix), files))
    resp = dispatcher["listDataDirectory"](prefix)
    assert resp, 'list empty!'
    assert len(resp) == len(expected)

    prefix = f'{route}--1/'
    expected = list(filter(lambda f: f.startswith(prefix), files))
    resp = dispatcher["listDataDirectory"](prefix)
    assert resp, 'list empty!'
    assert len(resp) == len(expected)

    prefix = f'{route}--1/q'
    expected = list(filter(lambda f: f.startswith(prefix), files))
    resp = dispatcher["listDataDirectory"](prefix)
    assert resp, 'list empty!'
    assert len(resp) == len(expected)

  def test_video_clip_hardware_encoder(self, mocker):
    clip = athenad.VideoClips.Clip("route", "fcamera.hevc", 10, 130, 2, 4, "clip.mp4", 123)
    clips = athenad.VideoClips()
    process = mocker.Mock(stdin=None, returncode=0)
    process.poll.return_value = 0
    popen = mocker.patch("openpilot.system.athena.athenad.subprocess.Popen", return_value=process)
    mocker.patch.object(athenad, "PC", False)

    clips._encode(clip, ["segment0", "segment1"], "output.mp4", 10, 120)

    metadata = json.dumps(asdict(clip), separators=(',', ':'))
    assert popen.call_args.args[0] == [
      os.path.join(athenad.BASEDIR, "openpilot/system/loggerd/encoderd"), "--clip", "output.mp4", "10", "120",
      "--bitrate", "2000000", "--speedup", "4", "--metadata", metadata, "--", "segment0", "segment1",
    ]
    assert popen.call_args.kwargs["stdin"] == athenad.subprocess.DEVNULL

  def test_video_clip_hardware_encoder_failure(self, mocker):
    clip = athenad.VideoClips.Clip("route", "fcamera.hevc", 0, 60, 1, 1, "clip.mp4", 123)
    clips = athenad.VideoClips()
    process = mocker.Mock(stdin=None, returncode=1)
    process.poll.return_value = 1
    mocker.patch("openpilot.system.athena.athenad.subprocess.Popen", return_value=process)
    mocker.patch.object(athenad, "PC", False)

    with self.assertRaisesRegex(RuntimeError, "clip encoder exited with code 1"):
      clips._encode(clip, ["segment"], "output.mp4", 0, 60)

  def test_video_clip_software_fallback(self, mocker):
    clip = athenad.VideoClips.Clip("route", "fcamera.hevc", 10, 30, 3, 2, "clip.mp4", 123)
    clips = athenad.VideoClips()
    stdin = mocker.Mock()
    process = mocker.Mock(stdin=stdin, returncode=0)
    process.poll.return_value = 0
    popen = mocker.patch("openpilot.system.athena.athenad.subprocess.Popen", return_value=process)
    mocker.patch.object(athenad, "PC", True)

    clips._encode(clip, ["segment'0", "segment1"], "output.mp4", 10, 20)

    command = popen.call_args.args[0]
    assert ["-r", "40"] == command[command.index("-r"):command.index("-r") + 2]
    assert ["-ss", "5.0"] == command[command.index("-ss"):command.index("-ss") + 2]
    assert ["-t", "10.0"] == command[command.index("-t"):command.index("-t") + 2]
    assert ["-b:v", "3M"] == command[command.index("-b:v"):command.index("-b:v") + 2]
    writes = [call.args[0] for call in stdin.write.call_args_list]
    assert "file 'file:segment'\\''0'\n" in writes[1]
    assert writes[-1].startswith("file 'file:segment1'")

  def test_video_clip_queue(self, mocker):
    def encode(self, clip, inputs, output_path, start_time, duration):
      with open(output_path, "w") as f:
        f.write(clip.filename)
    mocker.patch.object(athenad.VideoClips, "_encode", encode)
    clips = athenad.VideoClips()
    for filename in ("a.mp4", "b.mp4"):
      clips.createClip("0000000000000000|2021-03-29--13-32-47", 0, 60, {"camera": "fcamera.hevc", "filename": filename, "bitrate": 1, "speedup": 1})
    clips.deleteClip("b.mp4")
    assert [clip.filename for clip in clips._requests()] == ["a.mp4"]

    # requests survive the process that made them
    worker = athenad.fork(clips.worker)
    try:
      with Timeout(5, "clip not encoded"):
        while clips._requests():
          time.sleep(0.01)
    finally:
      worker.kill()
    assert sorted(os.listdir(clips.clip_path)) == [".queue", "a.mp4"]

  def test_video_clip_replaced_while_encoding(self, mocker):
    class Done(BaseException):
      pass
    clips = athenad.VideoClips()
    route = "0000000000000000|2021-03-29--13-32-47"
    def encode(self, clip, inputs, output_path, start_time, duration):
      if clip.source_end_time == 120:
        raise Done  # the worker moved on to the replacement
      clips.createClip(route, 0, 120, {"camera": "fcamera.hevc", "filename": "a.mp4", "bitrate": 1, "speedup": 1})
      with open(output_path, "w") as f:
        f.write("stale")
    mocker.patch.object(athenad.VideoClips, "_encode", encode)
    mocker.patch.object(athenad, "die_with_parent")
    mocker.patch.object(athenad.time, "sleep", side_effect=Done)  # or the queue went idle
    clips.createClip(route, 0, 60, {"camera": "fcamera.hevc", "filename": "a.mp4", "bitrate": 1, "speedup": 1})
    with self.assertRaises(Done):
      clips.worker()
    assert not os.path.exists(os.path.join(clips.clip_path, "a.mp4"))
    assert [clip.source_end_time for clip in clips._requests()] == [120]

  @staticmethod
  def _ffprobe_result(metadata: dict | None = None, returncode: int = 0, stdout: str | None = None):
    if stdout is None:
      if metadata is None:
        stdout = json.dumps({"format": {"tags": {}}})
      else:
        stdout = json.dumps({"format": {"tags": {"ai.comma.clip.settings": json.dumps(metadata)}}})
    return subprocess.CompletedProcess(["ffprobe"], returncode, stdout=stdout, stderr="")

  def test_video_clip_metadata_cache_warm_hit_and_copy(self, mocker):
    clips = athenad.VideoClips()
    self._create_file("a.mp4", parent=clips.clip_path, data=b"clip-a")
    self._create_file("b.mp4", parent=clips.clip_path, data=b"clip-bb")
    meta_by_name = {
      "a.mp4": {"route": "r1", "camera": "fcamera.hevc", "requested_at": 100.0},
      "b.mp4": {"route": "r2", "camera": "fcamera.hevc", "requested_at": 200.0},
    }

    def fake_run(cmd, **kwargs):
      assert kwargs["timeout"] == athenad.FFPROBE_TIMEOUT_S
      return self._ffprobe_result(meta_by_name[os.path.basename(cmd[-1])])

    run_mock = mocker.patch("openpilot.system.athena.athenad.subprocess.run", side_effect=fake_run)

    first = clips.getClipState()
    assert run_mock.call_count == 2
    assert [c["filename"] for c in first["clips"]] == ["b.mp4", "a.mp4"]
    assert first["clips"][0]["status"] == "ready"
    assert first["clips"][0]["size"] == len(b"clip-bb")
    assert first["clips"][0]["fn"] == os.path.join("clips", "b.mp4")

    # Mutating returned dicts must not pollute the shared cache
    first["clips"][0]["status"] = "mutated"
    first["clips"][0]["extra"] = True

    second = clips.getClipState()
    assert run_mock.call_count == 2
    assert [c["filename"] for c in second["clips"]] == ["b.mp4", "a.mp4"]
    assert second["clips"][0]["status"] == "ready"
    assert "extra" not in second["clips"][0]

  def test_video_clip_metadata_cache_invalidation_on_atomic_replace(self, mocker):
    clips = athenad.VideoClips()
    clip_path = self._create_file("a.mp4", parent=clips.clip_path, data=b"v1")
    current_meta = {"route": "r1", "camera": "fcamera.hevc", "requested_at": 100.0}
    run_mock = mocker.patch(
      "openpilot.system.athena.athenad.subprocess.run",
      side_effect=lambda *args, **kwargs: self._ffprobe_result(current_meta),
    )

    state1 = clips.getClipState()
    assert run_mock.call_count == 1
    assert state1["clips"][0]["requested_at"] == 100.0

    # Atomically replace with a new file of the same size (different inode)
    tmp_path = self._create_file(".a.mp4", parent=clips.clip_path, data=b"v2")
    os.replace(tmp_path, clip_path)
    current_meta = {"route": "r1", "camera": "fcamera.hevc", "requested_at": 250.0}

    state2 = clips.getClipState()
    assert run_mock.call_count == 2
    assert state2["clips"][0]["requested_at"] == 250.0

  def test_video_clip_metadata_cache_pruning_and_delete(self, mocker):
    clips = athenad.VideoClips()
    path_a = self._create_file("a.mp4", parent=clips.clip_path, data=b"aaa")
    self._create_file("b.mp4", parent=clips.clip_path, data=b"bbb")
    run_mock = mocker.patch(
      "openpilot.system.athena.athenad.subprocess.run",
      return_value=self._ffprobe_result({"route": "r1", "camera": "fcamera.hevc", "requested_at": 100.0}),
    )

    clips.getClipState()
    assert run_mock.call_count == 2
    assert set(clips._metadata_cache) == {"a.mp4", "b.mp4"}

    # deleteClip evicts immediately
    clips.deleteClip("b.mp4")
    assert "b.mp4" not in clips._metadata_cache
    assert [c["filename"] for c in clips.getClipState()["clips"]] == ["a.mp4"]
    assert run_mock.call_count == 2

    # External unlink prunes on next scan
    os.unlink(path_a)
    assert clips.getClipState()["clips"] == []
    assert clips._metadata_cache == {}

    # Removing clip_path directory clears cache
    self._create_file("c.mp4", parent=clips.clip_path, data=b"ccc")
    clips.getClipState()
    assert set(clips._metadata_cache) == {"c.mp4"}
    shutil.rmtree(clips.clip_path)
    assert clips.getClipState()["clips"] == []
    assert clips._metadata_cache == {}

  def test_video_clip_metadata_negative_cache(self, mocker):
    clips = athenad.VideoClips()
    bad_exit = self._create_file("corrupt.mp4", parent=clips.clip_path, data=b"bad")
    self._create_file("malformed.mp4", parent=clips.clip_path, data=b"not-json")

    def fake_run(cmd, **kwargs):
      name = os.path.basename(cmd[-1])
      if name == "corrupt.mp4":
        return self._ffprobe_result(returncode=1, stdout="")
      return self._ffprobe_result(stdout="not-valid-json")

    run_mock = mocker.patch("openpilot.system.athena.athenad.subprocess.run", side_effect=fake_run)

    assert clips.getClipState()["clips"] == []
    assert run_mock.call_count == 2
    assert set(clips._metadata_cache) == {"corrupt.mp4", "malformed.mp4"}

    # Subsequent poll uses negative cache with zero ffprobe calls
    assert clips.getClipState()["clips"] == []
    assert run_mock.call_count == 2

    # Atomic replacement with a valid clip invalidates the negative cache entry
    tmp_path = self._create_file(".corrupt.mp4", parent=clips.clip_path, data=b"good")
    os.replace(tmp_path, bad_exit)
    run_mock.side_effect = lambda *args, **kwargs: self._ffprobe_result({"route": "r1", "camera": "fcamera.hevc", "requested_at": 300.0})

    state = clips.getClipState()
    assert run_mock.call_count == 3
    assert [c["filename"] for c in state["clips"]] == ["corrupt.mp4"]

  def test_video_clip_metadata_timeout_and_transient_error_not_cached(self, mocker):
    clips = athenad.VideoClips()
    clip_path = self._create_file("slow.mp4", parent=clips.clip_path, data=b"clip")

    # TimeoutExpired is caught cleanly and not negative-cached
    run_mock = mocker.patch(
      "openpilot.system.athena.athenad.subprocess.run",
      side_effect=subprocess.TimeoutExpired(["ffprobe"], athenad.FFPROBE_TIMEOUT_S),
    )
    assert clips.getClipState()["clips"] == []
    assert "slow.mp4" not in clips._metadata_cache
    assert run_mock.call_count == 1

    # Next call retries and succeeds
    run_mock.side_effect = None
    run_mock.return_value = self._ffprobe_result({"route": "r1", "camera": "fcamera.hevc", "requested_at": 150.0})
    state = clips.getClipState()
    assert run_mock.call_count == 2
    assert [c["filename"] for c in state["clips"]] == ["slow.mp4"]

    # Concurrent deletion during non-zero ffprobe does not negative-cache
    clip_vanishing = self._create_file("vanish.mp4", parent=clips.clip_path, data=b"tmp")
    def unlink_during_probe(cmd, **kwargs):
      os.unlink(clip_vanishing)
      return self._ffprobe_result(returncode=1, stdout="")

    run_mock.side_effect = unlink_during_probe
    state = clips.getClipState()
    assert [c["filename"] for c in state["clips"]] == ["slow.mp4"]
    assert "vanish.mp4" not in clips._metadata_cache
    assert os.path.exists(clip_path)

  def test_upload_cb_rechecks_stale_metered(self, mocker):
    sm = mocker.MagicMock(recv_time={'deviceState': 0})
    sm['deviceState'].networkMetered = True  # lags a switch to wifi
    item = athenad.UploadItem(path="qlog", url="http://localhost", headers={}, created_at=0, id='0' * 40)
    mocker.patch.object(athenad, "network_metered", return_value=False)
    athenad.cb(sm, item, 0, 10, 5)
    mocker.patch.object(athenad, "network_metered", return_value=True)
    with self.assertRaises(athenad.AbortTransferException):
      athenad.cb(sm, item, 0, 10, 5)

  def test_strip_extension(self):
    # any requested log file with an invalid extension won't return as existing
    fn = self._create_file('qlog.bz2')
    if fn.endswith('.bz2'):
      assert athenad.strip_zst_extension(fn) == fn

    fn = self._create_file('qlog.zst')
    if fn.endswith('.zst'):
      assert athenad.strip_zst_extension(fn) == fn[:-4]

  @parameterized.expand([True, False], names=("compress",))
  def test_do_upload(self, host, compress, mocker):
    self._allow_local_uploads(mocker)
    # random bytes to ensure rather large object post-compression
    fn = self._create_file('qlog', data=os.urandom(10000 * 1024))

    upload_fn = fn + ('.zst' if compress else '')
    item = athenad.UploadItem(path=upload_fn, url="http://localhost:1238", headers={}, created_at=int(time.time()*1000), id='')  # noqa: TID251
    with self.assertRaises(requests.exceptions.ConnectionError):
      athenad._do_upload(item)

    item = athenad.UploadItem(path=upload_fn, url=f"{host}/qlog.zst", headers={}, created_at=int(time.time()*1000), id='')  # noqa: TID251
    resp = athenad._do_upload(item)
    assert resp.status_code == 201

  def test_upload_file_to_url(self):
    fn = self._create_file('qlog.zst')
    url = "https://commadata2.blob.core.windows.net/qlog.zst"

    resp = dispatcher["uploadFileToUrl"]("qlog.zst", url, {})
    assert resp['enqueued'] == 1
    assert 'failed' not in resp
    assert {"path": fn, "url": url, "headers": {}}.items() <= resp['items'][0].items()
    assert resp['items'][0].get('id') is not None
    assert athenad.upload_queue.qsize() == 1

  def test_upload_file_to_url_duplicate(self):
    self._create_file('qlog.zst')

    url1 = "https://commadata2.blob.core.windows.net/qlog.zst?sig=sig1"
    dispatcher["uploadFileToUrl"]("qlog.zst", url1, {})

    # Upload same file again, but with different signature
    url2 = "https://commadata2.blob.core.windows.net/qlog.zst?sig=sig2"
    resp = dispatcher["uploadFileToUrl"]("qlog.zst", url2, {})
    assert resp == {'enqueued': 0, 'items': []}

  def test_upload_files_to_urls_deduplicates_within_batch(self):
    host = "https://commadata2.blob.core.windows.net"
    self._create_file('qlog.zst')
    self._create_file('rlog.zst')

    resp = dispatcher["uploadFilesToUrls"]([
      {"fn": "qlog.zst", "url": f"{host}/qlog.zst?sig=sig1", "headers": {}},
      {"fn": "qlog.zst", "url": f"{host}/qlog.zst?sig=sig2", "headers": {}},
      {"fn": "rlog.zst", "url": f"{host}/rlog.zst?sig=sig3", "headers": {}},
    ])
    assert resp['enqueued'] == 2
    assert [item['url'] for item in resp['items']] == [f"{host}/qlog.zst?sig=sig1", f"{host}/rlog.zst?sig=sig3"]
    assert athenad.upload_queue.qsize() == 2

  def test_upload_files_to_urls_deduplicates_active_upload(self):
    host = "https://commadata2.blob.core.windows.net"
    fn = self._create_file('qlog.zst')
    self._create_file('rlog.zst')

    athenad.cur_upload_items[0] = None
    athenad.cur_upload_items[1] = athenad.UploadItem(
      path=fn, url=f"{host}/qlog.zst?sig=active", headers={},
      created_at=int(time.time() * 1000), id='active-id', current=True,  # noqa: TID251
    )

    resp = dispatcher["uploadFilesToUrls"]([
      {"fn": "qlog.zst", "url": f"{host}/qlog.zst?sig=new", "headers": {}},
      {"fn": "rlog.zst", "url": f"{host}/rlog.zst?sig=new", "headers": {}},
    ])
    assert resp['enqueued'] == 1
    assert [item['url'] for item in resp['items']] == [f"{host}/rlog.zst?sig=new"]
    assert athenad.upload_queue.qsize() == 1

  def test_upload_files_to_urls_reenqueues_cancelled_item(self):
    host = "https://commadata2.blob.core.windows.net"
    self._create_file('qlog.zst')

    first_resp = dispatcher["uploadFileToUrl"]("qlog.zst", f"{host}/qlog.zst?sig=sig1", {})
    assert first_resp['enqueued'] == 1
    first_id = first_resp['items'][0]['id']
    assert dispatcher["cancelUpload"](first_id) == {"success": 1}

    resp = dispatcher["uploadFilesToUrls"]([
      {"fn": "qlog.zst", "url": f"{host}/qlog.zst?sig=sig2", "headers": {}},
    ])
    assert resp['enqueued'] == 1
    assert resp['items'][0]['url'] == f"{host}/qlog.zst?sig=sig2"
    assert resp['items'][0]['id'] != first_id

  def test_upload_files_to_urls_linear_asdict(self, mocker):
    host = "https://commadata2.blob.core.windows.net"
    for i in range(5):
      athenad.upload_queue.put_nowait(athenad.UploadItem(
        path=f"queued_{i}.zst", url=f"{host}/queued_{i}.zst?sig=q{i}", headers={},
        created_at=int(time.time() * 1000), id=f"queued-{i}",  # noqa: TID251
      ))

    files_data = []
    for i in range(20):
      fn = f"batch_{i}.zst"
      self._create_file(fn)
      files_data.append({"fn": fn, "url": f"{host}/{fn}?sig=s{i}", "headers": {}})

    mocker.patch.object(athenad.UploadQueueCache, "cache")
    asdict_spy = mocker.patch.object(athenad, "asdict", wraps=asdict)

    resp = dispatcher["uploadFilesToUrls"](files_data)
    assert resp['enqueued'] == len(files_data)
    assert asdict_spy.call_count == len(files_data)

  def test_upload_file_to_url_does_not_exist(self):
    not_exists_resp = dispatcher["uploadFileToUrl"]("does_not_exist.zst", "https://commadata2.blob.core.windows.net/does_not_exist.zst", {})
    assert not_exists_resp == {'enqueued': 0, 'items': [], 'failed': ['does_not_exist.zst']}

  def test_upload_url_validation_rejects_unsafe_urls(self):
    fn = self._create_file('qlog.zst')
    disallowed_urls = [
      "http://commadata2.blob.core.windows.net/qlog.zst",
      "http://127.0.0.1:8080/qlog.zst",
      "https://127.0.0.1/qlog.zst",
      "https://localhost/qlog.zst",
      "https://sub.localhost/qlog.zst",
      "https://[::1]/qlog.zst",
      "https://10.0.0.1/qlog.zst",
      "https://172.16.0.1/qlog.zst",
      "https://192.168.1.1/qlog.zst",
      "https://169.254.169.254/latest/meta-data/",
      "https://[fc00::1]/qlog.zst",
      "https://[fe80::1]/qlog.zst",
      "https://[::ffff:127.0.0.1]/qlog.zst",
      "https://224.0.0.1/qlog.zst",
      "https://0.0.0.0/qlog.zst",
      "https://evil.example.com/qlog.zst",
      "https://evilcomma.ai/qlog.zst",
      "https://commadata2.blob.core.windows.net@127.0.0.1/qlog.zst",
      "https://commadata2.blob.core.windows.net:99999/qlog.zst",
      "https://commadata2.blob.core.windows.net/qlog.zst\r\n",
    ]
    for url in disallowed_urls:
      with self.assertRaises(TypeError, msg=f"uploadFileToUrl accepted {url}"):
        dispatcher["uploadFileToUrl"]("qlog.zst", url, {})
      with self.assertRaises(TypeError, msg=f"uploadFilesToUrls accepted {url}"):
        dispatcher["uploadFilesToUrls"]([{"fn": "qlog.zst", "url": url, "headers": {}}])
      item = athenad.UploadItem(path=fn, url=url, headers={}, created_at=int(time.time()*1000), id='')  # noqa: TID251
      with self.assertRaises(ValueError, msg=f"_do_upload accepted {url}"):
        athenad._do_upload(item)

    with self.assertRaises(requests.exceptions.InvalidSchema):
      athenad.UPLOAD_SESS.put("http://127.0.0.1:1238/qlog.zst", data=b"", timeout=1)

  def test_upload_url_validation_allows_trusted_and_custom_hosts(self, mocker):
    for url in (
      "https://commadata2.blob.core.windows.net/commadata2/qlog.zst?sig=abc",
      "https://uploads.comma.ai/qlog.zst",
      "https://api.commadotai.com/v1/upload",
      "https://storage.googleapis.com/bucket/qlog.zst",
      "https://bucket.s3.amazonaws.com/qlog.zst",
    ):
      assert athenad.is_valid_upload_url(url), f"expected allowed url: {url}"

    mocker.patch.object(athenad, "ATHENA_HOST", "wss://athena.selfhosted.example")
    assert athenad.is_valid_upload_url("https://athena.selfhosted.example/upload/qlog.zst")

    mocker.patch.object(athenad, "ATHENA_HOST", "wss://127.0.0.1:8443")
    assert not athenad.is_valid_upload_url("https://127.0.0.1:8443/upload/qlog.zst")

    self.enterContext(mock.patch.dict(os.environ, {"ATHENA_UPLOAD_ALLOWED_HOSTS": "uploads.custom.example, .mybucket.example"}))
    assert athenad.is_valid_upload_url("https://uploads.custom.example/qlog.zst")
    assert athenad.is_valid_upload_url("https://a.mybucket.example/qlog.zst")
    assert not athenad.is_valid_upload_url("http://uploads.custom.example/qlog.zst")

  def test_upload_headers_rejects_sensitive_overrides(self):
    fn = self._create_file('qlog.zst')
    url = "https://commadata2.blob.core.windows.net/qlog.zst"

    assert athenad.UPLOAD_HEADERS({"x-ms-blob-type": "BlockBlob", "Content-Type": "application/octet-stream"})

    for header in ("Host", "host", "Connection", "Keep-Alive", "Proxy-Authorization", "Proxy-Connection",
                   "TE", "Transfer-Encoding", "Upgrade", "Content-Length", "content-length"):
      headers = {header: "injected"}
      with self.assertRaises(TypeError, msg=f"uploadFileToUrl accepted header {header}"):
        dispatcher["uploadFileToUrl"]("qlog.zst", url, headers)
      item = athenad.UploadItem(path=fn, url=url, headers=headers, created_at=int(time.time()*1000), id='')  # noqa: TID251
      with self.assertRaises(ValueError, msg=f"_do_upload accepted header {header}"):
        athenad._do_upload(item)

  def test_upload_dns_rebinding_rejected(self, mocker):
    disallowed_resolved = [
      [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 443))],
      [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("10.0.0.5", 443))],
      [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("169.254.169.254", 443))],
      [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("::1", 443, 0, 0))],
      [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("::ffff:127.0.0.1", 443, 0, 0))],
      [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("20.150.26.4", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("192.168.1.10", 443)),
      ],
    ]
    mock_socket = mocker.patch("openpilot.system.athena.athenad.socket.socket")
    for addrs in disallowed_resolved:
      mocker.patch("openpilot.system.athena.athenad.socket.getaddrinfo", return_value=addrs)
      conn = athenad._UploadHTTPSConnection("commadata2.blob.core.windows.net", port=443)
      with self.assertRaises(ValueError):
        conn._new_conn()
    mock_socket.assert_not_called()

    mocker.patch("openpilot.system.athena.athenad.socket.getaddrinfo", return_value=[
      (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("20.150.26.4", 443)),
    ])
    validated = athenad._resolve_and_validate_upload_addrs("commadata2.blob.core.windows.net", 443)
    assert validated == [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, ("20.150.26.4", 443))]

  def test_do_upload_disables_redirects(self, mocker):
    redirect_hits = []

    class RedirectHandler(http.server.BaseHTTPRequestHandler):
      def do_PUT(self):
        length = int(self.headers.get('Content-Length', '0'))
        self.rfile.read(length)
        if self.path == '/start':
          self.send_response(302)
          self.send_header('Location', '/redirected')
          self.end_headers()
        else:
          redirect_hits.append(self.path)
          self.send_response(201)
          self.end_headers()

      def log_message(self, *args, **kwargs) -> None:
        pass

    self._allow_local_uploads(mocker)
    fn = self._create_file('qlog.zst', data=b'test-data')
    with http_server_context(handler=RedirectHandler) as (srv_host, srv_port):
      item = athenad.UploadItem(path=fn, url=f"http://{srv_host}:{srv_port}/start", headers={},
                                created_at=int(time.time()*1000), id='')  # noqa: TID251
      with self.assertRaisesRegex(ValueError, "upload redirect disallowed: 302"):
        athenad._do_upload(item)
    assert redirect_hits == []

  def test_upload_ssrf_rpc_poc_blocked(self, host):
    self._create_file('boot/0', data=b'secret-log')
    rpc_req = json.dumps({
      "jsonrpc": "2.0", "id": 1, "method": "uploadFileToUrl",
      "params": {"fn": "boot/0", "url": f"{host}/ssrf-canary", "headers": {"X-Canary-Header": "ssrf-marker"}},
    })
    raw_resp = json.loads(rpc.handle(rpc_req))
    assert raw_resp["error"]["code"] == rpc.INVALID_PARAMS
    assert athenad.upload_queue.qsize() == 0

  @with_upload_handler
  def test_upload_handler(self, host, mocker):
    self._allow_local_uploads(mocker)
    fn = self._create_file('qlog.zst')
    item = athenad.UploadItem(path=fn, url=f"{host}/qlog.zst", headers={}, created_at=int(time.time()*1000), id='', allow_cellular=True)  # noqa: TID251

    athenad.upload_queue.put_nowait(item)
    self._wait_for_upload()
    time.sleep(0.1)

    # TODO: verify that upload actually succeeded
    # TODO: also check that metered network raises AbortTransferException
    assert athenad.upload_queue.qsize() == 0

  @parameterized.expand([(500,True), (412,False)], names=("status", "retry"))
  @with_upload_handler
  def test_upload_handler_retry(self, mocker, status, retry):
    mock_put = mocker.patch('openpilot.system.athena.athenad.UPLOAD_SESS.put')
    mock_put.return_value.__enter__.return_value.status_code = status
    fn = self._create_file('qlog.zst')
    item = athenad.UploadItem(path=fn, url="https://commadata2.blob.core.windows.net/qlog.zst", headers={},
                              created_at=int(time.time()*1000), id='', allow_cellular=True)  # noqa: TID251

    athenad.upload_queue.put_nowait(item)
    self._wait_for_upload()
    time.sleep(0.1)

    assert athenad.upload_queue.qsize() == (1 if retry else 0)
    assert mock_put.call_args.kwargs["allow_redirects"] is False

    if retry:
      assert athenad.upload_queue.get().retry_count == 1

  @with_upload_handler
  def test_upload_handler_timeout(self, mocker):
    """When an upload times out or fails to connect it should be placed back in the queue"""
    mocker.patch('openpilot.system.athena.athenad.UPLOAD_SESS.put', side_effect=requests.exceptions.ConnectionError)
    fn = self._create_file('qlog.zst')
    item = athenad.UploadItem(path=fn, url="https://commadata2.blob.core.windows.net/qlog.zst", headers={},
                              created_at=int(time.time()*1000), id='', allow_cellular=True)  # noqa: TID251
    item_no_retry = replace(item, retry_count=MAX_RETRY_COUNT)

    athenad.upload_queue.put_nowait(item_no_retry)
    self._wait_for_upload()
    time.sleep(0.1)

    # Check that upload with retry count exceeded is not put back
    assert athenad.upload_queue.qsize() == 0

    athenad.upload_queue.put_nowait(item)
    self._wait_for_upload()
    time.sleep(0.1)

    # Check that upload item was put back in the queue with incremented retry count
    assert athenad.upload_queue.qsize() == 1
    assert athenad.upload_queue.get().retry_count == 1

  @with_upload_handler
  def test_cancel_upload(self):
    item = athenad.UploadItem(path="qlog.zst", url="http://localhost:44444/qlog.zst", headers={},
                              created_at=int(time.time()*1000), id='0' * 40, allow_cellular=True)  # noqa: TID251
    athenad.upload_queue.put_nowait(item)
    assert dispatcher["cancelUpload"](item.id) == {"success": 1}
    assert self.params.get("AthenadUploadQueue") == []

    self._wait_for_upload()
    time.sleep(0.1)

    assert athenad.upload_queue.qsize() == 0
    assert len(athenad.cancelled_uploads) == 0

  @with_upload_handler
  def test_cancel_expiry(self):
    t_future = datetime.now() - timedelta(days=40)
    ts = int(t_future.strftime("%s")) * 1000

    # Item that would time out if actually uploaded
    fn = self._create_file('qlog.zst')
    item = athenad.UploadItem(path=fn, url="http://localhost:44444/qlog.zst", headers={}, created_at=ts, id='', allow_cellular=True)

    athenad.upload_queue.put_nowait(item)
    athenad.UploadQueueCache.cache(athenad.upload_queue)
    self._wait_for_upload()
    time.sleep(0.1)

    assert athenad.upload_queue.qsize() == 0
    assert self.params.get("AthenadUploadQueue") == []  # not restored by the next session

  def test_list_upload_queue_empty(self):
    items = dispatcher["listUploadQueue"]()
    assert len(items) == 0

  @with_upload_handler
  def test_list_upload_queue_current(self, host: str, mocker):
    self._allow_local_uploads(mocker)
    fn = self._create_file('qlog.zst')
    item = athenad.UploadItem(path=fn, url=f"{host}/qlog.zst", headers={}, created_at=int(time.time()*1000), id='', allow_cellular=True)  # noqa: TID251

    athenad.upload_queue.put_nowait(item)
    self._wait_for_upload()

    items = dispatcher["listUploadQueue"]()
    assert len(items) == 1
    assert items[0]['current']

  def test_list_upload_queue_priority(self):
    priorities = (25, 50, 99, 75, 0)

    for i in priorities:
      fn = f'qlog_{i}.zst'
      fp = self._create_file(fn)
      item = athenad.UploadItem(
        path=fp,
        url=f"http://localhost:44444/{fn}",
        headers={},
        created_at=int(time.time()*1000),  # noqa: TID251
        id='',
        allow_cellular=True,
        priority=i
      )
      athenad.upload_queue.put_nowait(item)

    for i in sorted(priorities):
      assert athenad.upload_queue.get_nowait().priority == i

  def test_list_upload_queue(self):
    item = athenad.UploadItem(path="qlog.zst", url="http://localhost:44444/qlog.zst", headers={},
                              created_at=int(time.time()*1000), id='id', allow_cellular=True)  # noqa: TID251
    athenad.upload_queue.put_nowait(item)

    items = dispatcher["listUploadQueue"]()
    assert len(items) == 1
    assert items[0] == asdict(item)
    assert not items[0]['current']

    assert item.id is not None
    athenad.cancelled_uploads.add(item.id)
    items = dispatcher["listUploadQueue"]()
    assert len(items) == 0

  def test_upload_queue_persistence(self):
    item1 = athenad.UploadItem(path="_", url="_", headers={}, created_at=int(time.time()), id='id1')  # noqa: TID251
    item2 = athenad.UploadItem(path="_", url="_", headers={}, created_at=int(time.time()), id='id2')  # noqa: TID251

    athenad.upload_queue.put_nowait(item1)
    athenad.upload_queue.put_nowait(item2)

    # Ensure canceled items are not persisted
    assert item2.id is not None
    athenad.cancelled_uploads.add(item2.id)

    # serialize item
    athenad.UploadQueueCache.cache(athenad.upload_queue)

    # deserialize item
    athenad.upload_queue.queue.clear()
    athenad.UploadQueueCache.initialize(athenad.upload_queue)

    assert athenad.upload_queue.qsize() == 1
    assert asdict(athenad.upload_queue.queue[-1]) == asdict(item1)

  def test_start_local_proxy(self, mock_create_connection, mocker):
    ws_recv = queue.Queue()
    ws_send = queue.Queue()
    mock_ws = MockWebsocket(ws_recv, ws_send)
    mock_create_connection.return_value = mock_ws

    echo_socket = EchoSocket(0)
    port = echo_socket.socket.getsockname()[1]
    mocker.patch('openpilot.system.athena.athenad.LOCAL_PORT_WHITELIST', {port})
    socket_thread = threading.Thread(target=echo_socket.run)
    socket_thread.start()

    athenad.startLocalProxy('ws://localhost:1234', port)

    ws_recv.put_nowait(b'ping')
    try:
      recv = ws_send.get(timeout=5)
      assert recv == (b'ping', ABNF.OPCODE_BINARY), recv
    finally:
      # signal websocket close to athenad.ws_proxy_recv
      ws_recv.put_nowait(WebSocketConnectionClosedException())
      socket_thread.join()

  def test_get_ssh_authorized_keys(self):
    keys = dispatcher["getSshAuthorizedKeys"]()
    assert keys == self.default_params["GithubSshKeys"]

  def test_get_github_username(self):
    keys = dispatcher["getGithubUsername"]()
    assert keys == self.default_params["GithubUsername"]

  def test_get_version(self):
    resp = dispatcher["getVersion"]()
    keys = ["version", "remote", "branch", "commit", "commit_date"]
    assert list(resp.keys()) == keys
    for k in keys:
      assert isinstance(resp[k], str), f"{k} is not a string"
      assert len(resp[k]) > 0, f"{k} has no value"

  def test_jsonrpc_handler(self, mocker):
    # private queues, so the shutdown wakeup below can't leak into other tests
    for q in ('recv_queue', 'send_queue', 'log_recv_queue'):
      mocker.patch.object(athenad, q, type(getattr(athenad, q))())
    end_event = threading.Event()
    thread = threading.Thread(target=athenad.jsonrpc_handler, args=(end_event,))
    thread.daemon = True
    thread.start()
    try:
      # with params
      athenad.recv_queue.put_nowait(json.dumps({"method": "cancelUpload", "params": ["0" * 40], "jsonrpc": "2.0", "id": 0}))
      _, _, resp = athenad.send_queue.get(timeout=3)
      assert json.loads(resp) == {'result': {'success': 0, 'error': 'not found'}, 'id': 0, 'jsonrpc': '2.0'}
      # without params
      athenad.recv_queue.put_nowait(json.dumps({"method": "getNetworkType", "jsonrpc": "2.0", "id": 0}))
      _, _, resp = athenad.send_queue.get(timeout=3)
      assert json.loads(resp) == {'result': 1, 'id': 0, 'jsonrpc': '2.0'}
      # log forwarding
      athenad.recv_queue.put_nowait(json.dumps({'result': {'success': 1}, 'id': 0, 'jsonrpc': '2.0'}))
      resp = athenad.log_recv_queue.get(timeout=3)
      assert json.loads(resp) == {'result': {'success': 1}, 'id': 0, 'jsonrpc': '2.0'}
    finally:
      end_event.set()
      # wake the handler from its blocking queue get
      athenad.recv_queue.put_nowait(json.dumps({'result': None, 'id': 0, 'jsonrpc': '2.0'}))
      thread.join()

  def test_get_logs_to_send_sorted(self):
    fl = []
    for i in range(10):
      file = f'swaglog.{i:010}'
      self._create_file(file, Paths.swaglog_root())
      fl.append(file)

    # ensure the list is all logs except most recent
    sl = athenad.get_logs_to_send_sorted()
    assert sl == fl[:-1]

  def test_resolve_swaglog_path(self):
    valid_file = self._create_file("swaglog.0000000001", Paths.swaglog_root())
    assert athenad._resolve_swaglog_path("swaglog.0000000001") == os.path.realpath(valid_file)

    outside_dir = os.path.join(os.path.dirname(Paths.swaglog_root()), "outside")
    outside_file = self._create_file("canary.txt", outside_dir)
    escape_link = os.path.join(Paths.swaglog_root(), "escape_link")
    os.symlink(outside_file, escape_link)

    for bad_entry in (outside_file, "../outside/canary.txt", ".", "..", "", "sub/file", "escape_link", "bad\x00name", 123, None):
      assert athenad._resolve_swaglog_path(bad_entry) is None, f"expected {bad_entry!r} to be rejected"

  def test_log_handler_validates_response_ids(self, mocker):
    for q in ("recv_queue", "send_queue", "log_recv_queue"):
      mocker.patch.object(athenad, q, type(getattr(athenad, q))())
    mocker.patch.object(athenad, "PC", False)

    swaglog_root = Paths.swaglog_root()
    outside_dir = os.path.join(os.path.dirname(swaglog_root), "outside")
    canary_abs = self._create_file("canary_abs.txt", outside_dir, data=b"abs")
    canary_rel = self._create_file("canary_rel.txt", outside_dir, data=b"rel")

    # Create two swaglogs: oldest is forwarded, newest is active and not forwarded
    forwarded_name = "swaglog.0000000001"
    unsolicited_name = "swaglog.0000000002"
    forwarded_path = self._create_file(forwarded_name, swaglog_root, data=b"forwarded log")
    unsolicited_path = self._create_file(unsolicited_name, swaglog_root, data=b"active log")

    end_event = threading.Event()
    rpc_thread = threading.Thread(target=athenad.jsonrpc_handler, args=(end_event,), daemon=True)
    log_thread = threading.Thread(target=athenad.log_handler, args=(end_event,), daemon=True)
    rpc_thread.start()
    log_thread.start()
    try:
      # Wait for log_handler to forward the oldest swaglog
      _, _, sent_raw = athenad.send_queue.get(timeout=5)
      sent_msg = json.loads(sent_raw)
      assert sent_msg["method"] == "forwardLogs"
      assert sent_msg["id"] == forwarded_name

      # Feed malicious, unsolicited, non-string, and malformed responses before the valid ack
      payloads = [
        json.dumps({"jsonrpc": "2.0", "id": canary_abs, "result": {"success": 1}}),
        json.dumps({"jsonrpc": "2.0", "id": "../outside/canary_rel.txt", "result": {"success": 1}}),
        json.dumps({"jsonrpc": "2.0", "id": 123, "result": {"success": 1}}),
        json.dumps({"jsonrpc": "2.0", "id": None, "result": {"success": 1}}),
        json.dumps({"jsonrpc": "2.0", "id": unsolicited_name, "result": {"success": 1}}),
        json.dumps({"jsonrpc": "2.0", "id": forwarded_name, "result": None}),
        json.dumps({"jsonrpc": "2.0", "id": forwarded_name, "result": "invalid"}),
        json.dumps({"jsonrpc": "2.0", "id": forwarded_name, "result": {"success": 1}}),
      ]
      for payload in payloads:
        athenad.recv_queue.put_nowait(payload)

      # Wait until the legitimate forwarded swaglog is marked as uploaded
      with Timeout(5, "forwarded swaglog was not marked uploaded"):
        while True:
          try:
            if os.getxattr(forwarded_path, athenad.LOG_ATTR_NAME) == athenad.LOG_ATTR_VALUE_MAX_UNIX_TIME:
              break
          except OSError:
            pass
          time.sleep(0.01)

      # Verify none of the canary or unsolicited files had user.upload written
      for untouched_path in (canary_abs, canary_rel, unsolicited_path):
        with self.assertRaises(OSError) as cm:
          os.getxattr(untouched_path, athenad.LOG_ATTR_NAME)
        assert cm.exception.errno == errno.ENODATA
    finally:
      end_event.set()
      athenad.recv_queue.put_nowait(json.dumps({"jsonrpc": "2.0", "id": 0, "result": None}))
      athenad.log_recv_queue.put_nowait(json.dumps({"jsonrpc": "2.0", "id": 0, "result": None}))
      rpc_thread.join(timeout=5)
      log_thread.join(timeout=5)

