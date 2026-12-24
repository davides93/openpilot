import os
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
  "openpilot/tools/replay/tests/test_route",
)

NON_DARWIN_TESTS = {
  "openpilot/selfdrive/pandad/tests/test_pandad_canprotocol",
}

DESKTOP_ONLY_TESTS = {
  "openpilot/tools/cabana/tests/test_cabana",
  "openpilot/tools/jotpluggler/tests/test_logs_cache",
  "openpilot/tools/dbc/tests/test_dbc",
  "openpilot/tools/replay/tests/test_framereader",
  "openpilot/tools/replay/tests/test_route",
}


class TestNative(OpenpilotTestCase):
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
