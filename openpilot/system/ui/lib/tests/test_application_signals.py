import signal
import unittest
from unittest.mock import patch

from openpilot.system.ui.lib.application import GuiApplication


class TestGuiApplicationSignalHandlers(unittest.TestCase):
  def test_close_restores_signal_handlers(self):
    orig_sigint = signal.getsignal(signal.SIGINT)
    orig_sigterm = signal.getsignal(signal.SIGTERM)
    app = GuiApplication(width=536, height=240)

    try:
      with (
        patch("openpilot.system.ui.lib.application.rl.init_window"),
        patch("openpilot.system.ui.lib.application.rl.set_trace_log_level"),
        patch("openpilot.system.ui.lib.application.rl.set_target_fps"),
        patch("openpilot.system.ui.lib.application.rl.set_config_flags"),
        patch("openpilot.system.ui.lib.application.rl.set_mouse_scale"),
        patch("openpilot.system.ui.lib.application.rl.is_window_ready", return_value=True),
        patch("openpilot.system.ui.lib.application.rl.close_window"),
        patch.object(app, "_load_fonts"),
        patch.object(app, "_patch_text_functions"),
        patch.object(app, "_patch_scissor_mode"),
        patch.object(app._mouse, "start"),
        patch.object(app._mouse, "stop"),
      ):
        app.init_window("test")
        assert signal.getsignal(signal.SIGINT) is not orig_sigint
        assert signal.getsignal(signal.SIGTERM) is not orig_sigterm

        app.close()
        assert signal.getsignal(signal.SIGINT) is orig_sigint
        assert signal.getsignal(signal.SIGTERM) is orig_sigterm
    finally:
      signal.signal(signal.SIGINT, orig_sigint)
      signal.signal(signal.SIGTERM, orig_sigterm)


if __name__ == "__main__":
  unittest.main()
