#!/usr/bin/env python3

import ast
import json
import os
import struct
import sys
import textwrap
import traceback
from collections.abc import Callable
from typing import Any, BinaryIO

import numpy as np

SAFE_BUILTINS = {
  "abs": abs,
  "min": min,
  "max": max,
  "sum": sum,
  "len": len,
  "range": range,
  "float": float,
  "int": int,
  "bool": bool,
  "round": round,
  "enumerate": enumerate,
  "zip": zip,
  "True": True,
  "False": False,
  "None": None,
}

DISALLOWED_NAMES = frozenset({
  "__builtins__",
  "__import__",
  "__loader__",
  "__spec__",
  "breakpoint",
  "classmethod",
  "compile",
  "copyright",
  "credits",
  "delattr",
  "dir",
  "eval",
  "exec",
  "exit",
  "getattr",
  "globals",
  "hasattr",
  "help",
  "input",
  "license",
  "locals",
  "memoryview",
  "object",
  "open",
  "property",
  "quit",
  "setattr",
  "staticmethod",
  "super",
  "type",
  "vars",
})

ALLOWED_NP_ATTRS = frozenset({
  # Constants and dtypes
  "pi",
  "e",
  "inf",
  "nan",
  "newaxis",
  "bool_",
  "int8",
  "int16",
  "int32",
  "int64",
  "uint8",
  "uint16",
  "uint32",
  "uint64",
  "float32",
  "float64",
  # Array creation and manipulation (pure in-memory, no I/O)
  "array",
  "asarray",
  "zeros",
  "zeros_like",
  "ones",
  "ones_like",
  "empty",
  "empty_like",
  "full",
  "full_like",
  "arange",
  "linspace",
  "logspace",
  "meshgrid",
  "concatenate",
  "stack",
  "vstack",
  "hstack",
  "column_stack",
  "append",
  "insert",
  "delete",
  "split",
  "array_split",
  "tile",
  "repeat",
  "pad",
  "reshape",
  "ravel",
  "squeeze",
  "expand_dims",
  "transpose",
  "swapaxes",
  "roll",
  "flip",
  "sort",
  "argsort",
  "unique",
  "nonzero",
  "flatnonzero",
  "argwhere",
  "where",
  "select",
  "piecewise",
  "take",
  "clip",
  "copy",
  "searchsorted",
  "interp",
  "digitize",
  "histogram",
  "bincount",
  # Math, trigonometry, hyperbolic, exponential, rounding
  "abs",
  "fabs",
  "sign",
  "positive",
  "negative",
  "add",
  "subtract",
  "multiply",
  "divide",
  "true_divide",
  "floor_divide",
  "power",
  "float_power",
  "mod",
  "fmod",
  "remainder",
  "divmod",
  "reciprocal",
  "sqrt",
  "cbrt",
  "square",
  "exp",
  "exp2",
  "expm1",
  "log",
  "log2",
  "log10",
  "log1p",
  "hypot",
  "sin",
  "cos",
  "tan",
  "arcsin",
  "arccos",
  "arctan",
  "arctan2",
  "degrees",
  "radians",
  "deg2rad",
  "rad2deg",
  "unwrap",
  "sinh",
  "cosh",
  "tanh",
  "arcsinh",
  "arccosh",
  "arctanh",
  "round",
  "around",
  "rint",
  "fix",
  "floor",
  "ceil",
  "trunc",
  "maximum",
  "minimum",
  "fmax",
  "fmin",
  "nan_to_num",
  "real",
  "imag",
  "conj",
  "angle",
  # Reductions, statistics, calculus, signal processing
  "sum",
  "nansum",
  "prod",
  "nanprod",
  "cumsum",
  "nancumsum",
  "cumprod",
  "nancumprod",
  "diff",
  "ediff1d",
  "gradient",
  "trapezoid",
  "convolve",
  "correlate",
  "corrcoef",
  "cov",
  "cross",
  "dot",
  "inner",
  "outer",
  "matmul",
  "vdot",
  "mean",
  "nanmean",
  "median",
  "nanmedian",
  "average",
  "std",
  "nanstd",
  "var",
  "nanvar",
  "min",
  "amin",
  "nanmin",
  "max",
  "amax",
  "nanmax",
  "ptp",
  "percentile",
  "nanpercentile",
  "quantile",
  "nanquantile",
  "argmin",
  "nanargmin",
  "argmax",
  "nanargmax",
  "all",
  "any",
  "count_nonzero",
  "polyfit",
  "polyval",
  "roots",
  # Logical, comparison, predicates, bitwise
  "isnan",
  "isinf",
  "isfinite",
  "isposinf",
  "isneginf",
  "isclose",
  "allclose",
  "array_equal",
  "logical_and",
  "logical_or",
  "logical_not",
  "logical_xor",
  "greater",
  "greater_equal",
  "less",
  "less_equal",
  "equal",
  "not_equal",
  "bitwise_and",
  "bitwise_or",
  "bitwise_xor",
  "invert",
})

