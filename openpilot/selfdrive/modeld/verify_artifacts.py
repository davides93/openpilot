#!/usr/bin/env python3
"""Check that compiled models are whole safetensors files, without loading them."""
import json
import struct
import sys
from pathlib import Path


def artifact_error(path: str | Path) -> str | None:
  """Why the file can't be a compiled model, None if it can."""
  try:
    size = Path(path).stat().st_size
    with open(path, 'rb') as f:
      start = f.read(8)
      if start == b'version ':
        return "is a Git LFS pointer"
      if len(start) < 8:
        return "is empty or truncated"
      header_size = struct.unpack('<Q', start)[0]
      if header_size > size - 8:
        return "is truncated, or not a safetensors file"
      header = json.loads(f.read(header_size))

    if 'jit' not in header.pop('__metadata__'):
      return "has no compiled model"
    if not header:
      return "has no tensors"
    for tensor in header.values():
      begin, end = tensor['data_offsets']
      if not 0 <= begin <= end:
        return "has a broken header"
      if 8 + header_size + end > size:
        return "is truncated"
  except OSError as e:
    return f"can't be read: {e.strerror}"
  except (ValueError, KeyError, TypeError, AttributeError):
    return "has a broken header"
  return None


def verify_artifacts(paths: list[str]) -> bool:
  errors = [f"{Path(path).name} {error}" for path in paths if (error := artifact_error(path)) is not None]
  for error in errors:
    print(f"modeld: {error}", file=sys.stderr)
  if not errors:
    print(f"modeld: verified {len(paths)} model artifacts")
  return not errors


if __name__ == "__main__":
  if len(sys.argv) < 2:
    sys.exit(f"usage: {sys.argv[0]} ARTIFACT...")
  sys.exit(0 if verify_artifacts(sys.argv[1:]) else 1)
