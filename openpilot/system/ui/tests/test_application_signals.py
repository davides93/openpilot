import signal
import unittest
from unittest.mock import patch

from openpilot.system.ui.lib.application import GuiApplication


class TestGuiApplicationSignalHandlers(unittest.TestCase):
  def test_close_restores_previous_signal_handlers(self):
    prev_sigint = signal.getsignal(signal.SIGINT)
    prev_sigterm = signal.getsignal(signal.SIGTERM)

    def custom_sigterm(sig, frame):
      pass

    signal.signal(signal.SIGTERM, custom_sigterm)
    self.addCleanup(signal.signal, signal.SIGINT, prev_sigint)
    self.addCleanup(signal.signal, signal.SIGTERM, prev_sigterm)

    app = GuiApplication(width=100, height=100)
    with (
      patch("openpilot.system.ui.lib.application.rl.init_window"),
      patch("openpilot.system.ui.lib.application.rl.set_trace_log_level"),
      patch("openpilot.system.ui.lib.application.rl.set_mouse_scale"),
      patch("openpilot.system.ui.lib.application.rl.set_target_fps"),
      patch("openpilot.system.ui.lib.application.rl.is_window_ready", return_value=True),
      patch("openpilot.system.ui.lib.application.rl.close_window"),
      patch.object(app, "_load_fonts"),
      patch.object(app, "_patch_text_functions"),
      patch.object(app, "_patch_scissor_mode"),
    ):
      app.init_window("test-signals")
      assert signal.getsignal(signal.SIGTERM) is not custom_sigterm
      assert signal.getsignal(signal.SIGINT) is not prev_sigint

      app.close()
      assert signal.getsignal(signal.SIGTERM) is custom_sigterm
      assert signal.getsignal(signal.SIGINT) is prev_sigint


if __name__ == "__main__":
  unittest.main()
