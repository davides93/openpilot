import base64
import binascii
import pickle
import sys
import types

import pytest

from mobile_observer.tools.inspect_model import inspect_model, parse_output_slices


def _encode(obj: object, protocol: int = pickle.HIGHEST_PROTOCOL) -> str:
  return base64.b64encode(pickle.dumps(obj, protocol=protocol)).decode("ascii")


@pytest.mark.parametrize("protocol", range(pickle.HIGHEST_PROTOCOL + 1))
def test_parse_output_slices_valid_all_protocols(protocol):
  expected = {
    "lane_lines": slice(0, 528, None),
    "plan": slice(None, 1907, None),
    "action": slice(2062, None, 2),
    "all": slice(None, None, None),
    "reversed": slice(10, 0, -1),
  }
  assert parse_output_slices(_encode(expected, protocol=protocol)) == expected


def test_parse_output_slices_empty_dict():
  assert parse_output_slices(_encode({})) == {}


@pytest.mark.parametrize("raw", ["", "   ", "\n\t"])
def test_parse_output_slices_rejects_empty_strings(raw):
  with pytest.raises(ValueError):
    parse_output_slices(raw)


@pytest.mark.parametrize("raw", ["abc", "not!valid!base64", "===="])
def test_parse_output_slices_rejects_malformed_base64(raw):
  with pytest.raises((binascii.Error, ValueError)):
    parse_output_slices(raw)


def test_parse_output_slices_rejects_truncated_pickle():
  payload = pickle.dumps({"a": slice(0, 1)}, protocol=4)[:-2]
  raw = base64.b64encode(payload).decode("ascii")
  with pytest.raises((pickle.UnpicklingError, ValueError)):
    parse_output_slices(raw)


@pytest.mark.parametrize("protocol", range(pickle.HIGHEST_PROTOCOL + 1))
def test_parse_output_slices_rejects_non_slice_globals(protocol):
  executed = []

  class Exploit:
    def __reduce__(self):
      return (eval, ("executed.append(1)",))

  raw = _encode(Exploit(), protocol=protocol)
  with pytest.raises(pickle.UnpicklingError):
    parse_output_slices(raw)
  assert executed == []


@pytest.mark.parametrize("payload", [
  # INST opcode (protocol 0)
  b"(ios\nsystem\n.",
  # OBJ opcode (protocol 1)
  b"(cbuiltins\nslice\no.",
  # NEWOBJ opcode (protocol 2)
  b"\x80\x02cbuiltins\nslice\n)\x81.",
  # NEWOBJ_EX opcode (protocol 4)
  b"\x80\x04\x8c\x08builtins\x8c\x05slice\x93)}\x92.",
  # BUILD opcode
  b"}\x7db.",
  # PERSID opcode
  b"P123\n.",
  # BINPERSID opcode
  b"K\x01Q.",
  # EXT1 / EXT2 / EXT4 opcodes
  b"\x80\x02\x82\x01.",
  b"\x80\x02\x83\x01\x00.",
  b"\x80\x02\x84\x01\x00\x00\x00.",
])
def test_parse_output_slices_rejects_disallowed_opcodes(payload):
  raw = base64.b64encode(payload).decode("ascii")
  with pytest.raises(pickle.UnpicklingError):
    parse_output_slices(raw)


@pytest.mark.parametrize("bad_obj", [
  slice(0, 10),
  "not a dict",
  123,
  {1: slice(0, 10)},
  {"lane_lines": (0, 528)},
  {"lane_lines": "0:528"},
  {"lane_lines": slice("0", 10)},
  {"lane_lines": slice(0, "10")},
  {"lane_lines": slice(0, 10, "1")},
])
def test_parse_output_slices_rejects_unexpected_structure(bad_obj):
  with pytest.raises((ValueError, pickle.UnpicklingError)):
    parse_output_slices(_encode(bad_obj))


@pytest.mark.parametrize("protocol", range(pickle.HIGHEST_PROTOCOL + 1))
def test_parse_output_slices_rejects_bool_slice_bounds(protocol):
  raw = _encode({"a": slice(True, 10, None)}, protocol=protocol)
  with pytest.raises((ValueError, pickle.UnpicklingError)):
    parse_output_slices(raw)


def _install_fake_ort(monkeypatch, metadata_map):
  class FakeIO:
    def __init__(self, name, shape, typ):
      self.name = name
      self.shape = shape
      self.type = typ

  class FakeMeta:
    def __init__(self, custom_metadata_map):
      self.custom_metadata_map = custom_metadata_map

  class FakeSession:
    def __init__(self, path, providers=None):
      self.path = path
      self.providers = providers

    def get_inputs(self):
      return [FakeIO("new_img", [2, 6, 128, 256], "tensor(uint8)")]

    def get_outputs(self):
      return [FakeIO("outputs", [1, 2580], "tensor(float)")]

    def get_modelmeta(self):
      return FakeMeta(metadata_map)

  class FakeOrtModule(types.ModuleType):
    InferenceSession = FakeSession

  monkeypatch.setitem(sys.modules, "onnxruntime", FakeOrtModule("onnxruntime"))


def test_inspect_model_prints_valid_slices(monkeypatch, capsys):
  expected = {"action": slice(2062, 2066, None)}
  _install_fake_ort(monkeypatch, {"output_slices": _encode(expected)})

  inspect_model("model.onnx")
  captured = capsys.readouterr()
  assert f"SLICES {expected}" in captured.out
  assert captured.err == ""


def test_inspect_model_warns_on_unsafe_output_slices(monkeypatch, capsys):
  class Exploit:
    def __reduce__(self):
      return (eval, ("1/0",))

  _install_fake_ort(monkeypatch, {"output_slices": _encode(Exploit())})

  inspect_model("malicious.onnx")
  captured = capsys.readouterr()
  assert "SLICES" not in captured.out
  assert "WARNING:" in captured.err


def test_inspect_model_warns_on_malformed_base64(monkeypatch, capsys):
  _install_fake_ort(monkeypatch, {"output_slices": "not!valid!base64"})

  inspect_model("corrupt.onnx")
  captured = capsys.readouterr()
  assert "SLICES" not in captured.out
  assert "WARNING:" in captured.err
