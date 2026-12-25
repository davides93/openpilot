import ipaddress
import os
import socket
import unittest
from unittest import mock

import requests

from openpilot.common import signed_url


class TestSignedUrl(unittest.TestCase):
  def test_is_valid_signed_url_allows_trusted_hosts(self):
    for url in (
      "https://commadata2.blob.core.windows.net/commadata2/qlog.zst?sig=abc",
      "https://uploads.comma.ai/qlog.zst",
      "https://api.commadotai.com/v1/upload",
      "https://storage.googleapis.com/bucket/planet.pmtiles",
      "https://my-bucket.storage.googleapis.com/planet.pmtiles",
      "https://bucket.s3.amazonaws.com/qlog.zst",
    ):
      self.assertTrue(signed_url.is_valid_signed_url(url), f"expected allowed url: {url}")

  def test_is_valid_signed_url_rejects_unsafe_urls(self):
    disallowed = [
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
      "",
      None,
    ]
    for url in disallowed:
      self.assertFalse(signed_url.is_valid_signed_url(url), f"expected rejected url: {url!r}")

  def test_env_and_extra_url_overrides_enforce_guardrails(self):
    with mock.patch.dict(os.environ, {"SIGNED_URL_ALLOWED_HOSTS": "tiles.custom.example, .mybucket.example, 127.0.0.1, [::1], localhost, .localhost"}):
      self.assertTrue(signed_url.is_valid_signed_url("https://tiles.custom.example/planet.pmtiles"))
      self.assertTrue(signed_url.is_valid_signed_url("https://a.mybucket.example/qlog.zst"))
      self.assertFalse(signed_url.is_valid_signed_url("http://tiles.custom.example/planet.pmtiles"))
      self.assertFalse(signed_url.is_valid_signed_url("https://127.0.0.1/planet.pmtiles"))
      self.assertFalse(signed_url.is_valid_signed_url("https://[::1]/planet.pmtiles"))
      self.assertFalse(signed_url.is_valid_signed_url("https://localhost/planet.pmtiles"))
      self.assertFalse(signed_url.is_valid_signed_url("https://a.localhost/planet.pmtiles"))

    # Plaintext extra_urls must not add hosts to allowlist; https/wss non-IP hosts are allowed
    self.assertFalse(signed_url.is_valid_signed_url("https://selfhosted.example/a", extra_urls=("http://selfhosted.example",)))
    self.assertTrue(signed_url.is_valid_signed_url("https://selfhosted.example/a", extra_urls=("https://selfhosted.example",)))
    self.assertTrue(signed_url.is_valid_signed_url("https://selfhosted.example/a", extra_urls=("wss://selfhosted.example",)))
    self.assertFalse(signed_url.is_valid_signed_url("https://127.0.0.1/a", extra_urls=("https://127.0.0.1",)))

  def test_is_valid_headers(self):
    self.assertTrue(signed_url.is_valid_headers({"x-ms-blob-type": "BlockBlob", "Content-Type": "application/octet-stream"}))
    self.assertFalse(signed_url.is_valid_headers(None))
    self.assertFalse(signed_url.is_valid_headers(["Host"]))
    self.assertFalse(signed_url.is_valid_headers({"x-test": "bad\r\nvalue"}))
    for header in ("Host", "host", "Connection", "Keep-Alive", "Proxy-Authorization", "Proxy-Connection",
                   "TE", "Transfer-Encoding", "Upgrade", "Content-Length", "content-length"):
      self.assertFalse(signed_url.is_valid_headers({header: "injected"}), f"accepted disallowed header: {header}")

  def test_is_disallowed_ip_and_dns_pinning(self):
    for ip_str in ("127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254",
                   "0.0.0.0", "224.0.0.1", "::1", "fc00::1", "fe80::1", "::ffff:127.0.0.1", "::ffff:10.0.0.5"):
      self.assertTrue(signed_url.is_disallowed_ip(ipaddress.ip_address(ip_str)), f"expected disallowed ip: {ip_str}")
    self.assertFalse(signed_url.is_disallowed_ip(ipaddress.ip_address("20.150.26.4")))

    with mock.patch("openpilot.common.signed_url.socket.socket") as mock_socket:
      for addrs in (
        [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 443))],
        [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("::ffff:127.0.0.1", 443, 0, 0))],
        [
          (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("20.150.26.4", 443)),
          (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("192.168.1.10", 443)),
        ],
      ):
        with mock.patch("openpilot.common.signed_url.socket.getaddrinfo", return_value=addrs):
          conn = signed_url.PinnedHTTPSConnection("commadata2.blob.core.windows.net", port=443)
          with self.assertRaises(ValueError):
            conn._new_conn()
      mock_socket.assert_not_called()

  def test_nat64_address_is_judged_by_the_embedded_ipv4(self):
    # DNS64 networks answer with a synthetic 64:ff9b::/96 AAAA record next to the real IPv4 one
    self.assertFalse(signed_url.is_disallowed_ip(ipaddress.ip_address("64:ff9b::20.150.26.4")))
    for ip_str in ("64:ff9b::127.0.0.1", "64:ff9b::10.0.0.1", "64:ff9b::172.16.0.1", "64:ff9b::192.168.1.1",
                   "64:ff9b::169.254.169.254", "64:ff9b::100.64.0.1", "64:ff9b::224.0.0.1", "64:ff9b::0.0.0.0",
                   "64:ff9b::255.255.255.255",
                   # outside the well-known /96 nothing changes
                   "64:ff9b:1::20.150.26.4", "64:ff9b::1:1496:1a04", "::20.150.26.4"):
      self.assertTrue(signed_url.is_disallowed_ip(ipaddress.ip_address(ip_str)), f"expected disallowed ip: {ip_str}")

    addrs = [
      (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("64:ff9b::1496:1a04", 443, 0, 0)),
      (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("20.150.26.4", 443)),
    ]
    with mock.patch("openpilot.common.signed_url.socket.getaddrinfo", return_value=addrs):
      validated = signed_url.resolve_and_validate_addrs("commadata2.blob.core.windows.net", 443)
    self.assertEqual([a[3] for a in validated], [a[4] for a in addrs])

  def test_create_signed_url_session_removes_http_and_configures_socket_options(self):
    default_sess = signed_url.create_signed_url_session()
    with self.assertRaises(requests.exceptions.InvalidSchema):
      default_sess.get("http://127.0.0.1:8080/test", timeout=1)
    default_adapter = default_sess.get_adapter("https://commadata2.blob.core.windows.net")
    assert isinstance(default_adapter, signed_url.PinnedHTTPSAdapter)
    self.assertIsNone(default_adapter._socket_options)
    default_sess.close()

    tos_opts = [(socket.IPPROTO_IP, socket.IP_TOS, 0x20)]
    tos_sess = signed_url.create_signed_url_session(socket_options=tos_opts)
    tos_adapter = tos_sess.get_adapter("https://commadata2.blob.core.windows.net")
    assert isinstance(tos_adapter, signed_url.PinnedHTTPSAdapter)
    self.assertEqual(tos_adapter._socket_options, tos_opts)
    tos_sess.close()


if __name__ == "__main__":
  unittest.main()
