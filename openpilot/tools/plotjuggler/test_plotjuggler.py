import glob
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

from openpilot.common.test import OpenpilotTestCase
from openpilot.common.basedir import BASEDIR
from openpilot.common.timeout import Timeout
from openpilot.tools.plotjuggler import juggle
from openpilot.tools.plotjuggler.juggle import DEMO_ROUTE, install

PJ_DIR = os.path.join(BASEDIR, "openpilot/tools/plotjuggler")

class TestPlotJuggler(OpenpilotTestCase):
  SHARED_DOWNLOAD_CACHE = True  # reuse the demo route across runs; this tests PlotJuggler, not downloading

  @unittest.skipIf(not shutil.which('qmake'), "Qt not installed")
  def test_demo(self):
    install()

    pj = os.path.join(PJ_DIR, "juggle.py")
    with subprocess.Popen(f'QT_QPA_PLATFORM=offscreen {pj} "{DEMO_ROUTE}/:2"',
                           stderr=subprocess.PIPE, shell=True, start_new_session=True) as p:
      # Wait for "Done reading Rlog data" signal from the plugin
      assert p.stderr is not None
      output = "\n"
      with Timeout(180, error_msg=output):
        while output.splitlines()[-1] != "Done reading Rlog data":
          output += p.stderr.readline().decode("utf-8")

      # ensure plotjuggler didn't crash after exiting the plugin
      time.sleep(2)
      assert p.poll() is None
      os.killpg(os.getpgid(p.pid), signal.SIGTERM)

      assert "Raw file read failed" not in output

  def test_start_juggler_uses_argv_list_without_shell(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      canary = os.path.join(tmpdir, "canary")
      fn = os.path.join(tmpdir, f"log file $(touch {canary}).rlog")
      layout = os.path.join(tmpdir, f"layout '$(touch {canary})'.xml")
      route = f"demo/route $(touch {canary})"
      car_platform = f"CAR $(touch {canary})"

      with mock.patch.object(juggle.subprocess, "call") as mock_call:
        juggle.start_juggler(fn=fn, layout=layout, route_or_segment_name=route, platform=car_platform)

      mock_call.assert_called_once()
      cmd = mock_call.call_args.args[0]
      kwargs = mock_call.call_args.kwargs
      assert isinstance(cmd, list)
      assert cmd == [
        juggle.PLOTJUGGLER_BIN,
        "--buffer_size", str(juggle.MAX_STREAMING_BUFFER_SIZE),
        "--plugin_folders", juggle.INSTALL_DIR,
        "-d", os.path.abspath(fn),
        "-l", os.path.abspath(layout),
        "--window_title", f"{route} ({car_platform})",
      ]
      assert not kwargs.get("shell", False)
      assert kwargs["cwd"] == juggle.juggle_dir
      assert "BASEDIR" in kwargs["env"]
      assert not os.path.exists(canary)

      with mock.patch.object(juggle.subprocess, "call") as mock_call:
        juggle.start_juggler()

      cmd = mock_call.call_args.args[0]
      assert cmd == [
        juggle.PLOTJUGGLER_BIN,
        "--buffer_size", str(juggle.MAX_STREAMING_BUFFER_SIZE),
        "--plugin_folders", juggle.INSTALL_DIR,
      ]
      assert not mock_call.call_args.kwargs.get("shell", False)

      with mock.patch.object(juggle.subprocess, "call") as mock_call:
        juggle.start_juggler(route_or_segment_name=route, platform=None)

      cmd = mock_call.call_args.args[0]
      assert cmd[-2:] == ["--window_title", route]

  def test_juggle_route_no_shell_injection(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      canary = os.path.join(tmpdir, "canary")
      argv_dump = os.path.join(tmpdir, "argv.json")
      fake_bin = os.path.join(tmpdir, "plotjuggler")
      with open(fake_bin, "w") as f:
        f.write("\n".join([
          f"#!{sys.executable}",
          "import json, sys",
          f"with open({argv_dump!r}, 'w') as out:",
          "  json.dump(sys.argv[1:], out)",
        ]) + "\n")
      os.chmod(fake_bin, 0o755)

      payload_fingerprint = f"$(touch {canary})"
      payload_route = f"demo/route $(touch {canary})"
      payload_layout = os.path.join(tmpdir, f"layout $(touch {canary}).xml")

      fake_lr = mock.MagicMock()
      fake_lr.run_across_segments.return_value = []
      fake_lr.first.return_value = types.SimpleNamespace(carFingerprint=payload_fingerprint)

      with (
        mock.patch.object(juggle, "PLOTJUGGLER_BIN", fake_bin),
        mock.patch.object(juggle, "LogReader", return_value=fake_lr),
        mock.patch.object(juggle, "save_log"),
        mock.patch.object(juggle, "generate_dbc_dict", return_value={}),
        mock.patch.object(juggle.subprocess, "call", wraps=subprocess.call) as wrapped_call,
      ):
        juggle.juggle_route(payload_route, can=False, layout=payload_layout, dbc=None, should_migrate=False)

      assert not os.path.exists(canary)
      wrapped_call.assert_called_once()
      cmd = wrapped_call.call_args.args[0]
      assert isinstance(cmd, list)
      assert not wrapped_call.call_args.kwargs.get("shell", False)

      with open(argv_dump) as f:
        received_argv = json.load(f)

      assert received_argv == cmd[1:]
      assert "-l" in received_argv
      assert received_argv[received_argv.index("-l") + 1] == os.path.abspath(payload_layout)
      assert "--window_title" in received_argv
      assert received_argv[received_argv.index("--window_title") + 1] == f"{payload_route} ({payload_fingerprint})"

  # TODO: also test that layouts successfully load
  def test_layouts(self, subtests):
    bad_strings = (
      # if a previously loaded file is defined,
      # PJ will throw a warning when loading the layout
      "fileInfo",
      "previouslyLoaded_Datafiles",
    )
    for fn in glob.glob(os.path.join(PJ_DIR, "layouts/*")):
      name = os.path.basename(fn)
      with subtests.test(layout=name):
        with open(fn) as f:
          layout = f.read()
          violations = [s for s in bad_strings if s in layout]
          assert len(violations) == 0, f"These should be stripped out of the layout: {str(violations)}"
