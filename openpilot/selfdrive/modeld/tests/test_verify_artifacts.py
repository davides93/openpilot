import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from openpilot.common.parameterized import parameterized
from openpilot.selfdrive.modeld import verify_artifacts
from openpilot.selfdrive.modeld.verify_artifacts import artifact_error

METADATA = {'jit': '{}'}
POINTER = b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"0" * 64 + b"\nsize 1234\n"


def safetensors(header, data=b'\0' * 300) -> bytes:
  raw = json.dumps(header).encode()
  return struct.pack('<Q', len(raw)) + raw + data


def tensor(begin, end):
  return {'dtype': 'U8', 'shape': [end - begin], 'data_offsets': [begin, end]}


# with the gap between tensors that alignment leaves
VALID = safetensors({'__metadata__': METADATA, '0': tensor(0, 36), '1': tensor(256, 300)})


class TestVerifyArtifacts(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.path = Path(tmp.name) / "model.safetensors"

  def error(self, content: bytes) -> str | None:
    self.path.write_bytes(content)
    return artifact_error(self.path)

  def test_valid(self):
    assert self.error(VALID) is None
    assert self.error(VALID + b'\0' * 212) is None  # padded at the end

  def test_written_by_tinygrad(self):
    from tinygrad import Tensor
    from tinygrad.nn.state import safe_save
    safe_save({'a': Tensor([1., 2., 3.]), 'b': Tensor([4, 5])}, str(self.path), metadata=METADATA, align=256)
    assert artifact_error(self.path) is None
    whole = self.path.read_bytes()
    assert self.error(whole[:len(whole) // 2]) is not None

  def test_every_truncation(self):
    for size in range(len(VALID)):
      assert self.error(VALID[:size]) is not None, size

  @parameterized.expand([
    ("lfs_pointer", POINTER),
    ("one_byte", b'\0'),
    ("zeros", b'\0' * 1000),
    ("text", b'<html>not found</html>' * 50),
    ("not_an_object", safetensors([])),
    ("no_metadata", safetensors({'0': tensor(0, 36)})),
    ("no_model", safetensors({'__metadata__': {}, '0': tensor(0, 36)})),
    ("no_tensors", safetensors({'__metadata__': METADATA})),
    ("no_offsets", safetensors({'__metadata__': METADATA, '0': {'dtype': 'U8', 'shape': [1]}})),
    ("backwards", safetensors({'__metadata__': METADATA, '0': tensor(36, 0)})),
  ])
  def test_invalid(self, _name, content):
    assert self.error(content) is not None

  def test_missing(self):
    assert artifact_error(self.path) is not None

  def test_command(self):
    def run(*paths):
      return subprocess.run([sys.executable, verify_artifacts.__file__, *map(str, paths)], capture_output=True, text=True)
    self.path.write_bytes(VALID)
    broken = self.path.with_name("broken.safetensors")
    broken.write_bytes(VALID[:-1])
    assert run(self.path).returncode == 0
    result = run(self.path, broken)
    assert result.returncode == 1
    assert result.stderr == "modeld: broken.safetensors is truncated\n"
    assert run().returncode != 0


if __name__ == "__main__":
  unittest.main()
