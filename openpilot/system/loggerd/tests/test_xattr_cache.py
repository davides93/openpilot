import errno
import os
import tempfile
import unittest
from unittest import mock

import openpilot.system.loggerd.xattr_cache as xattr_cache
from openpilot.system.loggerd.xattr_cache import getxattr, setxattr


class TestXattrCache(unittest.TestCase):
  def setUp(self):
    self._orig_cache = xattr_cache._cached_attributes.copy()
    xattr_cache._cached_attributes.clear()

  def tearDown(self):
    xattr_cache._cached_attributes.clear()
    xattr_cache._cached_attributes.update(self._orig_cache)

  def test_lru_eviction_past_cap(self):
    with tempfile.TemporaryDirectory() as tmpdir, mock.patch.object(xattr_cache, "MAX_CACHE_ENTRIES", 3):
      files = []
      for i in range(4):
        p = os.path.join(tmpdir, f"f{i}")
        with open(p, "wb") as f:
          f.write(b"x")
        os.setxattr(p, "user.test", f"v{i}".encode())
        files.append(p)

      assert getxattr(files[0], "user.test") == b"v0"
      assert getxattr(files[1], "user.test") == b"v1"
      assert getxattr(files[2], "user.test") == b"v2"
      assert len(xattr_cache._cached_attributes) == 3

      # Refresh files[0] so files[1] becomes the least recently used entry
      assert getxattr(files[0], "user.test") == b"v0"

      # Adding files[3] must evict files[1]
      assert getxattr(files[3], "user.test") == b"v3"
      assert len(xattr_cache._cached_attributes) == 3
      assert (files[1], "user.test") not in xattr_cache._cached_attributes
      assert (files[0], "user.test") in xattr_cache._cached_attributes
      assert (files[2], "user.test") in xattr_cache._cached_attributes
      assert (files[3], "user.test") in xattr_cache._cached_attributes

  def test_setxattr_invalidates_cache(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      p = os.path.join(tmpdir, "file")
      with open(p, "wb") as f:
        f.write(b"x")

      assert getxattr(p, "user.upload") is None
      assert (p, "user.upload") in xattr_cache._cached_attributes

      setxattr(p, "user.upload", b"1")
      assert (p, "user.upload") not in xattr_cache._cached_attributes
      assert getxattr(p, "user.upload") == b"1"

  def test_non_enodata_oserror_not_cached(self):
    missing = "/tmp/definitely_missing_xattr_cache_test_file"
    with self.assertRaises(OSError) as ctx:
      getxattr(missing, "user.upload")
    assert ctx.exception.errno == errno.ENOENT
    assert (missing, "user.upload") not in xattr_cache._cached_attributes