ALLOWED_NDARRAY_ATTRS = frozenset({
  "shape",
  "size",
  "ndim",
  "dtype",
  "T",
  "flat",
  "real",
  "imag",
  "astype",
  "copy",
  "reshape",
  "ravel",
  "flatten",
  "squeeze",
  "transpose",
  "swapaxes",
  "clip",
  "round",
  "min",
  "max",
  "argmin",
  "argmax",
  "sum",
  "prod",
  "cumsum",
  "cumprod",
  "mean",
  "std",
  "var",
  "ptp",
  "all",
  "any",
  "sort",
  "argsort",
  "tolist",
  "item",
  "fill",
  "conj",
  "dot",
  "nonzero",
  "searchsorted",
  "take",
  "repeat",
  "diagonal",
  "trace",
})

ALLOWED_ATTRS = ALLOWED_NP_ATTRS | ALLOWED_NDARRAY_ATTRS

ALLOWED_NODES = (
  # Roots
  ast.Module,
  ast.Expression,
  # Statements
  ast.FunctionDef,
  ast.Return,
  ast.Assign,
  ast.AugAssign,
  ast.AnnAssign,
  ast.For,
  ast.While,
  ast.If,
  ast.Expr,
  ast.Pass,
  ast.Break,
  ast.Continue,
  ast.Global,
  ast.Nonlocal,
  # Expressions
  ast.BoolOp,
  ast.BinOp,
  ast.UnaryOp,
  ast.Lambda,
  ast.IfExp,
  ast.Dict,
  ast.Set,
  ast.List,
  ast.Tuple,
  ast.ListComp,
  ast.SetComp,
  ast.DictComp,
  ast.comprehension,
  ast.Compare,
  ast.Call,
  ast.Constant,
  ast.Attribute,
  ast.Subscript,
  ast.Slice,
  ast.Starred,
  ast.Name,
  ast.NamedExpr,
  # Contexts
  ast.Load,
  ast.Store,
  # Boolean operators
  ast.And,
  ast.Or,
  # Binary operators
  ast.Add,
  ast.Sub,
  ast.Mult,
  ast.MatMult,
  ast.Div,
  ast.Mod,
  ast.Pow,
  ast.LShift,
  ast.RShift,
  ast.BitOr,
  ast.BitXor,
  ast.BitAnd,
  ast.FloorDiv,
  # Unary operators
  ast.Invert,
  ast.Not,
  ast.UAdd,
  ast.USub,
  # Comparison operators
  ast.Eq,
  ast.NotEq,
  ast.Lt,
  ast.LtE,
  ast.Gt,
  ast.GtE,
  ast.Is,
  ast.IsNot,
  ast.In,
  ast.NotIn,
  # Function arguments and keywords
  ast.arguments,
  ast.arg,
  ast.keyword,
)


class _SafeNumPyProxy:
  __slots__ = ()

  def __getattr__(self, name: str):
    if name.startswith("_") or name not in ALLOWED_NP_ATTRS:
      raise AttributeError(f"Disallowed NumPy attribute: {name!r}")
    return getattr(np, name)

  def __setattr__(self, name: str, value) -> None:
    raise AttributeError("NumPy proxy is read-only")

  def __delattr__(self, name: str) -> None:
    raise AttributeError("NumPy proxy is read-only")

  def __dir__(self) -> list[str]:
    return sorted(ALLOWED_NP_ATTRS)


