#!/usr/bin/env python3

import ast
import json
import sys
import textwrap
import traceback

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

DISALLOWED_ATTRS = frozenset({
  "builtins",
  "ctypeslib",
  "distutils",
  "f2py",
  "fromfile",
  "genfromtxt",
  "lib",
  "load",
  "loadtxt",
  "memmap",
  "os",
  "save",
  "savetxt",
  "savez",
  "savez_compressed",
  "sys",
  "testing",
  "tofile",
})

DISALLOWED_NODES = (
  ast.Import,
  ast.ImportFrom,
  ast.ClassDef,
  ast.AsyncFunctionDef,
  ast.With,
  ast.AsyncWith,
  ast.Await,
  ast.Delete,
  ast.Try,
  ast.Raise,
  ast.Yield,
  ast.YieldFrom,
)


def _is_dunder_name(name: str) -> bool:
  return len(name) >= 4 and name.startswith("__") and name.endswith("__")


def _validate_identifier(name: str) -> None:
  if name in DISALLOWED_NAMES or _is_dunder_name(name):
    raise ValueError(f"Disallowed name in custom Python code: {name!r}")


def _validate_ast(tree: ast.AST) -> None:
  for node in ast.walk(tree):
    if isinstance(node, DISALLOWED_NODES):
      raise ValueError(f"Disallowed Python construct in custom Python code: {type(node).__name__}")
    if isinstance(node, ast.Attribute):
      if node.attr.startswith("__") or node.attr.endswith("__") or node.attr in DISALLOWED_ATTRS:
        raise ValueError(f"Disallowed attribute access in custom Python code: {node.attr!r}")
    elif isinstance(node, ast.Name):
      _validate_identifier(node.id)
    elif isinstance(node, ast.FunctionDef):
      _validate_identifier(node.name)
    elif isinstance(node, ast.arg):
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


def main() -> int:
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

  first_path = manifest.get("linked_source") or None

  def remember(path: str) -> None:
    nonlocal first_path
    if first_path is None:
      first_path = path

  def t(path: str) -> np.ndarray:
    remember(path)
    return series_t[path]

  def v(path: str) -> np.ndarray:
    remember(path)
    return series_v[path]

  additional_sources = list(manifest.get("additional_sources", []))
  linked_source = manifest.get("linked_source") or ""
  paths = list(manifest.get("paths", []))

  env = {
    "__builtins__": dict(SAFE_BUILTINS),
    "np": np,
    "t": t,
    "v": v,
    "paths": paths,
    "linked_source": linked_source,
    "additional_sources": additional_sources,
  }

  reference_time = None
  if linked_source:
    reference_time = series_t[linked_source]
    env["time"] = reference_time
    env["value"] = series_v[linked_source]

  for i, path in enumerate(additional_sources, start=1):
    if reference_time is None:
      env[f"t{i}"] = series_t[path]
      env[f"v{i}"] = series_v[path]
    else:
      env[f"t{i}"] = reference_time
      env[f"v{i}"] = _resample_to_reference(reference_time, series_t[path], series_v[path])

  with open(globals_path, encoding="utf-8") as f:
    globals_code = f.read()
  if globals_code.strip():
    globals_tree = ast.parse(globals_code, mode="exec")
    _validate_ast(globals_tree)
    exec(compile(globals_tree, "<custom_series_globals>", "exec"), env, env)

  with open(code_path, encoding="utf-8") as f:
    user_code = f.read()
  result = _evaluate_user_code(user_code, env)

  if isinstance(result, tuple) and len(result) == 2:
    result_t, result_v = result
  else:
    if first_path is None:
      raise ValueError("No reference series found. Set an input timeseries or return (times, values).")
    result_t = series_t[first_path]
    result_v = result

  result_t = np.asarray(result_t, dtype=np.float64).reshape(-1)
  result_v = np.asarray(result_v, dtype=np.float64).reshape(-1)
  if result_t.size == 0 or result_v.size == 0:
    raise ValueError("Custom series returned an empty result")
  if result_t.shape != result_v.shape:
    raise ValueError(f"Time/value arrays must have the same shape, got {result_t.shape} and {result_v.shape}")

  _write_vector(out_t_path, result_t)
  _write_vector(out_v_path, result_v)
  return 0


if __name__ == "__main__":
  try:
    raise SystemExit(main())
  except Exception as err:
    traceback.print_exc()
    raise SystemExit(1) from err
