import errno
from email.message import Message
import http.client
import io
import os
import socket
import ssl
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import urllib.response
from unittest import mock

from openpilot.system.ui.lib.setup_updater import (
  InvalidURLError,
  NetworkConnectivityMonitor,
  NonELFPayloadError,
  classify_download_error,
  classify_updater_launch_error,
  download_installer,
  extract_updater_error,
  normalize_installer_url,
  parse_updater_progress,
  run_updater_process,
)


class _FakeHTTPResponse:
  def __init__(
    self,
    chunks: list[bytes],
    content_length: int | None = None,
    error_on_chunk: BaseException | None = None,
    final_url: str | None = None,
  ):
    self._chunks = list(chunks)
    self._error_on_chunk = error_on_chunk
    self._final_url = final_url
    self.headers = {}
    if content_length is not None:
      self.headers["content-length"] = str(content_length)

  def geturl(self) -> str:
    return self._final_url or ""

  def read(self, _size: int = -1) -> bytes:
    if self._chunks:
      return self._chunks.pop(0)
    if self._error_on_chunk is not None:
      err = self._error_on_chunk
      self._error_on_chunk = None
      raise err
    return b""

  def __enter__(self):
    return self

  def __exit__(self, exc_type, exc, tb):
    return False


class _FakeAddInfoURL(urllib.response.addinfourl):
  def __init__(self, body: bytes, headers: Message, url: str, code: int, msg: str):
    super().__init__(io.BytesIO(body), headers, url, code=code)
    self.msg = msg


class TestURLNormalization(unittest.TestCase):
  def test_shorthand_expands_to_comma_installer(self):
    self.assertEqual(normalize_installer_url("commaai/nightly"), "https://installer.comma.ai/commaai/nightly")
    self.assertEqual(normalize_installer_url("  user/branch  "), "https://installer.comma.ai/user/branch")

  def test_bare_domain_defaults_to_https(self):
    self.assertEqual(normalize_installer_url("example.com/installer"), "https://example.com/installer")
    self.assertEqual(normalize_installer_url("example.com:8080/installer"), "https://example.com:8080/installer")

  def test_full_urls_preserved(self):
    self.assertEqual(normalize_installer_url("https://openpilot.comma.ai"), "https://openpilot.comma.ai")
    with self.assertRaises(InvalidURLError):
      normalize_installer_url("http://192.168.1.10/installer")

  def test_invalid_urls_raise(self):
    for bad in (
      "",
      "   ",
      "https://example.com/has space",
      "http://example.com/installer",
      "HTTP://example.com/installer",
      "http:example.com/installer",
      "ftp://example.com/file",
      "javascript:alert(1)",
      "https://example.com:notaport/a",
    ):
      with self.subTest(url=bad):
        with self.assertRaises(InvalidURLError):
          normalize_installer_url(bad)


class TestDownloadErrorClassification(unittest.TestCase):
  def test_http_errors(self):
    err_409_body = urllib.error.HTTPError("https://openpilot.comma.ai", 409, "Conflict", Message(), io.BytesIO(b"AGNOS update required"))
    self.assertEqual(classify_download_error(err_409_body), "AGNOS update required")

    err_409_empty = urllib.error.HTTPError("https://openpilot.comma.ai", 409, "Conflict", Message(), io.BytesIO(b""))
    self.assertEqual(classify_download_error(err_409_empty), "Incompatible openpilot version.")

    err_404 = urllib.error.HTTPError("https://example.com", 404, "Not Found", Message(), io.BytesIO(b""))
    assert "404" in classify_download_error(err_404)

    err_503 = urllib.error.HTTPError("https://example.com", 503, "Unavailable", Message(), io.BytesIO(b""))
    assert "503" in classify_download_error(err_503)

  def test_network_timeout_dns_ssl_distinct_from_invalid_url(self):
    timeout_msg = classify_download_error(TimeoutError("timed out"))
    dns_msg = classify_download_error(urllib.error.URLError(socket.gaierror(-3, "Temporary failure in name resolution")))
    ssl_msg = classify_download_error(urllib.error.URLError(ssl.SSLCertVerificationError("certificate verify failed")))
    conn_msg = classify_download_error(http.client.IncompleteRead(b"partial", expected=100))
    os_timeout_msg = classify_download_error(urllib.error.URLError(OSError(errno.ETIMEDOUT, "Connection timed out")))
    invalid_url_msg = classify_download_error(InvalidURLError("bad url"))
    non_elf_msg = classify_download_error(NonELFPayloadError("not elf"))

    assert "timed out" in timeout_msg.lower()
    assert "timed out" in os_timeout_msg.lower()
    assert "dns" in dns_msg.lower()
    assert "ssl" in ssl_msg.lower()
    assert "connection" in conn_msg.lower()
    assert "invalid url" in invalid_url_msg.lower()
    assert "valid installer" in non_elf_msg.lower()

    for msg in (timeout_msg, dns_msg, ssl_msg, conn_msg, non_elf_msg):
      assert "invalid url" not in msg.lower()