SAFE_NP = _SafeNumPyProxy()


def _is_dunder_name(name: str) -> bool:
  return len(name) >= 4 and name.startswith("__") and name.endswith("__")


def _validate_identifier(name: str) -> None:
  if name in DISALLOWED_NAMES or _is_dunder_name(name):
    raise ValueError(f"Disallowed name in custom Python code: {name!r}")


def _validate_ast(tree: ast.AST) -> None:
  for node in ast.walk(tree):
    if type(node) not in ALLOWED_NODES:
      raise ValueError(f"Disallowed Python construct in custom Python code: {type(node).__name__}")
    if isinstance(node, ast.comprehension) and node.is_async:
      raise ValueError("Disallowed Python construct in custom Python code: async comprehension")
    if isinstance(node, ast.Attribute):
      if node.attr.startswith("_") or node.attr not in ALLOWED_ATTRS:
        raise ValueError(f"Disallowed attribute access in custom Python code: {node.attr!r}")
    elif isinstance(node, ast.Name):
      _validate_identifier(node.id)
    elif isinstance(node, ast.FunctionDef):
      _validate_identifier(node.name)
    elif isinstance(node, ast.arg):
      _validate_identifier(node.arg)
    elif isinstance(node, ast.keyword):
      if node.arg is not None:
        _validate_identifier(node.arg)
    elif isinstance(node, ast.Global):
      for name in node.names:
        _validate_identifier(name)
    elif isinstance(node, ast.Nonlocal):
      for name in node.names:
        _validate_identifier(name)
    elif isinstance(node, ast.Call):
      if isinstance(node.func, ast.Name):
        _validate_identifier(node.func.id)


def _load_manifest(path: str) -> dict:
  with open(path, encoding="utf-8") as f:
    return json.load(f)


def _load_vector(path: str) -> np.ndarray:
  return np.fromfile(path, dtype=np.float64)


def _write_vector(path: str, values: np.ndarray) -> None:
  np.asarray(values, dtype=np.float64).tofile(path)


def _resample_to_reference(ref_t: np.ndarray, src_t: np.ndarray, src_v: np.ndarray) -> np.ndarray:
  ref_t = np.asarray(ref_t, dtype=np.float64).reshape(-1)
  src_t = np.asarray(src_t, dtype=np.float64).reshape(-1)
  src_v = np.asarray(src_v, dtype=np.float64).reshape(-1)
  if ref_t.size == 0 or src_t.size == 0 or src_v.size == 0:
    return np.empty_like(ref_t)
  indices = np.searchsorted(src_t, ref_t, side="right") - 1
  indices = np.clip(indices, 0, src_v.size - 1)
  return src_v[indices]


def _evaluate_user_code(code: str, env: dict):
  stripped = code.strip()
  if not stripped:
    raise ValueError("Function body is empty")

  expr = stripped
  if expr.startswith("return "):
    expr = expr[7:].strip()
  expr_tree = None
  try:
    expr_tree = ast.parse(expr, mode="eval")
  except SyntaxError:
    pass
  if expr_tree is not None:
    _validate_ast(expr_tree)
    return eval(compile(expr_tree, "<custom_series>", "eval"), env, env)

  function_src = "def _jotpluggler_eval():\n" + textwrap.indent(code, "    ")
  func_tree = ast.parse(function_src, mode="exec")
  _validate_ast(func_tree)
  exec(compile(func_tree, "<custom_series>", "exec"), env, env)
  return env["_jotpluggler_eval"]()


_FRAME_HEADER = struct.Struct("<IQ")


