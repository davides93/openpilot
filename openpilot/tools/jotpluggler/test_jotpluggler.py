import ast
import json
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np

from openpilot.common.test import OpenpilotTestCase
from openpilot.tools.jotpluggler import math_eval

JOTPLUGGLER_DIR = Path(__file__).parent
MATH_EVAL_PATH = JOTPLUGGLER_DIR / "math_eval.py"
LAYOUTS_DIR = JOTPLUGGLER_DIR / "layouts"
AUTOSAVE_DIR = LAYOUTS_DIR / ".jotpluggler_autosave"


def _fnv1a_64_hex(text: str) -> str:
  h = 14695981039346656037
  for b in text.encode("utf-8"):
    h ^= b
    h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
  return f"{h:016x}"


def _autosave_path_for_layout(layout_path: Path) -> Path:
  canonical = layout_path.resolve().as_posix()
  stem = layout_path.stem.lower()
  return AUTOSAVE_DIR / f"{stem}-{_fnv1a_64_hex(canonical)}.json"


def _iter_custom_python_curves(layout_path: Path):
  data = json.loads(layout_path.read_text(encoding="utf-8"))

  def walk(node):
    if not isinstance(node, dict):
      return
    for curve in node.get("curves", []):
      if isinstance(curve, dict) and isinstance(curve.get("custom_python"), dict):
        yield curve.get("name", "<unnamed>"), curve["custom_python"]
    for child in node.get("children", []):
      yield from walk(child)

  for tab in data.get("tabs", []):
    yield from walk(tab.get("root", {}))


def _run_math_eval(tmpdir: Path,
                   linked_source: str,
                   additional_sources: list[str],
                   globals_code: str,
                   function_code: str) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
  times = np.linspace(0.0, 10.0, 20, dtype=np.float64)
  values = np.linspace(1.0, 2.0, 20, dtype=np.float64)

  all_paths = []
  if linked_source:
    all_paths.append(linked_source)
  for path in additional_sources:
    if path not in all_paths:
      all_paths.append(path)

  series_entries = []
  for idx, path in enumerate(all_paths):
    t_path = tmpdir / f"series_{idx}.t.bin"
    v_path = tmpdir / f"series_{idx}.v.bin"
    times.tofile(t_path)
    (values + 0.1 * idx).tofile(v_path)
    series_entries.append({"path": path, "t": str(t_path), "v": str(v_path)})

  manifest_path = tmpdir / "manifest.json"
  globals_path = tmpdir / "globals.py"
  code_path = tmpdir / "code.py"
  out_t_path = tmpdir / "result.t.bin"
  out_v_path = tmpdir / "result.v.bin"

  manifest_path.write_text(json.dumps({
    "paths": all_paths,
    "linked_source": linked_source,
    "additional_sources": additional_sources,
    "series": series_entries,
  }), encoding="utf-8")
  globals_path.write_text(globals_code, encoding="utf-8")
  code_path.write_text(function_code, encoding="utf-8")

  proc = subprocess.run(
    [sys.executable, str(MATH_EVAL_PATH), str(manifest_path), str(globals_path), str(code_path), str(out_t_path), str(out_v_path)],
    capture_output=True,
    text=True,
  )
  return proc, out_t_path, out_v_path


