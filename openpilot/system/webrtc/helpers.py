import contextlib
import ipaddress
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import requests


WEBRTCD_PORT = 5001
WEBRTCD_TOKEN_ENV = "WEBRTCD_AUTH_TOKEN"
WEBRTCD_TOKEN_PATH_ENV = "WEBRTCD_TOKEN_PATH"


def is_loopback_host(host: str) -> bool:
  normalized = host.strip().lower()
  if normalized == "localhost":
    return True
  if normalized.startswith("[") and normalized.endswith("]"):
    normalized = normalized[1:-1]
  try:
    return ipaddress.ip_address(normalized).is_loopback
  except ValueError:
    return False


def get_webrtcd_token_path() -> Path:
  override = os.environ.get(WEBRTCD_TOKEN_PATH_ENV)
  if override:
    return Path(override)
  prefix = os.environ.get("OPENPILOT_PREFIX", "")
  if os.path.isfile("/AGNOS"):
    base = Path("/tmp/.comma" + prefix)
  else:
    base = Path.home() / (".comma" + prefix)
  return base / "webrtcd_token"


def write_webrtcd_token(token: str, path: Path | None = None) -> Path:
  token_path = path if path is not None else get_webrtcd_token_path()
  token_path.parent.mkdir(parents=True, exist_ok=True)
  fd, tmp_name = tempfile.mkstemp(prefix=".webrtcd_token.", dir=token_path.parent)
  try:
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
      f.write(token)
    os.replace(tmp_name, token_path)
  except BaseException:
    with contextlib.suppress(OSError):
      os.unlink(tmp_name)
    raise
  return token_path


def get_webrtcd_token(path: Path | None = None) -> str | None:
  env_token = os.environ.get(WEBRTCD_TOKEN_ENV, "").strip()
  if env_token:
    return env_token
  token_path = path if path is not None else get_webrtcd_token_path()
  try:
    token = token_path.read_text(encoding="utf-8").strip()
    return token or None
  except OSError:
    return None


def get_webrtcd_auth_headers(token: str | None = None) -> dict[str, str]:
  resolved = token.strip() if token is not None else get_webrtcd_token()
  if not resolved:
    return {}
  return {"Authorization": f"Bearer {resolved}"}


@dataclass
class StreamRequestBody:
  sdp: str
  cameras: list[str]
  enabled: bool
  bridge_services_in: list[str] = field(default_factory=list)
  bridge_services_out: list[str] = field(default_factory=list)
  raw: bool = False  # bridge services as raw capnp bytes instead of JSON


def post_stream_request(body: StreamRequestBody) -> dict:
  t_start = time.monotonic()
  try:
    resp = requests.post(f"http://localhost:{WEBRTCD_PORT}/stream", json=asdict(body), headers=get_webrtcd_auth_headers(), timeout=10)
    t_end = time.monotonic()
    ret = resp.json()
    ret["time"] = (t_end - t_start) * 1000
    return ret
  except requests.ConnectTimeout as e:
    raise Exception("device took too long to respond.") from e
  except requests.ConnectionError as e:
    raise Exception("turn car ignition off to use livestreaming.") from e


def wait_for_webrtcd(max_retries: float = 10) -> None:
  attempts = 0
  while attempts < max_retries:
    try:
      if requests.get(f"http://localhost:{WEBRTCD_PORT}/schema", headers=get_webrtcd_auth_headers(), timeout=1).ok:
        return
    except requests.ConnectionError:
      pass
    attempts += 1
    time.sleep(0.5)
  raise TimeoutError("livestreaming service did not initialize in time.")