def _evaluate_curve(
  get_t: Callable[[str], np.ndarray],
  get_v: Callable[[str], np.ndarray],
  paths: list[str],
  linked_source: str,
  additional_sources: list[str],
  globals_code: str,
  user_code: str,
) -> tuple[np.ndarray, np.ndarray]:
  first_path: str | None = linked_source or None

  def remember(path: str) -> None:
    nonlocal first_path
    if first_path is None:
      first_path = path

  def t(path: str) -> np.ndarray:
    remember(path)
    return get_t(path)

  def v(path: str) -> np.ndarray:
    remember(path)
    return get_v(path)

  env: dict[str, Any] = {
    "__builtins__": dict(SAFE_BUILTINS),
    "np": SAFE_NP,
    "t": t,
    "v": v,
    "paths": list(paths),
    "linked_source": linked_source,
    "additional_sources": list(additional_sources),
  }

  reference_time: np.ndarray | None = None
  if linked_source:
    reference_time = get_t(linked_source)
    env["time"] = reference_time
    env["value"] = get_v(linked_source)

  for i, path in enumerate(additional_sources, start=1):
    if reference_time is None:
      env[f"t{i}"] = get_t(path)
      env[f"v{i}"] = get_v(path)
    else:
      env[f"t{i}"] = reference_time
      env[f"v{i}"] = _resample_to_reference(reference_time, get_t(path), get_v(path))

  if globals_code.strip():
    globals_tree = ast.parse(globals_code, mode="exec")
    _validate_ast(globals_tree)
    exec(compile(globals_tree, "<custom_series_globals>", "exec"), env, env)

  result = _evaluate_user_code(user_code, env)

  if isinstance(result, tuple) and len(result) == 2:
    result_t, result_v = result
  else:
    if first_path is None:
      raise ValueError("No reference series found. Set an input timeseries or return (times, values).")
    result_t = get_t(first_path)
    result_v = result

  result_t = np.asarray(result_t, dtype=np.float64).reshape(-1)
  result_v = np.asarray(result_v, dtype=np.float64).reshape(-1)
  if result_t.size == 0 or result_v.size == 0:
    raise ValueError("Custom series returned an empty result")
  if result_t.shape != result_v.shape:
    raise ValueError(f"Time/value arrays must have the same shape, got {result_t.shape} and {result_v.shape}")

  return result_t, result_v


def _read_exact(stream: BinaryIO, count: int, allow_eof: bool = False) -> bytes:
  if count == 0:
    return b""
  chunks: list[bytes] = []
  remaining = count
  while remaining > 0:
    chunk = stream.read(remaining)
    if not chunk:
      if allow_eof and not chunks:
        return b""
      raise EOFError("Unexpected EOF while reading worker frame")
    chunks.append(chunk)
    remaining -= len(chunk)
  return chunks[0] if len(chunks) == 1 else b"".join(chunks)


def _write_frame(stream: BinaryIO, header: dict[str, Any], bin_chunks: list[bytes] | None = None) -> None:
  json_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
  bin_len = sum(len(chunk) for chunk in bin_chunks) if bin_chunks else 0
  stream.write(_FRAME_HEADER.pack(len(json_bytes), bin_len))
  if json_bytes:
    stream.write(json_bytes)
  if bin_chunks:
    for chunk in bin_chunks:
      if chunk:
        stream.write(chunk)
  stream.flush()


