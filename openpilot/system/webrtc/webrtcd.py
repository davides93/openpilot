#!/usr/bin/env python3

import argparse
import asyncio
import contextlib
import hmac
import json
import logging
import os
import secrets
import signal
import socket
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from openpilot.system.webrtc.device.bitrate import LivestreamBitrateController
from openpilot.system.webrtc.device.messaging import CerealIncomingMessageProxy, CerealOutgoingMessageProxy, DynamicPubMaster
from openpilot.system.webrtc.helpers import (
  StreamRequestBody,
  WEBRTCD_TOKEN_ENV,
  is_loopback_host,
  write_webrtcd_token,
)
from openpilot.system.webrtc.schema import generate_field
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.cereal import messaging, log

SESSION_TIMEOUT_SECONDS = 300
MAX_REQUEST_BODY_BYTES = 64 * 1024
WEBRTCD_ALLOW_BRIDGE_SERVICES_IN_ENV = "WEBRTCD_ALLOW_BRIDGE_SERVICES_IN"


class _RequestError(Exception):
  def __init__(self, status: int, message: str):
    super().__init__(message)
    self.status = status
    self.message = message


def _default_allowed_bridge_services_in() -> frozenset[str]:
  try:
    cp_bytes = Params().get("CarParamsPersistent")
    if cp_bytes is not None:
      from opendbc.car.structs import car
      with car.CarParams.from_bytes(cp_bytes) as CP:
        if CP.notCar:
          return frozenset({"testJoystick"})
  except Exception:
    logging.getLogger("webrtcd").warning("Failed to inspect CarParamsPersistent for bridge_services_in allowlist")
  return frozenset()


def resolve_auth_token(host: str, explicit_token: str | None = None) -> str:
  token = (explicit_token if explicit_token is not None else os.environ.get(WEBRTCD_TOKEN_ENV, "")).strip()
  if token:
    return token
  if not is_loopback_host(host):
    raise ValueError(f"Refusing to bind webrtcd to non-loopback host {host!r} without an explicit auth token (pass --auth-token or set {WEBRTCD_TOKEN_ENV}).")
  generated = secrets.token_urlsafe(32)
  write_webrtcd_token(generated)
  return generated


# ice candidate parser for logging
def _ice_candidates(sdp: str) -> list[str]:
  return [line.removeprefix("a=") for line in sdp.splitlines() if line.startswith("a=candidate:")]

# socket trick: route lookup for 8.8.8.8 (nothing is sent or actually connected to)
# return the source interfaces IP which is the default interface of the device
def _default_route_ip() -> str | None:
  s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
  try:
    s.connect(("8.8.8.8", 53))  # selects a route, sends nothing
    return s.getsockname()[0]
  except OSError:
    return None
  finally:
    s.close()


