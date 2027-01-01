import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.common.parameterized import parameterized

LAUNCHER = Path(BASEDIR) / "launch_chffrplus.sh"
UPDATERS = "openpilot/common/hardware/comma"
BEFORE_NETWORKD = "networkmanager/updater"
# like in the real ones, which are one file with several programs (see tools/release/pack.sh)
MULTI_PROGRAM = """#!/usr/bin/env bash
case "${0##*/}" in
  setup|reset|updater) echo "${0##*/} $*" ;;
  *) exit 1 ;;
esac
"""


class TestLaunchUpdater(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.dir = Path(tmp.name) / "open pilot"
    for name in ("updater", BEFORE_NETWORKD):
      path = self.dir / UPDATERS / name
      path.parent.mkdir(parents=True, exist_ok=True)
      path.write_text(MULTI_PROGRAM)
      path.chmod(0o755)

  def updater(self, version: str) -> str:
    function = re.search(r"^function agnos_updater \{.*?^\}", LAUNCHER.read_text(), re.MULTILINE | re.DOTALL)
    assert function is not None
    script = f'DIR="$1"\n{function.group()}\nagnos_updater "$2"'
    path = subprocess.check_output(["bash", "-euc", script, "bash", str(self.dir), version], text=True).strip()
    return str(Path(path).relative_to(self.dir / UPDATERS))

  @parameterized.expand(["20.8", "20.4", "20", "9.7", "12.8.1"])
  def test_before_networkd(self, version):
    assert self.updater(version) == BEFORE_NETWORKD

  @parameterized.expand(["21", "21.1", "22", "100.2", "", "dev", "20a.1", "-1"])
  def test_with_networkd_or_unknown(self, version):
    assert self.updater(version) == "updater"

  def test_falls_back_when_missing(self):
    (self.dir / UPDATERS / BEFORE_NETWORKD).unlink()
    assert self.updater("20.8") == "updater"

  @parameterized.expand(["20.8", "21"])
  def test_starts_the_updater_program(self, version):
    output = subprocess.check_output([self.dir / UPDATERS / self.updater(version), "agnos.py", "agnos.json"], text=True)
    assert output == "updater agnos.py agnos.json\n"

  def test_both_are_shipped(self):
    attributes = (Path(BASEDIR) / ".gitattributes")
    for name in ("updater", BEFORE_NETWORKD):
      path = Path(BASEDIR) / UPDATERS / name
      assert path.stat().st_mode & 0o100, name
      if attributes.exists():  # not in a release, which has the files themselves
        assert f"{UPDATERS}/{name} filter=lfs" in attributes.read_text(), name


if __name__ == "__main__":
  unittest.main()
