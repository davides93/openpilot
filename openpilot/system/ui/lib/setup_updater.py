from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
import errno
import http.client
import os
import re
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

OPENPILOT_URL = "https://openpilot.comma.ai"
INSTALLER_DESTINATION_PATH = "/tmp/installer"
INSTALLER_URL_PATH = "/tmp/installer_url"

_MAX_ERROR_LENGTH = 120
_MAX_STDERR_LINES = 200
_DOWNLOAD_BLOCK_SIZE = 8192
_SHORTHAND_URL_RE = re.compile(r"^([^/.]+)/([^/]+)$")
_EXC_PREFIX_RE = re.compile(r"^(?:[A-Za-z_][\w.]*(?:Error|Exception)):\s*")


class InvalidURLError(ValueError):
  """Raised when an installer URL is syntactically invalid or uses an unsupported scheme."""


class NonELFPayloadError(Exception):
  """Raised when a downloaded installer payload is not a valid ELF executable."""


class _HTTPSOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
  def redirect_request(self, req, fp, code, msg, headers, newurl):
    parsed = urlparse(newurl)
    if parsed.scheme.lower() != "https":
      raise InvalidURLError(f"Unsupported redirect URL scheme: {parsed.scheme}")
    return super().redirect_request(req, fp, code, msg, headers, newurl)


@dataclass(frozen=True)
class DownloadResult:
  success: bool
  url: str
  error: str | None = None


@dataclass(frozen=True)
class UpdaterResult:
  success: bool
  exit_code: int | None = None
  error: str | None = None
  stderr: str = ""


def _default_is_wifi_connected() -> bool:
  from openpilot.cereal import log
  from openpilot.common.hardware import HARDWARE
  return HARDWARE.get_network_type() == log.DeviceState.NetworkType.wifi


def _default_is_system_time_valid() -> bool:
  from openpilot.common.time_helpers import system_time_valid
  return system_time_valid()


def _default_restart_timesyncd() -> None:
  from openpilot.common.utils import run_cmd
  run_cmd(["sudo", "systemctl", "restart", "systemd-timesyncd"])


def get_installer_headers() -> dict[str, str]:
  from openpilot.common.hardware import HARDWARE
  return {
    "User-Agent": f"AGNOSSetup-{HARDWARE.get_os_version()}",
    "X-openpilot-serial": HARDWARE.get_serial(),
    "X-openpilot-device-type": HARDWARE.get_device_type(),
  }


class NetworkConnectivityMonitor:
  def __init__(
    self,
    should_check: Callable[[], bool] | None = None,
    *,
    check_url: str = OPENPILOT_URL,
    is_wifi_connected: Callable[[], bool] | None = None,
    is_system_time_valid: Callable[[], bool] | None = None,
    restart_timesyncd: Callable[[], None] | None = None,
    urlopen: Callable[..., Any] | None = None,
    timeout: float = 2.0,
    poll_interval: float = 1.0,
  ):
    self.network_connected = threading.Event()
    self.wifi_connected = threading.Event()
    self.recheck_event = threading.Event()
    self._should_check = should_check or (lambda: True)
    self._check_url = check_url
    self._is_wifi_connected = is_wifi_connected or _default_is_wifi_connected
    self._is_system_time_valid = is_system_time_valid or _default_is_system_time_valid
    self._restart_timesyncd = restart_timesyncd or _default_restart_timesyncd
    self._urlopen = urlopen or urllib.request.urlopen
    self._timeout = timeout
    self._poll_interval = poll_interval
    self._stop_event = threading.Event()
    self._last_timesyncd_restart = 0.0
    self._thread: threading.Thread | None = None

  def start(self) -> None:
    self._stop_event.clear()
    if self._thread is None or not self._thread.is_alive():
      self._thread = threading.Thread(target=self._run, daemon=True)
      self._thread.start()

  def stop(self) -> None:
    if self._thread is not None:
      self._stop_event.set()
      self._thread.join()
      self._thread = None

  def reset(self) -> None:
    self.network_connected.clear()
    self.wifi_connected.clear()

  def invalidate(self) -> None:
    self.recheck_event.set()
    self.reset()

  def _run(self) -> None:
    while not self._stop_event.is_set():
      if self._should_check():
        try:
          request = urllib.request.Request(self._check_url, method="HEAD")
          self._urlopen(request, timeout=self._timeout)

          # Discard stale result if invalidated during request
          if self.recheck_event.is_set():
            self.recheck_event.clear()
            continue

          self.network_connected.set()
          if self._is_wifi_connected():
            self.wifi_connected.set()
          else:
            self.wifi_connected.clear()
        except urllib.error.URLError as e:
          if (isinstance(e.reason, ssl.SSLCertVerificationError) and
              not self._is_system_time_valid() and
              time.monotonic() - self._last_timesyncd_restart > 5):
            self._last_timesyncd_restart = time.monotonic()
            self._restart_timesyncd()
          self.reset()
        except Exception:
          self.reset()
      else:
        self.reset()

      if self._stop_event.wait(timeout=self._poll_interval):
        break