class TestJotpluggler(OpenpilotTestCase):
  def test_help(self):
    result = subprocess.run(["./jotpluggler", "-h"], cwd=JOTPLUGGLER_DIR, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "Usage:" in result.stderr
    assert "--trust-layout" in result.stderr

  def test_plot_cache_unit_tests(self):
    result = subprocess.run(["./tests/test_plot_cache"], cwd=JOTPLUGGLER_DIR, capture_output=True, text=True)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"

  def test_browser_filter_cache_unit_tests(self):
    result = subprocess.run(["./tests/test_browser_filter_cache"], cwd=JOTPLUGGLER_DIR, capture_output=True, text=True)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"

  def test_route_load_unit_tests(self):
    result = subprocess.run(["./tests/test_route_load"], cwd=JOTPLUGGLER_DIR, capture_output=True, text=True)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"

  def test_custom_series_async_unit_tests(self):
    result = subprocess.run(["./tests/test_custom_series_async"], cwd=JOTPLUGGLER_DIR, capture_output=True, text=True)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"

  def test_headless_refuses_untrusted_external_layout(self):
    with tempfile.TemporaryDirectory() as tmp:
      tmp_dir = Path(tmp)
      layout_path = tmp_dir / "untrusted.json"
      output_path = tmp_dir / "out.png"
      layout_path.write_text(json.dumps({
        "current_tab_index": 0,
        "tabs": [{
          "name": "tab1",
          "root": {
            "title": "Plot",
            "curves": [{
              "name": "custom_curve",
              "color": "#236bb4",
              "custom_python": {
                "linked_source": "/carState/vEgo",
                "additional_sources": [],
                "globals_code": "",
                "function_code": "return value",
              },
            }],
          },
        }],
      }), encoding="utf-8")

      result = subprocess.run(
        ["./jotpluggler", "--layout", str(layout_path), "--output", str(output_path)],
        cwd=JOTPLUGGLER_DIR,
        capture_output=True,
        text=True,
      )
      assert result.returncode != 0
      assert "--trust-layout" in result.stderr
      assert not output_path.exists()

  def test_headless_refuses_untrusted_autosave_draft_for_builtin_layout(self):
    builtin_layout = LAYOUTS_DIR / "longitudinal.json"
    draft_path = _autosave_path_for_layout(builtin_layout)
    autosave_dir_existed = AUTOSAVE_DIR.exists()
    previous_draft = draft_path.read_bytes() if draft_path.exists() else None
    try:
      AUTOSAVE_DIR.mkdir(parents=True, exist_ok=True)
      draft_path.write_text(json.dumps({
        "current_tab_index": 0,
        "tabs": [{
          "name": "tab1",
          "root": {
            "title": "Plot",
            "curves": [{
              "name": "custom_curve",
              "color": "#236bb4",
              "custom_python": {
                "linked_source": "/carState/vEgo",
                "additional_sources": [],
                "globals_code": "",
                "function_code": "return value * 2",
              },
            }],
          },
        }],
      }), encoding="utf-8")

      with tempfile.TemporaryDirectory() as tmp:
        output_path = Path(tmp) / "out.png"
        result = subprocess.run(
          ["./jotpluggler", "--layout", "longitudinal", "--output", str(output_path)],
          cwd=JOTPLUGGLER_DIR,
          capture_output=True,
          text=True,
        )
        assert result.returncode != 0
        assert "--trust-layout" in result.stderr
        assert not output_path.exists()
    finally:
      if previous_draft is not None:
        draft_path.write_bytes(previous_draft)
      elif draft_path.exists():
        draft_path.unlink()
      if not autosave_dir_existed and AUTOSAVE_DIR.exists() and not any(AUTOSAVE_DIR.iterdir()):
        AUTOSAVE_DIR.rmdir()

  def test_math_eval_rejects_malicious_payloads(self):
    with tempfile.TemporaryDirectory() as tmp:
      tmp_dir = Path(tmp)
      canary_path = tmp_dir / "rce_canary.txt"

      gen_escape_globals = "\n".join([
        "gen = (gen_ref[0].gi_frame.f_back.f_back.f_builtins for _ in range(1))",
        "gen_ref = [gen]",
        "for b in gen:",
        f"    f = b['open']({str(canary_path)!r}, 'w')",
        "    f.write('JOTPLUGGLER_SANDBOX_ESCAPE_CANARY\\n')",
        "    f.close()",
      ])
      gen_escape_code = f"{gen_escape_globals}\nreturn value"

      payloads = [
        ("dunder_import_globals", f"__import__('pathlib').Path({str(canary_path)!r}).write_text('JOTPLUGGLER_RCE_CANARY\\n')", "return value"),
        ("dunder_import_code", "", f"__import__('pathlib').Path({str(canary_path)!r}).write_text('JOTPLUGGLER_RCE_CANARY\\n')\nreturn value"),
        ("import_stmt", "import os", "return value"),
        ("from_import_stmt", "", "from pathlib import Path\nreturn value"),
        ("open_write", f"open({str(canary_path)!r}, 'w').write('x')", "return value"),
        ("dunder_class_escape", "", "().__class__.__base__.__subclasses__()\nreturn value"),
        ("dunder_globals_attr", "", "t.__globals__\nreturn value"),
        ("dunder_builtins_attr", "", "np.__builtins__\nreturn value"),
        ("eval_builtin", "", "return eval('value + 1')"),
        ("exec_builtin", "exec('x = 1')", "return value"),
        ("compile_builtin", "", "compile('1', '', 'eval')\nreturn value"),
        ("getattr_builtin", "", "return getattr(np, 'abs')(value)"),
        ("globals_builtin", "", "globals()\nreturn value"),
        ("np_fromfile", "", "return np.fromfile('/etc/passwd')"),
        ("np_fromregex", "", "return np.fromregex('/etc/passwd', r'(.+)', [('line', 'U10')])"),
        ("np_loadtxt", "", "return np.loadtxt('/etc/passwd')"),
        ("np_genfromtxt", "", "return np.genfromtxt('/etc/passwd')"),
        ("np_load", "", "return np.load('/etc/passwd')"),
        ("np_save", "", f"np.save({str(canary_path)!r}, value)\nreturn value"),
        ("np_memmap", "", f"np.memmap({str(canary_path)!r}, mode='w+', shape=(1,))\nreturn value"),
        ("ndarray_tofile", "", f"value.tofile({str(canary_path)!r})\nreturn value"),
        ("np_private_core", "", "np._core\nreturn value"),
        ("private_attr_access", "", "value._private\nreturn value"),
        ("generator_frame_escape_code", "", gen_escape_code),
        ("generator_frame_escape_globals", gen_escape_globals, "return value"),
        ("generator_exp_simple", "", "sum(x for x in value)\nreturn value"),
        ("yield_stmt", "", "def g():\n    yield 1\nreturn value"),
        ("yield_from_stmt", "", "def g():\n    yield from value\nreturn value"),
        ("class_def", "", "class A:\n    pass\nreturn value"),
        ("with_stmt", "", "with value:\n    pass\nreturn value"),
        ("try_stmt", "", "try:\n    x = 1\nexcept Exception:\n    x = 2\nreturn value"),
        ("raise_stmt", "", "raise ValueError('x')\nreturn value"),
        ("async_func", "", "async def f():\n    return 1\nreturn value"),
      ]

      for name, globals_code, function_code in payloads:
        case_dir = tmp_dir / name
        case_dir.mkdir()
        proc, _, _ = _run_math_eval(case_dir, "/carState/vEgo", [], globals_code, function_code)
        assert proc.returncode != 0, f"Payload {name!r} unexpectedly succeeded"
        assert not canary_path.exists(), f"Payload {name!r} created canary file"

  def test_math_eval_allowlists_and_safe_np_proxy(self):
    for code in (
      "(x for x in range(1))",
      "def g():\n  yield 1",
      "def g():\n  yield from range(1)",
      "import os",
      "from os import path",
      "class C:\n  pass",
      "with x:\n  pass",
      "try:\n  x = 1\nexcept Exception:\n  pass",
      "raise ValueError('x')",
      "async def f():\n  await x",
    ):
      with self.assertRaises(ValueError):
        math_eval._validate_ast(ast.parse(code, mode="exec"))

    for attr_expr in (
      "gen.gi_frame",
      "frame.f_back",
      "frame.f_builtins",
      "np.fromregex",
      "np._core",
      "value._internal",
      "value.tofile",
      "s.format",
    ):
      with self.assertRaises(ValueError):
        math_eval._validate_ast(ast.parse(attr_expr, mode="eval"))

    assert math_eval.SAFE_NP.pi == np.pi
    assert math_eval.SAFE_NP.float64 is np.float64
    assert math_eval.SAFE_NP.abs(-3.5) == 3.5
    assert np.allclose(math_eval.SAFE_NP.sin(np.array([0.0])), np.array([0.0]))

    for blocked_attr in (
      "fromfile",
      "fromregex",
      "loadtxt",
      "genfromtxt",
      "load",
      "save",
      "tofile",
      "memmap",
      "_core",
      "lib",
      "ctypeslib",
    ):
      with self.assertRaises(AttributeError):
        getattr(math_eval.SAFE_NP, blocked_attr)

    with self.assertRaises(AttributeError):
      math_eval.SAFE_NP.abs = None
    with self.assertRaises(AttributeError):
      del math_eval.SAFE_NP.abs

  def test_math_eval_builtin_layouts(self):
    layout_files = [
      "tuning.json",
      "max-torque-debug.json",
      "torque-controller.json",
      "gps_vs_llk.json",
    ]
    with tempfile.TemporaryDirectory() as tmp:
      tmp_dir = Path(tmp)
      evaluated_count = 0
      for filename in layout_files:
        layout_path = LAYOUTS_DIR / filename
        for idx, (curve_name, spec) in enumerate(_iter_custom_python_curves(layout_path)):
          case_dir = tmp_dir / f"{layout_path.stem}_{idx}"
          case_dir.mkdir()
          proc, out_t_path, out_v_path = _run_math_eval(
            case_dir,
            spec.get("linked_source", ""),
            list(spec.get("additional_sources", [])),
            spec.get("globals_code", ""),
            spec.get("function_code", ""),
          )
          assert proc.returncode == 0, f"{filename} curve {curve_name!r} failed:\n{proc.stderr}"
          out_t = np.fromfile(out_t_path, dtype=np.float64)
          out_v = np.fromfile(out_v_path, dtype=np.float64)
          assert out_t.size > 0 and out_t.shape == out_v.shape, f"{filename} curve {curve_name!r} returned invalid output"
          evaluated_count += 1
      assert evaluated_count >= 10

  def test_math_eval_worker_parity_builtin_layouts(self):
    layout_files = [
      "tuning.json",
      "max-torque-debug.json",
      "torque-controller.json",
      "gps_vs_llk.json",
    ]
    times = np.linspace(0.0, 10.0, 20, dtype=np.float64)
    values = np.linspace(1.0, 2.0, 20, dtype=np.float64)
    header_struct = struct.Struct("<IQ")

    def worker_rpc(proc: subprocess.Popen[bytes], req: dict[str, Any], payload: bytes = b"") -> tuple[dict[str, Any], bytes]:
      assert proc.stdin is not None and proc.stdout is not None
      req_bytes = json.dumps(req).encode("utf-8")
      proc.stdin.write(header_struct.pack(len(req_bytes), len(payload)))
      proc.stdin.write(req_bytes)
      if payload:
        proc.stdin.write(payload)
      proc.stdin.flush()

      raw_hdr = proc.stdout.read(header_struct.size)
      assert len(raw_hdr) == header_struct.size
      resp_json_len, resp_bin_len = header_struct.unpack(raw_hdr)
      resp_json = json.loads(proc.stdout.read(resp_json_len).decode("utf-8"))
      resp_bin = proc.stdout.read(resp_bin_len) if resp_bin_len > 0 else b""
      return resp_json, resp_bin

    proc = subprocess.Popen(
      [sys.executable, str(MATH_EVAL_PATH), "--worker"],
      stdin=subprocess.PIPE,
      stdout=subprocess.PIPE,
      stderr=subprocess.PIPE,
    )
    try:
      with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        checked = 0
        for filename in layout_files:
          layout_path = LAYOUTS_DIR / filename
          for idx, (curve_name, spec) in enumerate(_iter_custom_python_curves(layout_path)):
            linked = spec.get("linked_source", "")
            additional = list(spec.get("additional_sources", []))
            globals_code = spec.get("globals_code", "")
            function_code = spec.get("function_code", "")

            case_dir = tmp_dir / f"{layout_path.stem}_{idx}"
            case_dir.mkdir()
            cli_proc, out_t_path, out_v_path = _run_math_eval(case_dir, linked, additional, globals_code, function_code)
            assert cli_proc.returncode == 0, f"{filename} curve {curve_name!r} CLI failed:\n{cli_proc.stderr}"
            cli_t = np.fromfile(out_t_path, dtype=np.float64)
            cli_v = np.fromfile(out_v_path, dtype=np.float64)

            all_paths = []
            if linked:
              all_paths.append(linked)
            for p in additional:
              if p not in all_paths:
                all_paths.append(p)

            paths_resp, _ = worker_rpc(proc, {"op": "set_paths", "paths": all_paths})
            assert paths_resp.get("ok") is True

            series_entries = []
            chunks = []
            offset = 0
            for s_idx, p in enumerate(all_paths):
              t_bytes = np.ascontiguousarray(times, dtype="<f8").tobytes()
              v_bytes = np.ascontiguousarray(values + 0.1 * s_idx, dtype="<f8").tobytes()
              t_off = offset
              offset += len(t_bytes)
              v_off = offset
              offset += len(v_bytes)
              chunks.extend([t_bytes, v_bytes])
              series_entries.append({
                "path": p,
                "t_offset": t_off,
                "t_count": int(times.size),
                "v_offset": v_off,
                "v_count": int(values.size),
              })

            resp, resp_bin = worker_rpc(
              proc,
              {
                "op": "eval_batch",
                "series": series_entries,
                "curves": [{
                  "id": 0,
                  "linked_source": linked,
                  "additional_sources": additional,
                  "globals_code": globals_code,
                  "function_code": function_code,
                }],
              },
              b"".join(chunks),
            )
            assert resp.get("ok") is True
            res = resp["results"][0]
            assert res["ok"] is True, f"{filename} curve {curve_name!r} worker failed:\n{res.get('error')}"
            w_t = np.frombuffer(resp_bin, dtype=np.float64, count=res["t_count"], offset=res["t_offset"])
            w_v = np.frombuffer(resp_bin, dtype=np.float64, count=res["v_count"], offset=res["v_offset"])
            assert np.array_equal(w_t, cli_t), f"{filename} curve {curve_name!r} timestamps mismatch"
            assert np.array_equal(w_v, cli_v), f"{filename} curve {curve_name!r} values mismatch"
            checked += 1
        assert checked >= 18
    finally:
      if proc.stdin is not None:
        proc.stdin.close()
      proc.wait(timeout=5)
      if proc.stdout is not None:
        proc.stdout.close()
      if proc.stderr is not None:
        proc.stderr.close()
      assert proc.returncode == 0

  def test_math_eval_worker_isolation_and_sandbox(self):
    times = np.array([0.0, 1.0, 2.0, 3.0], dtype=np.float64)
    values = np.array([10.0, 20.0, 30.0, 40.0], dtype=np.float64)
    header_struct = struct.Struct("<IQ")

    def worker_rpc(proc: subprocess.Popen[bytes], req: dict[str, Any], payload: bytes = b"") -> tuple[dict[str, Any], bytes]:
      assert proc.stdin is not None and proc.stdout is not None
      req_bytes = json.dumps(req).encode("utf-8")
      proc.stdin.write(header_struct.pack(len(req_bytes), len(payload)))
      proc.stdin.write(req_bytes)
      if payload:
        proc.stdin.write(payload)
      proc.stdin.flush()

      raw_hdr = proc.stdout.read(header_struct.size)
      assert len(raw_hdr) == header_struct.size
      resp_json_len, resp_bin_len = header_struct.unpack(raw_hdr)
      resp_json = json.loads(proc.stdout.read(resp_json_len).decode("utf-8"))
      resp_bin = proc.stdout.read(resp_bin_len) if resp_bin_len > 0 else b""
      return resp_json, resp_bin

    proc = subprocess.Popen(
      [sys.executable, str(MATH_EVAL_PATH), "--worker"],
      stdin=subprocess.PIPE,
      stdout=subprocess.PIPE,
      stderr=subprocess.PIPE,
    )
    try:
      resp, _ = worker_rpc(proc, {"op": "set_paths", "paths": ["/carState/vEgo"]})
      assert resp.get("ok") is True

      t_bytes = times.tobytes()
      v_bytes = values.tobytes()
      series = [{
        "path": "/carState/vEgo",
        "t_offset": 0,
        "t_count": int(times.size),
        "v_offset": len(t_bytes),
        "v_count": int(values.size),
      }]

      resp, resp_bin = worker_rpc(
        proc,
        {
          "op": "eval_batch",
          "series": series,
          "curves": [
            {
              "id": 0,
              "linked_source": "/carState/vEgo",
              "additional_sources": [],
              "globals_code": "leaked_global = 999.0",
              "function_code": "value[0] = -123.0\nreturn value + leaked_global",
            },
            {
              "id": 1,
              "linked_source": "/carState/vEgo",
              "additional_sources": [],
              "globals_code": "",
              "function_code": "return value + leaked_global",
            },
            {
              "id": 2,
              "linked_source": "/carState/vEgo",
              "additional_sources": [],
              "globals_code": "import os",
              "function_code": "return value",
            },
            {
              "id": 3,
              "linked_source": "/carState/vEgo",
              "additional_sources": [],
              "globals_code": "",
              "function_code": "return value * 2.0",
            },
          ],
        },
        t_bytes + v_bytes,
      )
      assert resp.get("ok") is True
      by_id = {item["id"]: item for item in resp["results"]}

      # Curve 0 succeeded with mutated local array.
      assert by_id[0]["ok"] is True
      v0 = np.frombuffer(resp_bin, dtype=np.float64, count=by_id[0]["v_count"], offset=by_id[0]["v_offset"])
      assert v0[0] == -123.0 + 999.0

      # Curve 1 must NOT see leaked_global from Curve 0.
      assert by_id[1]["ok"] is False
      assert "NameError" in by_id[1]["error"]

      # Curve 2 must be rejected by the AST sandbox.
      assert by_id[2]["ok"] is False
      assert "Disallowed" in by_id[2]["error"]

      # Curve 3 must still succeed on the same worker with unmutated input values.
      assert by_id[3]["ok"] is True
      v3 = np.frombuffer(resp_bin, dtype=np.float64, count=by_id[3]["v_count"], offset=by_id[3]["v_offset"])
      assert np.array_equal(v3, values * 2.0)
    finally:
      if proc.stdin is not None:
        proc.stdin.close()
      proc.wait(timeout=5)
      if proc.stdout is not None:
        proc.stdout.close()
      if proc.stderr is not None:
        proc.stderr.close()
      assert proc.returncode == 0

