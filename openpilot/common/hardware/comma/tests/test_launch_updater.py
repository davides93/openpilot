import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.common.parameterized import parameterized

LAUNCHER = Path(BASEDIR) / "launch_chffrplus.sh"
UPDATERS = "openpilot/common/hardware/comma"


class TestLaunchUpdater(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.dir = Path(tmp.name) / "open pilot"
    (self.dir / UPDATERS).mkdir(parents=True)
    for name in ("updater", "updater_networkmanager"):
      (self.dir / UPDATERS / name).touch(mode=0o755)

  def updater(self, version: str) -> str:
    function = re.search(r"^function agnos_updater \{.*?^\}", LAUNCHER.read_text(), re.MULTILINE | re.DOTALL)
    assert function is not None
    script = f'DIR="$1"\n{function.group()}\nagnos_updater "$2"'
    path = subprocess.check_output(["bash", "-euc", script, "bash", str(self.dir), version], text=True).strip()
    return str(Path(path).relative_to(self.dir / UPDATERS))

  @parameterized.expand(["20.8", "20.4", "20", "9.7", "12.8.1"])
  def test_before_networkd(self, version):
    assert self.updater(version) == "updater_networkmanager"

  @parameterized.expand(["21", "21.1", "22", "100.2", "", "dev", "20a.1", "-1"])
  def test_with_networkd_or_unknown(self, version):
    assert self.updater(version) == "updater"

  def test_falls_back_when_missing(self):
    (self.dir / UPDATERS / "updater_networkmanager").unlink()
    assert self.updater("20.8") == "updater"

  def test_both_are_shipped(self):
    for name in ("updater", "updater_networkmanager"):
      path = Path(BASEDIR) / UPDATERS / name
      assert path.stat().st_mode & 0o100, name


if __name__ == "__main__":
  unittest.main()