def _truncate(text: str, max_length: int = _MAX_ERROR_LENGTH) -> str:
  cleaned = " ".join(text.split())
  if len(cleaned) <= max_length:
    return cleaned
  return cleaned[:max_length - 3].rstrip() + "..."


def normalize_installer_url(url: str) -> str:
  raw = url.strip()
  if not raw:
    raise InvalidURLError("URL is empty.")
  if any(ch.isspace() for ch in raw):
    raise InvalidURLError("URL contains whitespace.")

  if _SHORTHAND_URL_RE.match(raw):
    raw = f"https://installer.comma.ai/{raw}"

  parsed = urlparse(raw, scheme="https")
  if not parsed.netloc:
    # If the user entered an explicit unsupported scheme like "ftp:foo" or "javascript:alert(1)"
    if "://" in raw or (":" in raw and parsed.scheme not in ("", "https") and not raw.split(":", 1)[1].startswith("/")):
      # Allow host:port like "example.com:8080/installer"
      if not re.match(r"^[A-Za-z0-9.-]+:\d+(/.*)?$", raw):
        raise InvalidURLError(f"Unsupported URL scheme: {parsed.scheme}")
    parsed = urlparse(f"https://{raw}")

  if parsed.scheme != "https":
    raise InvalidURLError(f"Unsupported URL scheme: {parsed.scheme}")

  try:
    hostname = parsed.hostname
    _ = parsed.port
  except ValueError as e:
    raise InvalidURLError("Invalid port in URL.") from e

  if not hostname or any(ch.isspace() for ch in hostname):
    raise InvalidURLError("Missing or invalid hostname.")

  return parsed.geturl()