class TestDownloadInstaller(unittest.TestCase):
  def test_successful_elf_download_closes_fd_before_rename(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      dest_path = os.path.join(tmpdir, "installer")
      url_path = os.path.join(tmpdir, "installer_url")
      payload_chunks = [b"\x7fELF" + b"\x00" * 100, b"\x01" * 100]
      total_len = sum(len(c) for c in payload_chunks)
      progress_values: list[int] = []

      events: list[str] = []
      real_close = os.close
      real_rename = os.rename

      def tracked_close(fd: int):
        events.append("close")
        return real_close(fd)

      def tracked_rename(src: str, dst: str):
        events.append("rename")
        return real_rename(src, dst)

      def fake_urlopen(_req, timeout=30.0):
        return _FakeHTTPResponse(payload_chunks, content_length=total_len)

      with mock.patch("os.close", side_effect=tracked_close), mock.patch("os.rename", side_effect=tracked_rename):
        result = download_installer(
          "commaai/nightly",
          progress_callback=progress_values.append,
          destination_path=dest_path,
          url_path=url_path,
          headers={"User-Agent": "test"},
          urlopen=fake_urlopen,
        )

      self.assertTrue(result.success)
      self.assertEqual(result.url, "https://installer.comma.ai/commaai/nightly")
      self.assertIsNone(result.error)
      self.assertEqual(progress_values, [50, 100])
      self.assertEqual(events, ["close", "rename"])
      with open(dest_path, "rb") as f:
        self.assertTrue(f.read().startswith(b"\x7fELF"))
      with open(url_path) as f:
        self.assertEqual(f.read(), "https://installer.comma.ai/commaai/nightly")

  def test_non_elf_payload_fails_and_cleans_up(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      dest_path = os.path.join(tmpdir, "installer")
      url_path = os.path.join(tmpdir, "installer_url")

      def fake_urlopen(_req, timeout=30.0):
        return _FakeHTTPResponse([b"<html>Not an installer</html>"], content_length=29)

      result = download_installer(
        "https://example.com/not-elf",
        destination_path=dest_path,
        url_path=url_path,
        headers={"User-Agent": "test"},
        urlopen=fake_urlopen,
      )

      self.assertFalse(result.success)
      assert "valid installer" in (result.error or "").lower()
      self.assertFalse(os.path.exists(dest_path))
      self.assertEqual(os.listdir(tmpdir), [])

  def test_network_drop_mid_download_fails_and_cleans_up(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      dest_path = os.path.join(tmpdir, "installer")

      def fake_urlopen(_req, timeout=30.0):
        return _FakeHTTPResponse([b"\x7fELF"], content_length=100, error_on_chunk=ConnectionResetError("reset by peer"))

      result = download_installer(
        "https://openpilot.comma.ai",
        destination_path=dest_path,
        url_path="",
        headers={"User-Agent": "test"},
        urlopen=fake_urlopen,
      )

      self.assertFalse(result.success)
      assert "connection" in (result.error or "").lower()
      self.assertFalse(os.path.exists(dest_path))
      self.assertEqual(os.listdir(tmpdir), [])

  def test_invalid_url_returns_failure_without_network(self):
    called = False

    def fake_urlopen(_req, timeout=30.0):
      nonlocal called
      called = True
      return _FakeHTTPResponse([])

    result = download_installer("not a valid url", headers={}, urlopen=fake_urlopen)
    self.assertFalse(result.success)
    self.assertFalse(called)
    assert "invalid url" in (result.error or "").lower()

  def test_http_url_rejected_without_network(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      dest_path = os.path.join(tmpdir, "installer")
      url_path = os.path.join(tmpdir, "installer_url")
      called = False

      def fake_urlopen(_req, timeout=30.0):
        nonlocal called
        called = True
        return _FakeHTTPResponse([b"\x7fELF"])

      result = download_installer(
        "http://192.168.1.10/installer",
        destination_path=dest_path,
        url_path=url_path,
        headers={"User-Agent": "test"},
        urlopen=fake_urlopen,
      )
      self.assertFalse(result.success)
      self.assertFalse(called)
      assert "invalid url" in (result.error or "").lower()
      self.assertFalse(os.path.exists(dest_path))
      self.assertFalse(os.path.exists(url_path))

  def test_https_to_http_redirect_rejected_without_writing_destination(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      dest_path = os.path.join(tmpdir, "installer")
      url_path = os.path.join(tmpdir, "installer_url")
      http_called = False

      def fake_https_open(_self, req):
        headers = Message()
        headers["Location"] = "http://127.0.0.1:8080/downgraded-installer"
        return _FakeAddInfoURL(b"", headers, req.full_url, code=302, msg="Found")

      def fake_http_open(_self, _req):
        nonlocal http_called
        http_called = True
        raise AssertionError("Plaintext HTTP request should never be issued on redirect")

      with (
        mock.patch.object(urllib.request.HTTPSHandler, "https_open", fake_https_open),
        mock.patch.object(urllib.request.HTTPHandler, "http_open", fake_http_open),
      ):
        result = download_installer(
          "https://example.com/installer",
          destination_path=dest_path,
          url_path=url_path,
          headers={"User-Agent": "test"},
        )

      self.assertFalse(result.success)
      self.assertFalse(http_called)
      assert "invalid url" in (result.error or "").lower()
      self.assertFalse(os.path.exists(dest_path))
      self.assertFalse(os.path.exists(url_path))
      self.assertEqual(os.listdir(tmpdir), [])

  def test_https_relative_redirect_succeeds(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      dest_path = os.path.join(tmpdir, "installer")
      url_path = os.path.join(tmpdir, "installer_url")
      requested_urls: list[str] = []

      def fake_https_open(_self, req):
        requested_urls.append(req.full_url)
        headers = Message()
        if req.full_url.endswith("/installer"):
          headers["Location"] = "/releases/final-installer"
          return _FakeAddInfoURL(b"", headers, req.full_url, code=302, msg="Found")
        payload = b"\x7fELF-VALID-INSTALLER"
        headers["Content-Length"] = str(len(payload))
        return _FakeAddInfoURL(payload, headers, req.full_url, code=200, msg="OK")

      with mock.patch.object(urllib.request.HTTPSHandler, "https_open", fake_https_open):
        result = download_installer(
          "https://example.com/installer",
          destination_path=dest_path,
          url_path=url_path,
          headers={"User-Agent": "test"},
        )

      self.assertTrue(result.success)
      self.assertEqual(requested_urls, ["https://example.com/installer", "https://example.com/releases/final-installer"])
      self.assertTrue(os.path.exists(dest_path))
      self.assertTrue(os.path.exists(url_path))

  def test_non_https_final_response_url_rejected(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      dest_path = os.path.join(tmpdir, "installer")
      url_path = os.path.join(tmpdir, "installer_url")

      def fake_urlopen(_req, timeout=30.0):
        return _FakeHTTPResponse([b"\x7fELF" + b"\x00" * 16], content_length=20, final_url="http://example.com/downgraded")

      result = download_installer(
        "https://example.com/installer",
        destination_path=dest_path,
        url_path=url_path,
        headers={"User-Agent": "test"},
        urlopen=fake_urlopen,
      )

      self.assertFalse(result.success)
      assert "invalid url" in (result.error or "").lower()
      self.assertFalse(os.path.exists(dest_path))
      self.assertFalse(os.path.exists(url_path))
      self.assertEqual(os.listdir(tmpdir), [])


class TestUpdaterProcessAndParsing(unittest.TestCase):
  def test_parse_updater_progress(self):
    self.assertEqual(parse_updater_progress("Installing system: 42\n"), ("Installing system", 42))
    self.assertEqual(parse_updater_progress("Downloading: 99.8"), ("Downloading", 99))
    self.assertEqual(parse_updater_progress("Flashing: 150"), ("Flashing", 100))
    self.assertEqual(parse_updater_progress("Flashing: -5"), ("Flashing", 0))
    self.assertIsNone(parse_updater_progress("plain log line"))
    self.assertIsNone(parse_updater_progress("Installing: notanumber"))
    self.assertIsNone(parse_updater_progress(": 50"))
    self.assertIsNone(parse_updater_progress("   "))

  def test_extract_updater_error_patterns(self):
    tb_retries = "Traceback (most recent call last):\n  File 'agnos.py', line 250\nException: Maximum retries exceeded\n"
    assert "retries" in extract_updater_error(tb_retries, exit_code=1).lower()

    tb_hash = "Traceback (most recent call last):\nException: Raw hash mismatch 'abc123'\n"
    assert "verification" in extract_updater_error(tb_hash, exit_code=1).lower()

    tb_space = "OSError: [Errno 28] No space left on device\n"
    assert "storage space" in extract_updater_error(tb_space, exit_code=1).lower()

    tb_custom = "Traceback (most recent call last):\nRuntimeError: Slot swap failed on partition A\n"
    self.assertEqual(extract_updater_error(tb_custom, exit_code=1), "Slot swap failed on partition A")

    self.assertEqual(extract_updater_error("", exit_code=2), "Update failed (exit code 2).")

  def test_run_updater_process_success(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      script = os.path.join(tmpdir, "fake_updater.py")
      with open(script, "w") as f:
        f.write("\n".join([
          f"#!{sys.executable}",
          "import sys",
          "assert sys.argv[1] == '--swap'",
          "print('Installing boot: 25', flush=True)",
          "print('Installing system: 100', flush=True)",
        ]) + "\n")
      os.chmod(script, 0o755)

      progress: list[tuple[str, int]] = []
      result = run_updater_process(script, "manifest.json", progress_callback=lambda t, v: progress.append((t, v)))

      self.assertTrue(result.success)
      self.assertEqual(result.exit_code, 0)
      self.assertEqual(progress, [("Installing boot", 25), ("Installing system", 100)])

  def test_run_updater_process_captures_stderr_on_failure(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      script = os.path.join(tmpdir, "failing_updater.py")
      with open(script, "w") as f:
        f.write("\n".join([
          f"#!{sys.executable}",
          "import sys",
          "print('Installing system: 12', flush=True)",
          "print('Traceback (most recent call last):', file=sys.stderr)",
          "print('Exception: Maximum retries exceeded', file=sys.stderr)",
          "sys.exit(1)",
        ]) + "\n")
      os.chmod(script, 0o755)

      progress: list[tuple[str, int]] = []
      result = run_updater_process(script, "manifest.json", progress_callback=lambda t, v: progress.append((t, v)))

      self.assertFalse(result.success)
      self.assertEqual(result.exit_code, 1)
      self.assertEqual(progress, [("Installing system", 12)])
      assert "Maximum retries exceeded" in result.stderr
      assert "retries" in (result.error or "").lower()

  def test_run_updater_process_concurrent_large_stdout_and_stderr_no_deadlock(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      script = os.path.join(tmpdir, "noisy_updater.py")
      with open(script, "w") as f:
        f.write("\n".join([
          f"#!{sys.executable}",
          "import sys",
          "# Emit >256KB to both stderr and stdout to exceed OS pipe buffers",
          "for i in range(4000):",
          "  sys.stderr.write('E' * 80 + '\\n')",
          "sys.stderr.write('RuntimeError: Disk verification failed\\n')",
          "sys.stderr.flush()",
          "for i in range(4000):",
          "  sys.stdout.write(f'Installing system: {i % 101}\\n')",
          "sys.stdout.flush()",
          "sys.exit(1)",
        ]) + "\n")
      os.chmod(script, 0o755)

      result = run_updater_process(script, "manifest.json")
      self.assertFalse(result.success)
      self.assertEqual(result.exit_code, 1)
      self.assertEqual(result.error, "Disk verification failed")

  def test_run_updater_process_missing_executable(self):
    result = run_updater_process("/nonexistent/path/to/agnos_updater", "manifest.json")
    self.assertFalse(result.success)
    self.assertIsNone(result.exit_code)
    assert "not found" in (result.error or "").lower()
    assert "permission" in classify_updater_launch_error(PermissionError("denied")).lower()


class TestNetworkConnectivityMonitor(unittest.TestCase):
  def test_sets_connected_and_wifi_flags(self):
    wifi_state = {"is_wifi": True}
    checked = threading.Event()

    def fake_urlopen(_req, timeout=2.0):
      checked.set()
      return _FakeHTTPResponse([])

    monitor = NetworkConnectivityMonitor(
      should_check=lambda: True,
      is_wifi_connected=lambda: wifi_state["is_wifi"],
      urlopen=fake_urlopen,
      poll_interval=0.02,
    )
    monitor.start()
    try:
      self.assertTrue(checked.wait(timeout=2.0))
      # Wait briefly for flag update
      self.assertTrue(monitor.network_connected.wait(timeout=2.0))
      self.assertTrue(monitor.wifi_connected.is_set())

      wifi_state["is_wifi"] = False
      checked.clear()
      self.assertTrue(checked.wait(timeout=2.0))
      # Wait for next cycle to clear wifi_connected while staying network_connected
      deadline = 50
      while monitor.wifi_connected.is_set() and deadline > 0:
        threading.Event().wait(0.02)
        deadline -= 1
      self.assertTrue(monitor.network_connected.is_set())
      self.assertFalse(monitor.wifi_connected.is_set())
    finally:
      monitor.stop()

  def test_ssl_error_clears_flags_and_keeps_polling(self):
    failed = threading.Event()
    recovered = threading.Event()
    release = threading.Event()
    calls = 0

    def fake_urlopen(_req, timeout=2.0):
      nonlocal calls
      calls += 1
      if calls == 1:
        return _FakeHTTPResponse([])
      if calls == 2:
        raise urllib.error.URLError(ssl.SSLCertVerificationError("cert not yet valid"))
      failed.set()
      release.wait(timeout=2.0)
      recovered.set()
      return _FakeHTTPResponse([])

    monitor = NetworkConnectivityMonitor(
      should_check=lambda: True,
      is_wifi_connected=lambda: True,
      urlopen=fake_urlopen,
      poll_interval=0.02,
    )
    monitor.start()
    try:
      self.assertTrue(failed.wait(timeout=2.0))
      self.assertFalse(monitor.network_connected.is_set())
      self.assertFalse(monitor.wifi_connected.is_set())
      # the clock is set on its own, the next check goes through
      release.set()
      self.assertTrue(recovered.wait(timeout=2.0))
      self.assertTrue(monitor.network_connected.wait(timeout=2.0))
    finally:
      release.set()
      monitor.stop()

  def test_invalidate_discards_in_flight_result(self):
    in_flight = threading.Event()
    release = threading.Event()
    calls = 0

    def fake_urlopen(_req, timeout=2.0):
      nonlocal calls
      calls += 1
      if calls == 1:
        in_flight.set()
        release.wait(timeout=2.0)
      return _FakeHTTPResponse([])

    monitor = NetworkConnectivityMonitor(
      should_check=lambda: True,
      is_wifi_connected=lambda: True,
      urlopen=fake_urlopen,
      poll_interval=0.05,
    )
    monitor.start()
    try:
      self.assertTrue(in_flight.wait(timeout=2.0))
      monitor.invalidate()
      release.set()
      # First result must be discarded; subsequent check will eventually set it
      self.assertTrue(monitor.network_connected.wait(timeout=2.0))
      self.assertGreaterEqual(calls, 2)
    finally:
      release.set()
      monitor.stop()


if __name__ == "__main__":
  unittest.main()