class StreamSession:
  shared_pub_master = DynamicPubMaster([])

  def __init__(self, body: StreamRequestBody, allowed_bridge_services_in: frozenset[str] | None = None):
    from teleoprtc.builder import WebRTCAnswerBuilder

    self.allowed_bridge_services_in = frozenset(allowed_bridge_services_in or ())
    disallowed = [s for s in body.bridge_services_in if s not in self.allowed_bridge_services_in]
    if disallowed:
      raise ValueError(f"Disallowed bridge_services_in: {disallowed}")

    self.identifier = str(uuid.uuid4())
    self.params = Params()
    self.is_body = "testJoystick" in body.bridge_services_in

    builder = WebRTCAnswerBuilder(body.sdp, bind_address=_default_route_ip())

    # create video tracks and add to sdp
    from openpilot.system.webrtc.device.video import LiveStreamVideoStreamTrack
    self.video_enabled = body.enabled
    self.video_tracks = []
    for camera in body.cameras:
      track = LiveStreamVideoStreamTrack(camera, self.video_enabled)
      self.video_tracks.append(track)
      builder.add_video_stream(camera, track)
    self.stream = builder.stream()
    self.bitrate_controller = LivestreamBitrateController(self.stream.get_receiver_report_stats, self.params, self.video_enabled)

    # start proxies
    self.raw = body.raw
    self.incoming_bridge: CerealIncomingMessageProxy | None = None
    self.incoming_bridge_services = body.bridge_services_in
    self.outgoing_bridge: CerealOutgoingMessageProxy | None = None
    if len(body.bridge_services_in) > 0:
      self.incoming_bridge = CerealIncomingMessageProxy(self.shared_pub_master)
    if len(body.bridge_services_out) > 0:
      self.outgoing_bridge = CerealOutgoingMessageProxy(body.bridge_services_out, self.video_enabled, self.raw)

    # async tasks helpers
    self.run_task: asyncio.Task | None = None
    self.background_tasks: list[asyncio.Task] = []
    self._cleanup_lock = asyncio.Lock()
    self._cleanup_done = False

    # logger
    self.logger = logging.getLogger("webrtcd")
    cloudlog.warning(
      "New stream session (%s), video cameras %s, video enabled %s, incoming services %s, outgoing services %s, raw %s",
      self.identifier, [t.id for t in self.video_tracks], body.enabled, body.bridge_services_in, body.bridge_services_out, body.raw,
    )

  def start(self):
    self.run_task = asyncio.create_task(self.run())

  async def stop(self):
    if self.run_task is not None and not self.run_task.done() and self.run_task is not asyncio.current_task():
      self.run_task.cancel()
      with contextlib.suppress(asyncio.CancelledError):
        await self.run_task
    self.run_task = None
    await self.post_run_cleanup()

  async def get_answer(self):
    return await self.stream.start()

  def message_handler(self, message: bytes | str):
    try:
      if self.raw and isinstance(message, bytes):
        service = messaging.log_from_bytes(message).which()
        if service in self.incoming_bridge_services:
          self.shared_pub_master.send(service, message)
        return

      payload = json.loads(message) if isinstance(message, (bytes, str)) else None
      if isinstance(payload, dict):
        msg_type = payload.get("type")

        match msg_type:
          case "livestreamCameraSwitch":
            # only needed for 1 track stream
            if len(self.video_tracks) == 1:
              self.video_tracks[0].switch_camera(payload["data"]["camera"])
          case "livestreamSettings":
            if self.bitrate_controller is not None:
              self.bitrate_controller.set_quality(payload["data"]["quality"])
          case "livestreamVideoEnable":
            video_enabled = payload["data"]["enabled"]
            self.video_enabled = video_enabled
            for track in self.video_tracks:
              track.enable(video_enabled)
            if self.outgoing_bridge is not None:
              self.outgoing_bridge.enable(video_enabled)
            if self.bitrate_controller is not None:
              self.bitrate_controller.enable(video_enabled)
            if not video_enabled:
              self.params.put("LivestreamRequestKeyframe", True)
          case "clockSync":
            pong = json.dumps({"type": "clockSync", "data": {
              "action": "pong", "browserSendTime": payload["data"]["browserSendTime"], "deviceTime": time.time() * 1000, # noqa: TID251
            }})
            self.stream.get_messaging_channel().send(pong)
          case "enableTimingSei":
            for track in self.video_tracks:
              track.timing_sei_enabled = bool(payload["data"]["enabled"])
          case _:
            if msg_type not in self.incoming_bridge_services:
              return
            if self.incoming_bridge is not None:
              self.incoming_bridge.send(message)
    except Exception:
      self.logger.exception("Cereal incoming proxy failure")

  async def run_normal_session(self):
    try:
      await asyncio.wait_for(self.stream.wait_for_disconnection(), timeout=SESSION_TIMEOUT_SECONDS)
    except TimeoutError:
      self.logger.warning("Stream session (%s) timed out after %d s", self.identifier, SESSION_TIMEOUT_SECONDS)
      try:
        self.stream.get_messaging_channel().send(json.dumps({"type": "disconnect", "data": "Session timed out"}))
      except Exception:
        pass

  async def run_body_session(self):
    await self.stream.wait_for_disconnection()

  async def run(self):
    try:
      if self.video_enabled:
        self.params.put("LivestreamRequestKeyframe", True)

      # avoid datachannel race by adding messange_handler immediately
      self.stream.set_message_handler(self.message_handler)

      await asyncio.wait_for(self.stream.wait_for_connection(), timeout=15)
      if self.stream.has_messaging_channel():
        if self.incoming_bridge is not None:
          await self.shared_pub_master.add_services_if_needed(
            self.incoming_bridge_services,
            allowed_services=self.allowed_bridge_services_in,
          )
        if self.outgoing_bridge is not None:
          channel = self.stream.get_messaging_channel()
          self.outgoing_bridge.add_channel(channel)
          self.background_tasks.append(asyncio.create_task(self.outgoing_bridge.run()))
      if self.bitrate_controller is not None:
        self.background_tasks.append(asyncio.create_task(self.bitrate_controller.run()))

      with cloudlog.ctx(session_id=self.identifier):
        cloudlog.warning("webrtcd.session.connected")
      if self.is_body or self.raw:
        await self.run_body_session()
      else:
        await self.run_normal_session()
      with cloudlog.ctx(session_id=self.identifier):
        cloudlog.warning("webrtcd.session.ended")
    except Exception:
      self.logger.exception("Stream session failure")
      with cloudlog.ctx(session_id=self.identifier):
        cloudlog.exception("webrtcd.session.exception")
    finally:
      await self.post_run_cleanup()

  async def post_run_cleanup(self):
    async with self._cleanup_lock:
      if self._cleanup_done:
        return
      self._cleanup_done = True
      self.params.put("LivestreamRequestKeyframe", False)
      for task in self.background_tasks:
        task.cancel()
      await asyncio.gather(*self.background_tasks, return_exceptions=True)
      self.background_tasks.clear()
      for track in self.video_tracks:
        track.stop()
      self.video_tracks.clear()
      await self.stream.stop()