def classify_download_error(exc: BaseException, url: str = "") -> str:
  if isinstance(exc, NonELFPayloadError):
    return "No valid installer found at this URL."

  if isinstance(exc, InvalidURLError):
    return "Invalid URL. Check the address and try again."

  if isinstance(exc, urllib.error.HTTPError):
    if exc.code == 409:
      body = ""
      try:
        raw_body = exc.read()
        if isinstance(raw_body, bytes):
          body = raw_body.decode("utf-8", errors="replace").strip()
        elif isinstance(raw_body, str):
          body = raw_body.strip()
      except Exception:
        body = ""
      return _truncate(body) if body else "Incompatible openpilot version."
    if exc.code == 404:
      return "Installer not found (HTTP 404)."
    return f"Server error (HTTP {exc.code})."

  if isinstance(exc, ssl.SSLError):
    return "Secure connection (SSL) failed. Check device time and network."

  if isinstance(exc, TimeoutError):
    return "Download timed out. Check your internet connection."

  if isinstance(exc, urllib.error.URLError):
    reason = exc.reason
    if isinstance(reason, ssl.SSLError):
      return "Secure connection (SSL) failed. Check device time and network."
    if isinstance(reason, TimeoutError):
      return "Download timed out. Check your internet connection."
    if isinstance(reason, socket.gaierror):
      return "DNS lookup failed. Check your internet connection."
    if isinstance(reason, OSError):
      if reason.errno == errno.ETIMEDOUT:
        return "Download timed out. Check your internet connection."
      return "Connection failed. Check your internet connection."
    reason_str = str(reason).lower()
    if "timed out" in reason_str or "timeout" in reason_str:
      return "Download timed out. Check your internet connection."
    if "ssl" in reason_str or "certificate" in reason_str:
      return "Secure connection (SSL) failed. Check device time and network."
    if "name or service not known" in reason_str or "nodename" in reason_str or "name resolution" in reason_str:
      return "DNS lookup failed. Check your internet connection."
    return "Network error. Check your internet connection."

  if isinstance(exc, (http.client.HTTPException, ConnectionError)):
    return "Connection dropped during download. Check your internet connection."

  if isinstance(exc, ValueError):
    return "Invalid URL. Check the address and try again."

  return "Download failed. Check your internet connection and URL."


def download_installer(
  url: str,
  *,
  progress_callback: Callable[[int], None] | None = None,
  destination_path: str = INSTALLER_DESTINATION_PATH,
  url_path: str = INSTALLER_URL_PATH,
  headers: dict[str, str] | None = None,
  timeout: float = 30.0,
  urlopen: Callable[..., Any] | None = None,
) -> DownloadResult:
  try:
    normalized_url = normalize_installer_url(url)
  except InvalidURLError as e:
    return DownloadResult(success=False, url=url.strip(), error=classify_download_error(e, url))

  dest_dir = os.path.dirname(os.path.abspath(destination_path)) or None
  fd: int | None = None
  tmpfile: str | None = None
  fd_closed = False
  tmpfile_renamed = False

  try:
    fd, tmpfile = tempfile.mkstemp(prefix="installer_", dir=dest_dir)

    req_headers = headers if headers is not None else get_installer_headers()
    req = urllib.request.Request(normalized_url, headers=req_headers)
    opener = urlopen or urllib.request.build_opener(_HTTPSOnlyRedirectHandler).open

    with open(tmpfile, "wb") as f, opener(req, timeout=timeout) as response:
      if hasattr(response, "geturl"):
        final_url = response.geturl()
        if isinstance(final_url, str) and final_url:
          final_scheme = urlparse(final_url).scheme.lower()
          if final_scheme != "https":
            raise InvalidURLError(f"Unsupported redirect URL scheme: {final_scheme}")
      total_size = int(response.headers.get("content-length", 0) or 0)
      downloaded = 0

      while True:
        chunk = response.read(_DOWNLOAD_BLOCK_SIZE)
        if not chunk:
          break

        downloaded += len(chunk)
        f.write(chunk)

        if total_size > 0 and progress_callback is not None:
          progress = min(100, max(0, int(downloaded * 100 / total_size)))
          progress_callback(progress)

    with open(tmpfile, "rb") as f:
      header = f.read(4)
      if header != b"\x7fELF":
        raise NonELFPayloadError("Downloaded file is not an ELF binary.")

    if url_path:
      with open(url_path, "w") as f:
        f.write(normalized_url)

    # AGNOS might try to execute the installer before this process exits.
    # Therefore, important to close the fd before renaming the installer.
    os.close(fd)
    fd_closed = True
    os.rename(tmpfile, destination_path)
    tmpfile_renamed = True

    return DownloadResult(success=True, url=normalized_url)
  except Exception as e:
    return DownloadResult(success=False, url=normalized_url, error=classify_download_error(e, normalized_url))
  finally:
    if fd is not None and not fd_closed:
      try:
        os.close(fd)
      except OSError:
        pass
    if tmpfile is not None and not tmpfile_renamed:
      try:
        os.unlink(tmpfile)
      except OSError:
        pass


