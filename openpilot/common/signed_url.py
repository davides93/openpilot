from __future__ import annotations

import ipaddress
import os
import re
import socket
import sys
from collections.abc import Iterable
from typing import Any, cast
from urllib.parse import urlparse

import requests
from requests.adapters import DEFAULT_POOLBLOCK, HTTPAdapter
from urllib3.connection import HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NameResolutionError, NewConnectionError
from urllib3.util.connection import allowed_gai_family
from urllib3.util.timeout import _DEFAULT_TIMEOUT

DEFAULT_ALLOWED_HOSTS = (
  ".comma.ai",
  ".commadotai.com",
  ".blob.core.windows.net",
  ".storage.googleapis.com",
  "storage.googleapis.com",
  ".amazonaws.com",
)
DISALLOWED_HEADERS = frozenset({
  "host",
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "proxy-connection",
  "te",
  "trailer",
  "trailers",
  "transfer-encoding",
  "upgrade",
  "content-length",
})
# RFC 6052 well-known prefix: DNS64/NAT64 networks embed the real IPv4 address in the last 32 bits
NAT64_PREFIX = ipaddress.IPv6Network("64:ff9b::/96")
_URL_ASCII_RE = re.compile(r'[\x21-\x7e]+', re.ASCII)
_HEADER_NAME_RE = re.compile(r'[\w\-]+', re.ASCII)
_HEADER_VALUE_RE = re.compile(r'[\x20-\x7e]*', re.ASCII)


def is_disallowed_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
  if isinstance(ip, ipaddress.IPv6Address):
    if ip.ipv4_mapped is not None:
      ip = ip.ipv4_mapped
    elif ip in NAT64_PREFIX:
      ip = ipaddress.IPv4Address(ip.packed[-4:])
  return (
    ip.is_private
    or ip.is_loopback
    or ip.is_link_local
    or ip.is_multicast
    or ip.is_reserved
    or ip.is_unspecified
    or not ip.is_global
  )


def is_ip_literal(hostname: str) -> bool:
  host = hostname.strip()
  if host.startswith("[") and host.endswith("]"):
    host = host[1:-1]
  try:
    ipaddress.ip_address(host.split("%", 1)[0])
    return True
  except ValueError:
    return False


def _is_disallowed_host_pattern(pattern: str) -> bool:
  stripped = pattern.lstrip(".")
  return (
    not stripped
    or stripped == "localhost"
    or stripped.endswith(".localhost")
    or is_ip_literal(stripped)
  )


def get_allowed_hosts(
  *,
  extra_urls: Iterable[str] = (),
  env_vars: Iterable[str] = ("SIGNED_URL_ALLOWED_HOSTS",),
) -> tuple[str, ...]:
  allowed = list(DEFAULT_ALLOWED_HOSTS)
  for extra_url in extra_urls:
    try:
      parsed = urlparse(extra_url)
    except ValueError:
      continue
    if parsed.scheme not in ("https", "wss") or not parsed.hostname:
      continue
    hostname = parsed.hostname.rstrip(".").lower()
    if not _is_disallowed_host_pattern(hostname):
      allowed.append(hostname)
  for env_var in env_vars:
    extra_hosts = os.getenv(env_var, "")
    for entry in extra_hosts.split(","):
      entry = entry.strip().rstrip(".").lower()
      if entry and not _is_disallowed_host_pattern(entry):
        allowed.append(entry)
  return tuple(allowed)


def is_allowed_host(
  hostname: str,
  *,
  extra_urls: Iterable[str] = (),
  env_vars: Iterable[str] = ("SIGNED_URL_ALLOWED_HOSTS",),
) -> bool:
  for pattern in get_allowed_hosts(extra_urls=extra_urls, env_vars=env_vars):
    if pattern.startswith("."):
      if hostname.endswith(pattern):
        return True
    elif hostname == pattern:
      return True
  return False


def is_valid_signed_url(
  url: Any,
  *,
  extra_urls: Iterable[str] = (),
  env_vars: Iterable[str] = ("SIGNED_URL_ALLOWED_HOSTS",),
) -> bool:
  if not isinstance(url, str) or _URL_ASCII_RE.fullmatch(url) is None:
    return False
  try:
    parsed = urlparse(url)
    _ = parsed.port
  except ValueError:
    return False
  if parsed.scheme != "https" or parsed.username is not None or parsed.password is not None:
    return False
  if not parsed.hostname:
    return False
  hostname = parsed.hostname.rstrip(".").lower()
  if not hostname or hostname == "localhost" or hostname.endswith(".localhost") or is_ip_literal(hostname):
    return False
  return is_allowed_host(hostname, extra_urls=extra_urls, env_vars=env_vars)