class ServerState:
  def __init__(self, allowed_bridge_services_in: set[str] | frozenset[str] | None = None):
    self.streams: dict[str, StreamSession] = {}
    self.stream_lock = asyncio.Lock()
    self.teardown: asyncio.TimerHandle | None = None
    self.allowed_bridge_services_in: frozenset[str] = frozenset(allowed_bridge_services_in or ())


def schedule_teardown(state: ServerState, delay: float = 5.0):
  if state.teardown is not None:
    state.teardown.cancel()

  def clear():
    if not state.streams:
      Params().put_bool("IsLiveStreaming", False)

  # if nothing connects for a while, tear down livestreaming processes
  state.teardown = asyncio.get_running_loop().call_later(delay, clear)


def _json_response(obj: Any, status: int = 200) -> tuple[int, bytes, str]:
  return (status, json.dumps(obj).encode(), "application/json; charset=utf-8")


def _text_response(text: str, status: int = 200) -> tuple[int, bytes, str]:
  return (status, text.encode(), "text/plain; charset=utf-8")


async def handle_get_stream(state: ServerState, raw_body: bytes, content_type: str) -> tuple[int, bytes, str]:
  if content_type != "application/json":
    return _json_response({"error": "unsupported media type"}, status=415)

  try:
    parsed_body = json.loads(raw_body)
    if not isinstance(parsed_body, dict):
      return _json_response({"error": "bad request"}, status=400)
    body = StreamRequestBody(**parsed_body)
  except (json.JSONDecodeError, TypeError, ValueError):
    return _json_response({"error": "bad request"}, status=400)

  if not isinstance(body.bridge_services_in, list) or not all(isinstance(s, str) for s in body.bridge_services_in):
    return _json_response({"error": "invalid bridge_services_in"}, status=400)

  disallowed = [s for s in body.bridge_services_in if s not in state.allowed_bridge_services_in]
  if disallowed:
    return _json_response({"error": "disallowed bridge_services_in", "services": disallowed}, status=400)

  stream_dict = state.streams

  async with state.stream_lock:
    # don't remove existing connection on prewarm request
    enabled = any(s.run_task and not s.run_task.done() and s.video_enabled for s in stream_dict.values())
    if enabled and not body.enabled:
      return _json_response({"error": "busy", "message": "someone else is connected."})

    for sid, s in list(stream_dict.items()):
      if s.run_task and not s.run_task.done():
        try:
          ch = s.stream.get_messaging_channel()
          ch.send(json.dumps({"type": "disconnect", "data": "Another device has connected, closing this session."}))
        except Exception:
          pass
      await s.stop()
      stream_dict.pop(sid, None)

    session = StreamSession(body, allowed_bridge_services_in=state.allowed_bridge_services_in)
    stream_dict[session.identifier] = session
    try:
      answer = await asyncio.wait_for(session.get_answer(), timeout=30)
      cloudlog.event(
        "webrtcd.session.ice_candidates",
        session_id=session.identifier,
        offer_candidates=_ice_candidates(body.sdp),
        answer_candidates=_ice_candidates(answer.sdp),
      )
    except TimeoutError:
      await session.stop()
      stream_dict.pop(session.identifier, None)
      logging.getLogger("webrtcd").exception("Timed out creating stream answer")
      with cloudlog.ctx(session_id=session.identifier):
        cloudlog.warning("webrtcd.session.answer_timeout")
      raise
    except Exception:
      await session.stop()
      stream_dict.pop(session.identifier, None)
      logging.getLogger("webrtcd").exception("Failed to create stream answer")
      with cloudlog.ctx(session_id=session.identifier):
        cloudlog.exception("webrtcd.session.answer_exception")
      raise
    session.start()

    def remove_finished_session(_: asyncio.Task) -> None:
      stream_dict.pop(session.identifier, None)
      schedule_teardown(state)

    assert session.run_task is not None
    session.run_task.add_done_callback(remove_finished_session)

  return _json_response({"sdp": answer.sdp, "type": answer.type})


