"""Stampa ingressi/uscite dei modelli ONNX (per progettare il runner mobile)."""
import base64
import binascii
import io
import pickle
import pickletools
import sys

_ALLOWED_OPCODES = frozenset({
  "PROTO",
  "FRAME",
  "STOP",
  "EMPTY_DICT",
  "DICT",
  "SETITEM",
  "SETITEMS",
  "EMPTY_TUPLE",
  "TUPLE",
  "TUPLE1",
  "TUPLE2",
  "TUPLE3",
  "MARK",
  "POP",
  "POP_MARK",
  "DUP",
  "PUT",
  "BINPUT",
  "LONG_BINPUT",
  "GET",
  "BINGET",
  "LONG_BINGET",
  "MEMOIZE",
  "STRING",
  "BINSTRING",
  "SHORT_BINSTRING",
  "UNICODE",
  "BINUNICODE",
  "SHORT_BINUNICODE",
  "BINUNICODE8",
  "INT",
  "BININT",
  "BININT1",
  "BININT2",
  "LONG",
  "LONG1",
  "LONG4",
  "NONE",
  "GLOBAL",
  "STACK_GLOBAL",
  "REDUCE",
})

_ALLOWED_SLICE_MODULES = frozenset({"builtins", "__builtin__"})
_ALLOWED_GLOBAL_ARGS = frozenset({"builtins slice", "__builtin__ slice"})


class _OutputSlicesUnpickler(pickle.Unpickler):
  def find_class(self, module: str, name: str):
    if module in _ALLOWED_SLICE_MODULES and name == "slice":
      return slice
    raise pickle.UnpicklingError(f"Disallowed pickle global: {module}.{name}")


def _is_valid_slice_bound(value: object) -> bool:
  return value is None or (isinstance(value, int) and not isinstance(value, bool))


def parse_output_slices(raw: str) -> dict[str, slice]:
  if not isinstance(raw, str):
    raise ValueError("output_slices metadata must be a base64 string")
  encoded = raw.strip()
  if not encoded:
    raise ValueError("output_slices metadata is empty")

  payload = base64.b64decode(encoded, validate=True)
  if not payload:
    raise ValueError("output_slices metadata decoded to empty bytes")

  saw_stop = False
  for opcode, arg, _pos in pickletools.genops(payload):
    if opcode.name not in _ALLOWED_OPCODES:
      raise pickle.UnpicklingError(f"Disallowed pickle opcode: {opcode.name}")
    if opcode.name == "GLOBAL" and arg not in _ALLOWED_GLOBAL_ARGS:
      raise pickle.UnpicklingError(f"Disallowed pickle global: {arg}")
    if opcode.name == "STOP":
      saw_stop = True

  if not saw_stop:
    raise pickle.UnpicklingError("Truncated pickle stream: missing STOP opcode")

  try:
    result = _OutputSlicesUnpickler(io.BytesIO(payload)).load()
  except (EOFError, IndexError, TypeError) as exc:
    raise pickle.UnpicklingError(f"Malformed pickle stream: {exc}") from exc

  if not isinstance(result, dict):
    raise ValueError(f"Expected dict[str, slice] for output_slices, got {type(result).__name__}")

  for key, value in result.items():
    if not isinstance(key, str):
      raise ValueError(f"Expected str key in output_slices, got {type(key).__name__}")
    if not isinstance(value, slice):
      raise ValueError(f"Expected slice value for key {key!r}, got {type(value).__name__}")
    if not all(_is_valid_slice_bound(b) for b in (value.start, value.stop, value.step)):
      raise ValueError(f"Invalid slice bounds for key {key!r}: {value!r}")

  return result


def inspect_model(path: str) -> None:
  import onnxruntime as ort

  s = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
  print(f"== {path}")
  for i in s.get_inputs():
    print("IN ", i.name, i.shape, i.type)
  for o in s.get_outputs():
    print("OUT", o.name, o.shape, o.type)
  meta = s.get_modelmeta()
  m = meta.custom_metadata_map
  print("META keys", list(m.keys()))
  if "output_slices" in m:
    try:
      print("SLICES", parse_output_slices(m["output_slices"]))
    except (ValueError, binascii.Error, pickle.UnpicklingError) as exc:
      print(f"WARNING: ignoring invalid output_slices metadata: {exc}", file=sys.stderr)


def main(argv: list[str] | None = None) -> None:
  paths = sys.argv[1:] if argv is None else argv
  for path in paths:
    inspect_model(path)


if __name__ == "__main__":
  main()
