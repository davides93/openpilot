import asyncio
import http.client
import json
import os
import stat
import threading
import time
from pathlib import Path

import fastcapnp as capnp
from openpilot.common.test import OpenpilotTestCase
from openpilot.cereal import messaging, log
from teleoprtc.tracks import VIDEO_CLOCK_RATE

from openpilot.system.webrtc.device.messaging import CerealOutgoingMessageProxy, CerealIncomingMessageProxy, DynamicPubMaster
from openpilot.system.webrtc.helpers import WEBRTCD_TOKEN_ENV, WEBRTCD_TOKEN_PATH_ENV, get_webrtcd_token
from openpilot.system.webrtc.webrtcd import (
  MAX_REQUEST_BODY_BYTES,
  ServerState,
  WebrtcdHTTPServer,
  WebrtcdHandler,
  handle_get_stream,
  resolve_auth_token,
)
from openpilot.system.webrtc.device.video import LiveStreamVideoStreamTrack


def _raw_http_request(
  port: int,
  method: str,
  path: str,
  body: bytes | None = None,
  headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
  conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
  try:
    req_headers = dict(headers or {})
    if "Host" not in req_headers:
      req_headers["Host"] = f"127.0.0.1:{port}"
    conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for k, v in req_headers.items():
      conn.putheader(k, v)
    if body is not None and "Content-Length" not in req_headers:
      conn.putheader("Content-Length", str(len(body)))
    try:
      conn.endheaders(body)
    except (BrokenPipeError, ConnectionResetError):
      pass
    resp = conn.getresponse()
    return resp.status, resp.read()
  finally:
    conn.close()


class TestStreamSession(OpenpilotTestCase):
  def setup_method(self):
    self.loop = asyncio.new_event_loop()

  def teardown_method(self):
    self.loop.stop()
    self.loop.close()

  def _start_test_server(self, auth_token: str = "test-secret-token", allowed_bridge_services_in: set[str] | None = None):
    loop = asyncio.new_event_loop()
    loop_thread = threading.Thread(target=loop.run_forever, daemon=True)
    loop_thread.start()

    state = ServerState(allowed_bridge_services_in=allowed_bridge_services_in)
    server = WebrtcdHTTPServer(("127.0.0.1", 0), WebrtcdHandler)
    server.state = state
    server.loop = loop
    server.auth_token = auth_token
    server.bound_host = "127.0.0.1"

    http_thread = threading.Thread(target=server.serve_forever, daemon=True)
    http_thread.start()

    def cleanup():
      server.shutdown()
      server.server_close()
      http_thread.join(timeout=2)
      loop.call_soon_threadsafe(loop.stop)
      loop_thread.join(timeout=2)
      loop.close()

    self.addCleanup(cleanup)
    return server, server.server_port

  def test_outgoing_proxy(self, mocker):
    test_msg = log.Event.new_message()
    test_msg.logMonoTime = 123
    test_msg.valid = True
    test_msg.customReservedRawData0 = b"test"
    expected_dict = {"type": "customReservedRawData0", "logMonoTime": 123, "valid": True, "data": "test"}
    expected_json = json.dumps(expected_dict).encode()

    channel = mocker.Mock()
    channel.is_open.return_value = True
    proxy = CerealOutgoingMessageProxy(["customReservedRawData0"])
    def mocked_update(t):
      proxy.sm.update_msgs(0, [test_msg])

    mocker.patch.object(messaging.SubMaster, "update", side_effect=mocked_update)
    proxy.add_channel(channel)

    proxy.update()

    channel.send.assert_called_once_with(expected_json)

  def test_outgoing_proxy_raw(self, mocker):
    pm = messaging.PubMaster(["customReservedRawData0"])
    proxy = CerealOutgoingMessageProxy(["customReservedRawData0"], raw=True)
    channel = mocker.Mock()
    channel.is_open.return_value = True
    channel.max_message_size.return_value = 1024
    proxy.add_channel(channel)

    small = messaging.new_message(None, customReservedRawData0=b"test").to_bytes()
    big = messaging.new_message(None, customReservedRawData0=bytes(2048)).to_bytes()
    pm.send("customReservedRawData0", small)
    pm.send("customReservedRawData0", big)
    proxy.update()

    # raw capnp bytes are passed through, messages bigger than the channel's max are dropped
    channel.send.assert_called_once_with(small)

  def test_incoming_proxy(self, mocker):
    tested_msgs = [
      {"type": "customReservedRawData0", "data": "test"}, # primitive
      {"type": "can", "data": [{"address": 0, "dat": "", "src": 0}]}, # list
      {"type": "testJoystick", "data": {"axes": [0, 0], "buttons": [False]}}, # dict
    ]

    mocked_pubmaster = mocker.MagicMock(spec=messaging.PubMaster)

    proxy = CerealIncomingMessageProxy(mocked_pubmaster)

    for msg in tested_msgs:
      proxy.send(json.dumps(msg).encode())

      mocked_pubmaster.send.assert_called_once()
      mt, md = mocked_pubmaster.send.call_args.args
      msg_type = msg["type"]
      assert isinstance(msg_type, str)
      assert mt == msg_type
      assert isinstance(md, capnp._DynamicStructBuilder)
      assert hasattr(md, msg_type)

      mocked_pubmaster.reset_mock()

  def test_livestream_track(self, mocker):
    fake_msg = messaging.new_message("livestreamCabinEncodeData")

    config = {"receive.return_value": fake_msg.to_bytes()}
    mocker.patch("msgq.SubSocket", spec=True, **config)
    track = LiveStreamVideoStreamTrack("driver")

    assert track.id.startswith("driver")

    for i in range(5):
      packet = self.loop.run_until_complete(track.recv())
      if i == 0:
        start_ns = time.monotonic_ns()
        start_pts = packet.pts
      assert abs(i + packet.pts - (start_pts + (((time.monotonic_ns() - start_ns) * VIDEO_CLOCK_RATE) // 1_000_000_000))) < 450 #5ms
      assert bytes(packet) == b""

  def test_stream_rejects_non_json_content_type(self):
    response = self.loop.run_until_complete(handle_get_stream(ServerState(), b"{}", "text/plain"))

    assert response == (415, b'{"error": "unsupported media type"}', "application/json; charset=utf-8")

  def test_http_requires_bearer_token(self):
    token = "valid-test-token"
    _, port = self._start_test_server(auth_token=token)
    stream_body = json.dumps({
      "sdp": "v=0\r\n",
      "cameras": ["road"],
      "enabled": True,
      "bridge_services_in": [],
      "bridge_services_out": ["deviceState"],
    }).encode()
    notify_body = b'{"type":"ping"}'

    for auth_headers in ({}, {"Authorization": "Bearer wrong-token"}, {"Authorization": f"Basic {token}"}):
      st_schema, _ = _raw_http_request(port, "GET", "/schema?services=deviceState", headers=auth_headers)
      st_stream, _ = _raw_http_request(port, "POST", "/stream", body=stream_body,
                                       headers={"Content-Type": "application/json", **auth_headers})
      st_notify, _ = _raw_http_request(port, "POST", "/notify", body=notify_body,
                                       headers={"Content-Type": "application/json", **auth_headers})
      assert st_schema == 401
      assert st_stream == 401
      assert st_notify == 401

    valid_headers = {"Authorization": f"Bearer {token}"}
    st_schema_ok, _ = _raw_http_request(port, "GET", "/schema?services=deviceState", headers=valid_headers)
    st_notify_ok, _ = _raw_http_request(port, "POST", "/notify", body=notify_body,
                                        headers={"Content-Type": "application/json", **valid_headers})
    assert st_schema_ok == 200
    assert st_notify_ok == 200

  def test_http_rejects_forged_host_and_cross_origin(self):
    token = "valid-test-token"
    _, port = self._start_test_server(auth_token=token)
    auth_headers = {"Authorization": f"Bearer {token}"}

    st_schema, _ = _raw_http_request(port, "GET", "/schema?services=deviceState",
                                     headers={"Host": "rebind.example:5001", **auth_headers})
    st_stream, _ = _raw_http_request(port, "POST", "/stream", body=b"{}",
                                     headers={"Host": "rebind.example:5001", "Content-Type": "application/json", **auth_headers})
    st_notify, _ = _raw_http_request(port, "POST", "/notify", body=b'{"type":"ping"}',
                                     headers={"Host": "rebind.example:5001", "Content-Type": "application/json", **auth_headers})
    assert st_schema == 403
    assert st_stream == 403
    assert st_notify == 403

    st_origin, _ = _raw_http_request(port, "GET", "/schema?services=deviceState",
                                     headers={"Origin": "https://evil.example", **auth_headers})
    assert st_origin == 403

  def test_stream_rejects_disallowed_bridge_services_in(self, mocker):
    token = "valid-test-token"
    _, port = self._start_test_server(auth_token=token, allowed_bridge_services_in=set())
    pub_sock_mock = mocker.patch.object(messaging, "pub_sock")

    stream_body = json.dumps({
      "sdp": "v=0\r\n",
      "cameras": ["road"],
      "enabled": True,
      "bridge_services_in": ["carControl"],
      "bridge_services_out": ["deviceState"],
    }).encode()
    status, resp_body = _raw_http_request(
      port,
      "POST",
      "/stream",
      body=stream_body,
      headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    assert status == 400
    assert "carControl" in resp_body.decode()
    pub_sock_mock.assert_not_called()

  def test_dynamic_pub_master_enforces_allowlist(self, mocker):
    pub_sock_mock = mocker.patch.object(messaging, "pub_sock")
    pm = DynamicPubMaster([], allowed_services={"testJoystick"})
    with self.assertRaisesRegex(ValueError, "Disallowed bridge_services_in"):
      self.loop.run_until_complete(pm.add_services_if_needed(["carControl"]))
    pub_sock_mock.assert_not_called()

  def test_http_rejects_invalid_content_length_and_oversized_body(self):
    token = "valid-test-token"
    _, port = self._start_test_server(auth_token=token)
    base_headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}

    st_neg, _ = _raw_http_request(port, "POST", "/notify", body=None,
                                  headers={"Content-Length": "-1", **base_headers})
    assert st_neg == 400

    st_nan, _ = _raw_http_request(port, "POST", "/notify", body=None,
                                  headers={"Content-Length": "not-a-number", **base_headers})
    assert st_nan == 400

    st_missing, _ = _raw_http_request(port, "POST", "/notify", body=None, headers=base_headers)
    assert st_missing == 400

    oversized_len = MAX_REQUEST_BODY_BYTES + 1
    st_big, _ = _raw_http_request(port, "POST", "/notify", body=b" " * oversized_len,
                                  headers={"Content-Length": str(oversized_len), **base_headers})
    assert st_big == 413

  def test_resolve_auth_token_permissions_and_non_loopback_guard(self):
    os.environ.pop(WEBRTCD_TOKEN_ENV, None)
    token_path = Path(os.environ.get("HOME", "/tmp")) / f".webrtcd_test_token_{os.getpid()}"
    os.environ[WEBRTCD_TOKEN_PATH_ENV] = str(token_path)
    self.addCleanup(lambda: token_path.unlink(missing_ok=True))

    generated = resolve_auth_token("127.0.0.1")
    assert len(generated) >= 32
    assert get_webrtcd_token() == generated
    mode = stat.S_IMODE(token_path.stat().st_mode)
    assert mode == 0o600

    with self.assertRaisesRegex(ValueError, "non-loopback"):
      resolve_auth_token("0.0.0.0")

    assert resolve_auth_token("0.0.0.0", explicit_token="lan-secret") == "lan-secret"