async def handle_get_schema(state: ServerState, services_param: str) -> tuple[int, bytes, str]:
  services = services_param.split(",")
  services = [s for s in services if s]
  assert all(s in log.Event.schema.fields and not s.endswith("DEPRECATED") for s in services), "Invalid service name"
  schema_dict = {s: generate_field(log.Event.schema.fields[s]) for s in services}
  return _json_response(schema_dict)


async def handle_post_notify(state: ServerState, payload: Any) -> tuple[int, bytes, str]:
  for session in list(state.streams.values()):
    try:
      ch = session.stream.get_messaging_channel()
      ch.send(json.dumps(payload))
    except Exception:
      continue

  return _text_response("OK")


async def on_shutdown(state: ServerState):
  for session in list(state.streams.values()):
    try:
      ch = session.stream.get_messaging_channel()
      ch.send(json.dumps({"type": "disconnect", "data": "device streaming has been stopped."}))
    except Exception:
      pass
    await session.stop()
  state.streams.clear()


class WebrtcdHandler(BaseHTTPRequestHandler):
  protocol_version = "HTTP/1.1"

  # path -> allowed methods (aiohttp registered POST /stream, POST /notify, GET /schema + its auto HEAD)
  _routes = {
    "/schema": ("GET", "HEAD"),
    "/stream": ("POST",),
    "/notify": ("POST",),
  }

  def _send(self, status: int, body: bytes, content_type: str) -> None:
    self.send_response(status)
    self.send_header("Content-Type", content_type)
    self.send_header("Content-Length", str(len(body)))
    if status == 401:
      self.send_header("WWW-Authenticate", "Bearer")
    if self.close_connection:
      self.send_header("Connection", "close")
    self.end_headers()
    if self.command != "HEAD":
      self.wfile.write(body)

  def _allowed_loopback_hosts(self) -> set[str]:
    assert isinstance(self.server, WebrtcdHTTPServer)
    port = self.server.server_port
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    if port == 80:
      hosts.update({"127.0.0.1", "localhost", "[::1]"})
    return hosts

  def _validate_host_and_origin(self) -> tuple[int, bytes, str] | None:
    assert isinstance(self.server, WebrtcdHTTPServer)
    host_header = (self.headers.get("Host") or "").strip().lower()
    loopback_bound = is_loopback_host(self.server.bound_host)
    allowed_loopback = self._allowed_loopback_hosts() if loopback_bound else set()

    if loopback_bound and host_header not in allowed_loopback:
      return _json_response({"error": "forbidden host"}, status=403)

    origin = self.headers.get("Origin")
    if origin is not None:
      origin_stripped = origin.strip()
      if not origin_stripped or origin_stripped.lower() == "null":
        return _json_response({"error": "forbidden origin"}, status=403)
      parsed_origin = urlparse(origin_stripped)
      origin_netloc = parsed_origin.netloc.lower()
      if parsed_origin.scheme not in ("http", "https") or not origin_netloc:
        return _json_response({"error": "forbidden origin"}, status=403)
      if loopback_bound:
        if origin_netloc not in allowed_loopback:
          return _json_response({"error": "forbidden origin"}, status=403)
      elif not host_header or origin_netloc != host_header:
        return _json_response({"error": "forbidden origin"}, status=403)

    return None

  def _validate_auth(self) -> tuple[int, bytes, str] | None:
    assert isinstance(self.server, WebrtcdHTTPServer)
    expected_token = self.server.auth_token
    auth_header = self.headers.get("Authorization")
    if not expected_token or not auth_header:
      return _json_response({"error": "unauthorized"}, status=401)
    scheme, sep, provided_token = auth_header.strip().partition(" ")
    if not sep or scheme.lower() != "bearer":
      return _json_response({"error": "unauthorized"}, status=401)
    provided_token = provided_token.strip()
    if not provided_token or not hmac.compare_digest(provided_token, expected_token):
      return _json_response({"error": "unauthorized"}, status=401)
    return None

  def _read_body(self) -> bytes:
    all_lengths = self.headers.get_all("Content-Length")
    if not all_lengths:
      raise _RequestError(400, "missing Content-Length")
    if len(all_lengths) > 1:
      raise _RequestError(400, "duplicate Content-Length")
    raw_length = all_lengths[0].strip()
    if not raw_length or not raw_length.isascii() or not raw_length.isdigit():
      raise _RequestError(400, "invalid Content-Length")
    length = int(raw_length)
    if length > MAX_REQUEST_BODY_BYTES:
      self.close_connection = True
      raise _RequestError(413, "payload too large")
    if length == 0:
      return b""
    data = self.rfile.read(length)
    if len(data) != length:
      raise _RequestError(400, "incomplete request body")
    return data

  def _run(self, coro) -> tuple[int, bytes, str]:
    assert isinstance(self.server, WebrtcdHTTPServer)
    return asyncio.run_coroutine_threadsafe(coro, self.server.loop).result()

  def _dispatch_request(self) -> None:
    assert isinstance(self.server, WebrtcdHTTPServer)
    parsed = urlparse(self.path)
    allowed = self._routes.get(parsed.path)

    try:
      host_err = self._validate_host_and_origin()
      if host_err is not None:
        if self.headers.get("Content-Length") or self.headers.get("Transfer-Encoding"):
          self.close_connection = True
        result = host_err
      elif (auth_err := self._validate_auth()) is not None:
        if self.headers.get("Content-Length") or self.headers.get("Transfer-Encoding"):
          self.close_connection = True
        result = auth_err
      elif allowed is None:
        result = _json_response({"error": "not found"}, status=404)
      elif self.command not in allowed:
        result = _json_response({"error": "method not allowed"}, status=405)
      elif parsed.path == "/schema":
        services = parse_qs(parsed.query).get("services", [""])[0]
        result = self._run(handle_get_schema(self.server.state, services))
      elif parsed.path == "/stream":
        result = self._run(handle_get_stream(self.server.state, self._read_body(), self.headers.get_content_type()))
      else:  # /notify
        raw_body = self._read_body()
        try:
          payload = json.loads(raw_body)
        except Exception:
          result = _json_response({"error": "bad request"}, status=400)
        else:
          result = self._run(handle_post_notify(self.server.state, payload))
    except _RequestError as e:
      result = _json_response({"error": e.message}, status=e.status)
    except Exception as e:
      logging.getLogger("webrtcd").exception("Unhandled error handling %s", self.path)
      result = _json_response({"error": "exception", "message": f"{type(e).__name__}: {e}"}, status=500)

    self._send(*result)

  def do_GET(self) -> None:
    self._dispatch_request()

  def do_HEAD(self) -> None:
    self._dispatch_request()

  def do_POST(self) -> None:
    self._dispatch_request()

  def do_PUT(self) -> None:
    self._dispatch_request()

  def do_DELETE(self) -> None:
    self._dispatch_request()

  def do_PATCH(self) -> None:
    self._dispatch_request()

  def do_OPTIONS(self) -> None:
    self._dispatch_request()

  def log_message(self, format: str, *args: object) -> None:  # noqa: A002  # stdlib override
    # silence default access logging; errors are logged explicitly in _dispatch_request
    pass