def parse_updater_progress(line: str) -> tuple[str, int] | None:
  stripped = line.strip()
  if not stripped:
    return None
  parts = stripped.split(":")
  if len(parts) != 2:
    return None
  label = parts[0].strip()
  if not label:
    return None
  try:
    value = int(float(parts[1].strip()))
  except ValueError:
    return None
  return label, min(100, max(0, value))


def extract_updater_error(stderr_text: str, exit_code: int | None = None, stdout_tail: str = "") -> str:
  combined_lower = stderr_text.lower()
  if "maximum retries exceeded" in combined_lower:
    return "Download failed after multiple retries. Check your internet connection."
  if "raw hash mismatch" in combined_lower or "uncompressed hash mismatch" in combined_lower or "uncompressed size mismatch" in combined_lower:
    return "Update verification failed. Please try again."
  if "no space left on device" in combined_lower:
    return "Not enough storage space for update."
  if "sslerror" in combined_lower or "certificate_verify_failed" in combined_lower:
    return "Secure connection (SSL) failed. Check device time and network."
  if "readtimeout" in combined_lower or "connecttimeout" in combined_lower or "timed out" in combined_lower:
    return "Update download timed out. Check your internet connection."
  if ("connectionerror" in combined_lower or "nameresolutionerror" in combined_lower or
      "temporary failure in name resolution" in combined_lower or "failed to resolve" in combined_lower):
    return "Network connection failed. Check your internet connection."

  for source in (stderr_text, stdout_tail):
    lines = [line.strip() for line in source.splitlines() if line.strip()]
    if lines:
      last_line = _EXC_PREFIX_RE.sub("", lines[-1]).strip() or lines[-1]
      return _truncate(last_line)

  if exit_code is not None:
    return f"Update failed (exit code {exit_code})."
  return "Update failed."


def classify_updater_launch_error(exc: BaseException) -> str:
  if isinstance(exc, FileNotFoundError):
    return "Updater executable not found."
  if isinstance(exc, PermissionError):
    return "Updater cannot be executed (permission denied)."
  detail = str(exc).strip()
  if detail:
    return _truncate(f"Failed to start updater: {detail}")
  return "Failed to start updater."


def run_updater_process(
  updater_path: str,
  manifest_path: str,
  *,
  progress_callback: Callable[[str, int], None] | None = None,
  popen: Callable[..., subprocess.Popen] = subprocess.Popen,
) -> UpdaterResult:
  cmd = [updater_path, "--swap", manifest_path]
  try:
    process = popen(
      cmd,
      stdout=subprocess.PIPE,
      stderr=subprocess.PIPE,
      text=True,
      bufsize=1,
    )
  except Exception as e:
    return UpdaterResult(success=False, exit_code=None, error=classify_updater_launch_error(e))

  stderr_lines: deque[str] = deque(maxlen=_MAX_STDERR_LINES)
  stdout_tail: deque[str] = deque(maxlen=50)

  def _drain_stderr() -> None:
    if process.stderr is None:
      return
    try:
      for line in process.stderr:
        stderr_lines.append(line)
    finally:
      process.stderr.close()

  stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
  stderr_thread.start()

  if process.stdout is not None:
    try:
      for line in process.stdout:
        parsed = parse_updater_progress(line)
        if parsed is not None:
          if progress_callback is not None:
            progress_callback(parsed[0], parsed[1])
        elif line.strip():
          stdout_tail.append(line)
    finally:
      process.stdout.close()

  stderr_thread.join()
  exit_code = process.wait()
  stderr_text = "".join(stderr_lines)

  if exit_code == 0:
    return UpdaterResult(success=True, exit_code=0, stderr=stderr_text)

  error = extract_updater_error(stderr_text, exit_code=exit_code, stdout_tail="".join(stdout_tail))
  return UpdaterResult(success=False, exit_code=exit_code, error=error, stderr=stderr_text)