def is_valid_header_name(name: Any) -> bool:
  return (
    isinstance(name, str)
    and _HEADER_NAME_RE.fullmatch(name) is not None
    and name.lower() not in DISALLOWED_HEADERS
  )


def is_valid_headers(headers: Any) -> bool:
  if not isinstance(headers, dict):
    return False
  return all(
    is_valid_header_name(k)
    and isinstance(v, str)
    and _HEADER_VALUE_RE.fullmatch(v) is not None
    for k, v in headers.items()
  )


def is_redirect_status(status_code: Any) -> bool:
  return isinstance(status_code, int) and 300 <= status_code < 400


def resolve_and_validate_addrs(host: str, port: int) -> list[tuple[int, int, int, tuple]]:
  if host.startswith("[") and host.endswith("]"):
    host = host[1:-1]
  addrs = socket.getaddrinfo(host, port, allowed_gai_family(), socket.SOCK_STREAM)
  if not addrs:
    raise OSError("getaddrinfo returns an empty list")
  validated: list[tuple[int, int, int, tuple]] = []
  for af, socktype, proto, _canonname, sockaddr in addrs:
    ip = ipaddress.ip_address(str(sockaddr[0]).split("%", 1)[0])
    if is_disallowed_ip(ip):
      raise ValueError(f"disallowed signed url ip: {ip}")
    validated.append((af, socktype, proto, sockaddr))
  return validated


class PinnedHTTPSConnection(HTTPSConnection):
  def _new_conn(self) -> socket.socket:
    try:
      addrs = resolve_and_validate_addrs(self._dns_host, self.port)
    except socket.gaierror as e:
      raise NameResolutionError(self.host, self, e) from e
    except OSError as e:
      raise NewConnectionError(self, f"Failed to establish a new connection: {e}") from e

    err: OSError | None = None
    for af, socktype, proto, sockaddr in addrs:
      sock: socket.socket | None = None
      try:
        sock = socket.socket(af, socktype, proto)
        if self.socket_options:
          for opt in self.socket_options:
            if af == socket.AF_INET6 and opt[0] == socket.IPPROTO_IP:
              continue
            sock.setsockopt(*opt)
        if self.timeout is not _DEFAULT_TIMEOUT:
          sock.settimeout(self.timeout)
        if self.source_address:
          sock.bind(self.source_address)
        sock.connect(sockaddr)
        sys.audit("http.client.connect", self, self.host, self.port)
        return sock
      except TimeoutError as e:
        if sock is not None:
          sock.close()
        raise ConnectTimeoutError(self, f"Connection to {self.host} timed out. (connect timeout={self.timeout})") from e
      except OSError as e:
        err = e
        if sock is not None:
          sock.close()

    raise NewConnectionError(self, f"Failed to establish a new connection: {err}") from err


class PinnedHTTPSConnectionPool(HTTPSConnectionPool):
  ConnectionCls = cast(Any, PinnedHTTPSConnection)


class PinnedHTTPSAdapter(HTTPAdapter):
  def __init__(self, *args: Any, socket_options: list[tuple[int, int, int]] | None = None, **kwargs: Any):
    self._socket_options = socket_options
    super().__init__(*args, **kwargs)

  def init_poolmanager(self, connections, maxsize, block=DEFAULT_POOLBLOCK, **pool_kwargs):
    if self._socket_options is not None:
      pool_kwargs["socket_options"] = list(self._socket_options)
    super().init_poolmanager(connections, maxsize, block, **pool_kwargs)
    self.poolmanager.pool_classes_by_scheme = cast(Any, {"https": PinnedHTTPSConnectionPool})


def create_signed_url_session(*, socket_options: list[tuple[int, int, int]] | None = None) -> requests.Session:
  session = requests.Session()
  session.adapters.pop("http://", None)
  session.mount("https://", PinnedHTTPSAdapter(socket_options=socket_options))
  return session