class WebrtcdHTTPServer(ThreadingHTTPServer):
  daemon_threads = True
  allow_reuse_address = True
  state: ServerState
  loop: asyncio.AbstractEventLoop
  auth_token: str
  bound_host: str


async def _shutdown(server: WebrtcdHTTPServer, state: ServerState, loop: asyncio.AbstractEventLoop) -> None:
  # stop accepting new HTTP connections (blocks until serve_forever returns, so
  # run it off the loop) then tear down active stream sessions.
  await loop.run_in_executor(None, server.shutdown)
  await on_shutdown(state)
  loop.stop()


def prewarm_stream_session_imports() -> None:
  from openpilot.system.webrtc.device.video import LiveStreamVideoStreamTrack
  from teleoprtc.builder import WebRTCAnswerBuilder
  assert LiveStreamVideoStreamTrack
  assert WebRTCAnswerBuilder


def webrtcd_thread(
  host: str,
  port: int,
  auth_token: str | None = None,
  allowed_bridge_services_in: set[str] | frozenset[str] | None = None,
):
  logging.basicConfig(level=logging.INFO, handlers=[logging.StreamHandler()])
  resolved_token = resolve_auth_token(host, auth_token)
  prewarm_start = time.monotonic()
  prewarm_stream_session_imports()
  prewarm_end = time.monotonic()
  logging.getLogger("webrtcd").info(f"webrtc prewarm finished in {(prewarm_end - prewarm_start) * 1000} ms")

  loop = asyncio.new_event_loop()
  asyncio.set_event_loop(loop)
  allowlist = _default_allowed_bridge_services_in() if allowed_bridge_services_in is None else frozenset(allowed_bridge_services_in)
  state = ServerState(allowed_bridge_services_in=allowlist)
  # athenad asks for a stream right after we're up, but the request can die with its athena session
  loop.call_soon(schedule_teardown, state, 30.0)

  server = WebrtcdHTTPServer((host, port), WebrtcdHandler)
  server.state = state
  server.loop = loop
  server.auth_token = resolved_token
  server.bound_host = host

  # serve HTTP on a daemon thread so the asyncio loop can own the main thread
  http_thread = threading.Thread(target=server.serve_forever, name="webrtcd-http", daemon=True)
  http_thread.start()

  shutting_down = False
  shutdown_task = None

  def request_shutdown() -> None:
    nonlocal shutting_down, shutdown_task
    if shutting_down:
      return
    shutting_down = True
    shutdown_task = loop.create_task(_shutdown(server, state, loop))

  for sig in (signal.SIGINT, signal.SIGTERM):
    loop.add_signal_handler(sig, request_shutdown)

  try:
    loop.run_forever()
  finally:
    server.server_close()
    loop.close()