def _run_worker() -> int:
  # Preserve raw fd 1 for binary framed responses and redirect stdout to stderr
  # so stray output never corrupts the protocol stream.
  proto_fd = os.dup(1)
  os.dup2(2, 1)
  proto_in = sys.stdin.buffer
  proto_out = os.fdopen(proto_fd, "wb", buffering=0)

  worker_paths: list[str] = []
  try:
    while True:
      raw_header = _read_exact(proto_in, _FRAME_HEADER.size, allow_eof=True)
      if not raw_header:
        return 0
      json_len, bin_len = _FRAME_HEADER.unpack(raw_header)
      req = json.loads(_read_exact(proto_in, json_len).decode("utf-8"))
      bin_payload = _read_exact(proto_in, bin_len) if bin_len > 0 else b""

      op = req.get("op")
      if op == "ping":
        _write_frame(proto_out, {"ok": True})
      elif op == "set_paths":
        worker_paths = [str(p) for p in req.get("paths", [])]
        _write_frame(proto_out, {"ok": True})
      elif op == "eval_batch":
        shared_t: dict[str, np.ndarray] = {}
        shared_v: dict[str, np.ndarray] = {}
        for entry in req.get("series", []):
          path = entry["path"]
          t_off = int(entry["t_offset"])
          t_cnt = int(entry["t_count"])
          v_off = int(entry["v_offset"])
          v_cnt = int(entry["v_count"])
          shared_t[path] = np.frombuffer(bin_payload, dtype=np.float64, count=t_cnt, offset=t_off)
          shared_v[path] = np.frombuffer(bin_payload, dtype=np.float64, count=v_cnt, offset=v_off)

        results: list[dict[str, Any]] = []
        out_chunks: list[bytes] = []
        out_offset = 0

        for curve in req.get("curves", []):
          curve_id = curve["id"]
          curve_t_cache: dict[str, np.ndarray] = {}
          curve_v_cache: dict[str, np.ndarray] = {}

          def get_curve_t(
            path: str,
            _cache: dict[str, np.ndarray] = curve_t_cache,
            _shared: dict[str, np.ndarray] = shared_t,
          ) -> np.ndarray:
            arr = _cache.get(path)
            if arr is None:
              arr = _shared[path].copy()
              _cache[path] = arr
            return arr

          def get_curve_v(
            path: str,
            _cache: dict[str, np.ndarray] = curve_v_cache,
            _shared: dict[str, np.ndarray] = shared_v,
          ) -> np.ndarray:
            arr = _cache.get(path)
            if arr is None:
              arr = _shared[path].copy()
              _cache[path] = arr
            return arr

          try:
            result_t, result_v = _evaluate_curve(
              get_curve_t,
              get_curve_v,
              worker_paths,
              curve.get("linked_source") or "",
              list(curve.get("additional_sources", [])),
              curve.get("globals_code") or "",
              curve.get("function_code") or "",
            )
            t_bytes = np.ascontiguousarray(result_t, dtype="<f8").tobytes()
            v_bytes = np.ascontiguousarray(result_v, dtype="<f8").tobytes()
            t_offset = out_offset
            out_offset += len(t_bytes)
            v_offset = out_offset
            out_offset += len(v_bytes)
            out_chunks.append(t_bytes)
            out_chunks.append(v_bytes)
            results.append({
              "id": curve_id,
              "ok": True,
              "t_offset": t_offset,
              "t_count": int(result_t.size),
              "v_offset": v_offset,
              "v_count": int(result_v.size),
            })
          except Exception:
            results.append({
              "id": curve_id,
              "ok": False,
              "error": traceback.format_exc().strip(),
            })

        _write_frame(proto_out, {"ok": True, "results": results}, out_chunks)
      else:
        _write_frame(proto_out, {"ok": False, "error": f"Unknown worker op: {op!r}"})
  except EOFError:
    return 0
  finally:
    proto_out.close()


def main() -> int:
  if len(sys.argv) == 2 and sys.argv[1] == "--worker":
    return _run_worker()

  if len(sys.argv) != 6:
    print("usage: math_eval.py <manifest.json> <globals.py> <code.py> <out_t.bin> <out_v.bin>", file=sys.stderr)
    return 2

  manifest_path, globals_path, code_path, out_t_path, out_v_path = sys.argv[1:6]
  manifest = _load_manifest(manifest_path)

  series_t = {}
  series_v = {}
  for entry in manifest.get("series", []):
    path = entry["path"]
    series_t[path] = _load_vector(entry["t"])
    series_v[path] = _load_vector(entry["v"])

  with open(globals_path, encoding="utf-8") as f:
    globals_code = f.read()
  with open(code_path, encoding="utf-8") as f:
    user_code = f.read()

  result_t, result_v = _evaluate_curve(
    series_t.__getitem__,
    series_v.__getitem__,
    list(manifest.get("paths", [])),
    manifest.get("linked_source") or "",
    list(manifest.get("additional_sources", [])),
    globals_code,
    user_code,
  )

  _write_vector(out_t_path, result_t)
  _write_vector(out_v_path, result_v)
  return 0


if __name__ == "__main__":
  try:
    raise SystemExit(main())
  except Exception as err:
    traceback.print_exc()
    raise SystemExit(1) from err
