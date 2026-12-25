"""Byte ranges of the hosted PMTiles basemap, cached on disk."""
from collections.abc import Callable
from contextlib import contextmanager
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import requests

from openpilot.common.api import API_HOST, Api
from openpilot.common.hardware import PC
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.signed_url import (
  create_signed_url_session,
  is_redirect_status,
  is_valid_signed_url,
)
from openpilot.selfdrive.navigation.pmtiles import HEADER_LENGTH, FetchCanceled

CACHE_LIMIT = 64 * 1024 * 1024
MERGE_GAP = 256 * 1024  # tiles this close together in the archive are fetched in one range request


def is_valid_tile_url(url: Any) -> bool:
  return is_valid_signed_url(url, extra_urls=(API_HOST,))


class RemoteTiles:
  def __init__(self):
    self.cache = Path(Paths.comma_home() if PC else '/data') / 'navigation' / 'tiles'
    self.cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    self.session = create_signed_url_session()
    self.api = Api(Params().get('DongleId'))
    self.url = ''
    self.expires = 0
    self.etag = None
    self.size = 0
    self._defer_trim = False
    self._needs_trim = False
    version = self.cache / 'version'
    try:
      header = self._fetch(0, HEADER_LENGTH)  # learns the archive's ETag and size
      expected = f'{self.etag} {self.size}'
      if not version.exists() or version.read_text() != expected:
        for cached in self.cache.iterdir():  # a new archive has new offsets
          cached.unlink(missing_ok=True)
        self._write_atomic(version, expected.encode())
      self._store(0, header)
    except Exception:
      self.close()
      raise

  def _fetch(self, offset: int, length: int, canceled: Callable[[], bool] | None = None) -> bytes:
    if canceled is not None and canceled():
      raise FetchCanceled()
    try:
      if time.time() >= self.expires - 60:  # noqa: TID251 - SAS expiry is a Unix timestamp
        response = self.api.get(f'v1/{self.api.dongle_id}/nav/tiles', access_token=self.api.get_token(), timeout=10)
        response.raise_for_status()
        metadata = response.json()
        url, expires = metadata['url'], metadata['expires']
        if not is_valid_tile_url(url):
          raise ValueError('disallowed tile url')
        self.url, self.expires = url, expires
      if not is_valid_tile_url(self.url):
        raise ValueError('disallowed tile url')
      if canceled is not None and canceled():
        raise FetchCanceled()
      headers = {'Range': f'bytes={offset}-{offset + length - 1}', 'Accept-Encoding': 'identity'}
      if self.etag is not None:
        headers['If-Match'] = self.etag
      with self.session.get(self.url, headers=headers, timeout=10, stream=True, allow_redirects=False) as response:
        if is_redirect_status(response.status_code):
          raise ValueError(f'tile redirect disallowed: {response.status_code}')
        if response.status_code != 206:
          raise OSError(f'Map tile range request failed ({response.status_code})')
        match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response.headers.get('Content-Range', ''))
        if match is None or tuple(map(int, match.groups()[:2])) != (offset, offset + length - 1):
          raise OSError('Invalid map tile range response')
        size = int(match[3])
        etag = response.headers.get('ETag')
        if not etag or (self.etag is not None and (etag != self.etag or size != self.size)):
          raise OSError('Map archive changed during read')
        data = bytearray()
        for chunk in response.iter_content(chunk_size=min(length + 1, 65536)):
          if canceled is not None and canceled():
            raise FetchCanceled()
          data.extend(chunk)
          if len(data) > length:
            raise OSError('Oversized map tile range response')
        if len(data) != length:
          raise OSError('Truncated map tile range response')
        self.size, self.etag = size, etag
        return bytes(data)
    except (requests.RequestException, ValueError, KeyError, TypeError, RuntimeError):
      # requests exceptions contain the signed URL; keep it out of logs.
      raise OSError('Unable to fetch map tiles') from None

  def _write_atomic(self, target: Path, data: bytes):
    tmp = self.cache / f'.{target.name}.{threading.get_ident()}.tmp'
    try:
      tmp.write_bytes(data)
      os.replace(tmp, target)
    except Exception:
      tmp.unlink(missing_ok=True)
      raise

  def _store(self, offset: int, data: bytes):
    self._write_atomic(self.cache / f'{offset}-{len(data)}', data)

  def _trim(self):
    files = []
    for cached in self.cache.iterdir():
      if re.fullmatch(r'\d+-\d+', cached.name):
        try:
          st = cached.stat()
          files.append((st.st_mtime, st.st_size, cached))
        except FileNotFoundError:
          pass
    size = sum(cached_size for _, cached_size, _ in files)
    for _, cached_size, cached in sorted(files):
      if size <= CACHE_LIMIT:
        break
      cached.unlink(missing_ok=True)
      size -= cached_size

  @contextmanager
  def batch(self):
    """Defer cache trimming until the end of a prefetch batch."""
    was_deferred = self._defer_trim
    self._defer_trim = True
    try:
      yield
    finally:
      self._defer_trim = was_deferred
      if not was_deferred and self._needs_trim:
        self._needs_trim = False
        self._trim()

  def read_cached(self, offset: int, length: int) -> bytes | None:
    try:
      data = (self.cache / f'{offset}-{length}').read_bytes()
      if len(data) == length:
        return data
    except FileNotFoundError:
      pass
    return None

  def read(self, offset: int, length: int, *, canceled: Callable[[], bool] | None = None) -> bytes:
    cached = self.read_cached(offset, length)
    if cached is not None:
      return cached
    data = self._fetch(offset, length, canceled=canceled)
    self._store(offset, data)
    if self._defer_trim:
      self._needs_trim = True
    else:
      self._trim()
    return data

  def prefetch(self, ranges, canceled: Callable[[], bool] | None = None):
    """Cache (offset, length) ranges ahead of reads, fetching neighboring ones in a single request."""
    missing = sorted((offset, length) for offset, length in set(ranges) if not (self.cache / f'{offset}-{length}').exists())
    if not missing:
      return
    groups = [[missing[0]]]
    for offset, length in missing[1:]:
      last_offset, last_length = groups[-1][-1]
      if offset - (last_offset + last_length) <= MERGE_GAP:
        groups[-1].append((offset, length))
      else:
        groups.append([(offset, length)])
    with self.batch():
      for group in groups:
        if canceled is not None and canceled():
          return
        start, end = group[0][0], group[-1][0] + group[-1][1]
        try:
          data = self._fetch(start, end - start, canceled=canceled)
        except FetchCanceled:
          return
        for offset, length in group:
          self._store(offset, data[offset - start:offset - start + length])
        self._needs_trim = True

  def close(self):
    self.session.close()