def main():
  parser = argparse.ArgumentParser(description="WebRTC daemon")
  parser.add_argument("--host", type=str, default="127.0.0.1", help="Host to listen on")
  parser.add_argument("--port", type=int, default=5001, help="Port to listen on")
  parser.add_argument("--auth-token", type=str, default=None,
                      help=f"Bearer auth token (required for non-loopback --host; defaults to ${WEBRTCD_TOKEN_ENV})")
  parser.add_argument("--allow-bridge-services-in", type=str, default=os.environ.get(WEBRTCD_ALLOW_BRIDGE_SERVICES_IN_ENV),
                      help="Comma-separated Cereal services allowed for incoming WebRTC bridge messages")
  args = parser.parse_args()

  explicit_token = args.auth_token if args.auth_token is not None else os.environ.get(WEBRTCD_TOKEN_ENV)
  if not is_loopback_host(args.host) and not (explicit_token and explicit_token.strip()):
    parser.error(f"--host {args.host} requires an explicit --auth-token or {WEBRTCD_TOKEN_ENV}")

  allowed_in: frozenset[str] | None = None
  if args.allow_bridge_services_in is not None:
    allowed_in = frozenset(s.strip() for s in args.allow_bridge_services_in.split(",") if s.strip())

  webrtcd_thread(args.host, args.port, auth_token=explicit_token, allowed_bridge_services_in=allowed_in)


if __name__=="__main__":
  main()
