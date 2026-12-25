import ast
import os
from pathlib import Path
import subprocess
import sys

from openpilot.common.basedir import BASEDIR
from openpilot.common.hardware import COMMA_HARDWARE
from openpilot.common.parameterized import parameterized
from openpilot.common.test import OpenpilotTestCase


NATIVE_TESTS = (
  "openpilot/common/tests/test_swaglog",
  "openpilot/selfdrive/pandad/tests/test_pandad_canprotocol",
  "openpilot/tools/cabana/tests/test_cabana",
  "openpilot/tools/jotpluggler/tests/test_logs_cache",
  "openpilot/tools/dbc/tests/test_dbc",
  "openpilot/tools/replay/tests/test_framereader",
  "openpilot/tools/replay/tests/test_logreader",
  "openpilot/tools/replay/tests/test_route",
  "openpilot/tools/replay/tests/test_timeline",
  "openpilot/tools/replay/tests/test_py_tools",
)

EXTERNAL_NATIVE_TESTS = {
  # Executed by openpilot/tools/jotpluggler/test_jotpluggler.py
  "openpilot/tools/jotpluggler/tests/test_browser_filter_cache",
  "openpilot/tools/jotpluggler/tests/test_custom_series_async",
  "openpilot/tools/jotpluggler/tests/test_plot_cache",
  "openpilot/tools/jotpluggler/tests/test_route_load",
}

NON_DARWIN_TESTS = {
  "openpilot/selfdrive/pandad/tests/test_pandad_canprotocol",
}

DESKTOP_ONLY_TESTS = {
  "openpilot/tools/cabana/tests/test_cabana",
  "openpilot/tools/jotpluggler/tests/test_logs_cache",
  "openpilot/tools/dbc/tests/test_dbc",
  "openpilot/tools/replay/tests/test_framereader",
  "openpilot/tools/replay/tests/test_logreader",
  "openpilot/tools/replay/tests/test_route",
  "openpilot/tools/replay/tests/test_timeline",
  "openpilot/tools/replay/tests/test_py_tools",
}


def _discover_scons_native_tests() -> set[str]:
  base = Path(BASEDIR)
  discovered: set[str] = set()
  for sconscript in sorted((base / "openpilot").rglob("SConscript")):
    tree = ast.parse(sconscript.read_text(encoding="utf-8"), filename=str(sconscript))
    for node in ast.walk(tree):
      if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "Program"):
        continue
      target_arg = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "target"), None)
      if isinstance(target_arg, ast.Constant) and isinstance(target_arg.value, str) and target_arg.value.startswith("tests/test_"):
        discovered.add((sconscript.parent / target_arg.value).relative_to(base).as_posix())
  return discovered


class TestNative(OpenpilotTestCase):
  def test_scons_native_tests_registered(self):
    discovered = _discover_scons_native_tests()
    native_tests = set(NATIVE_TESTS)
    self.assertTrue(
      native_tests.isdisjoint(EXTERNAL_NATIVE_TESTS),
      f"native tests listed in both NATIVE_TESTS and EXTERNAL_NATIVE_TESTS: {sorted(native_tests & EXTERNAL_NATIVE_TESTS)}",
    )
    registered = native_tests | EXTERNAL_NATIVE_TESTS
    unregistered = sorted(discovered - registered)
    stale = sorted(registered - discovered)
    self.assertEqual(unregistered, [], f"SCons native test binaries not registered in test_native.py: {unregistered}")
    self.assertEqual(stale, [], f"Registered native test binaries not found in SConscript files: {stale}")

  @parameterized.expand(NATIVE_TESTS)
  def test_native(self, executable):
    if executable in NON_DARWIN_TESTS and sys.platform == "darwin":
      self.skipTest(f"native test is not built on macOS: {executable}")
    if executable in DESKTOP_ONLY_TESTS and COMMA_HARDWARE:
      self.skipTest(f"desktop native test is not built on comma hardware: {executable}")

    path = os.path.join(BASEDIR, executable)
    if not os.path.exists(path):
      if "CI" in os.environ:
        self.fail(f"expected native test binary is missing: {executable}")
      self.skipTest(f"optional native test was not built: {executable}")
    subprocess.run([path], check=True)
