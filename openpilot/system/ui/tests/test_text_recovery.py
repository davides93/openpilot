import io
import json
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
import raylib_nb as rl

from openpilot.common import qrcode
from openpilot.common.text_window import TextWindow as SubprocessTextWindow
from openpilot.system.ui import text as text_ui


def _rects_overlap(a: rl.Rectangle, b: rl.Rectangle) -> bool:
  return not (
    a.x + a.width <= b.x
    or b.x + b.width <= a.x
    or a.y + a.height <= b.y
    or b.y + b.height <= a.y
  )


def _rect_inside(inner: rl.Rectangle, outer: rl.Rectangle) -> bool:
  return (
    inner.x >= outer.x
    and inner.y >= outer.y
    and inner.x + inner.width <= outer.x + outer.width + 1e-3
    and inner.y + inner.height <= outer.y + outer.height + 1e-3
  )


class TestSubprocessTextWindow(unittest.TestCase):
  def test_plain_text_mode_is_backward_compatible(self):
    proc = MagicMock()
    proc.stdin = MagicMock()
    with patch("openpilot.common.text_window.subprocess.Popen", return_value=proc) as popen:
      tw = SubprocessTextWindow("plain error text")
      args, kwargs = popen.call_args
      assert args[0] == ["./text.py", "plain error text"]
      assert kwargs["stdin"] == subprocess.PIPE
      proc.stdin.write.assert_not_called()
      tw.close()

  def test_structured_mode_sends_json_over_stdin(self):
    proc = MagicMock()
    stdin_buf = io.BytesIO()
    proc.stdin = stdin_buf
    with patch("openpilot.common.text_window.subprocess.Popen", return_value=proc) as popen:
      tw = SubprocessTextWindow(
        title="openpilot failed to build",
        summary="Build failed.",
        details="scons: error line",
      )
      args, _ = popen.call_args
      assert args[0] == ["./text.py", "--json"]
      tw.close()

    # Check written payload before close
    proc2 = MagicMock()
    written = bytearray()
    proc2.stdin = MagicMock()
    proc2.stdin.write.side_effect = written.extend
    with patch("openpilot.common.text_window.subprocess.Popen", return_value=proc2):
      tw2 = SubprocessTextWindow(
        title="openpilot failed to build",
        summary="Build failed.",
        details="scons: error line",
        support_url="https://flash.comma.ai",
      )
      tw2.close()
    payload = json.loads(written.decode("utf-8"))
    assert payload == {
      "title": "openpilot failed to build",
      "summary": "Build failed.",
      "details": "scons: error line",
      "support_url": "https://flash.comma.ai",
    }

  def test_wait_for_exit_unblocks_on_zero_or_nonzero(self):
    for exit_code in (0, 1):
      proc = MagicMock()
      proc.returncode = exit_code
      with patch("openpilot.common.text_window.subprocess.Popen", return_value=proc):
        tw = SubprocessTextWindow("msg")
        tw.wait_for_exit()
        tw.close()


class TestTextParseArgs(unittest.TestCase):
  def test_parse_plain_text(self):
    parsed = text_ui.parse_args(["simple message"])
    assert parsed["text"] == "simple message"
    assert parsed["title"] is None
    assert parsed["summary"] is None
    assert parsed["details"] is None

  def test_parse_json_stdin(self):
    payload = json.dumps({
      "title": "openpilot failed to start",
      "summary": "Startup error",
      "details": "Traceback (most recent call last):\nRuntimeError: boom",
      "support_url": "https://flash.comma.ai",
    })
    parsed = text_ui.parse_args(["--json"], stdin=io.StringIO(payload))
    assert parsed["title"] == "openpilot failed to start"
    assert parsed["summary"] == "Startup error"
    assert "RuntimeError: boom" in (parsed["details"] or "")
    assert parsed["support_url"] == "https://flash.comma.ai"

  def test_parse_invalid_json_falls_back_to_plain_text(self):
    parsed = text_ui.parse_args(["--json"], stdin=io.StringIO("not valid json"))
    assert parsed["text"] == "not valid json"
    assert parsed["title"] is None

  def test_parse_cli_flags(self):
    parsed = text_ui.parse_args([
      "--title", "Build failed",
      "--summary", "Could not compile",
      "--details", "error: missing header",
    ])
    assert parsed["title"] == "Build failed"
    assert parsed["summary"] == "Could not compile"
    assert parsed["details"] == "error: missing header"


class TestRecoveryStateAndActions(unittest.TestCase):
  def _make_window(self, *, structured: bool = True, big_ui: bool = False):
    with patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=MagicMock()):
      if structured:
        return text_ui.TextWindow(
          title="openpilot failed to build",
          summary="Build failed summary.",
          details="scons: *** [target] Error 1",
          big_ui=big_ui,
        )
      with patch.object(text_ui, "wrap_text", return_value=["plain line"]):
        return text_ui.TextWindow("plain line", big_ui=big_ui)

  def test_plain_text_window_stays_unstructured(self):
    win = self._make_window(structured=False)
    assert not win.structured

  def test_default_view_is_summary_and_toggles_work(self):
    win = self._make_window(structured=True)
    assert win.structured
    assert win.view == text_ui.RecoveryView.SUMMARY

    win._on_details_toggled()
    assert win.view == text_ui.RecoveryView.DETAILS

    win._on_details_toggled()
    assert win.view == text_ui.RecoveryView.SUMMARY

    win._on_help_qr_toggled()
    assert win.view == text_ui.RecoveryView.HELP_QR

    win._on_help_qr_toggled()
    assert win.view == text_ui.RecoveryView.SUMMARY

  def test_big_ui_omits_help_qr_toggle_and_button_render(self):
    win = self._make_window(structured=True, big_ui=True)
    win._on_help_qr_toggled()
    assert win.view == text_ui.RecoveryView.SUMMARY

    screen = rl.Rectangle(0, 0, 2160, 1080)
    with patch.object(win, "_render_summary") as render_summary, \
         patch.object(win._reboot_button, "render") as reboot_render, \
         patch.object(win._uninstall_button, "render") as uninstall_render, \
         patch.object(win._details_button, "render") as details_render, \
         patch.object(win._help_qr_button, "render") as help_qr_render:
      win._render(screen)
      render_summary.assert_called_once()
      reboot_render.assert_called_once()
      uninstall_render.assert_called_once()
      details_render.assert_called_once()
      help_qr_render.assert_not_called()

  def test_mici_renders_all_four_action_buttons(self):
    win = self._make_window(structured=True, big_ui=False)
    screen = rl.Rectangle(0, 0, 536, 240)
    with patch.object(win, "_render_summary") as render_summary, \
         patch.object(win._reboot_button, "render") as reboot_render, \
         patch.object(win._uninstall_button, "render") as uninstall_render, \
         patch.object(win._details_button, "render") as details_render, \
         patch.object(win._help_qr_button, "render") as help_qr_render:
      win._render(screen)
      render_summary.assert_called_once()
      reboot_render.assert_called_once()
      uninstall_render.assert_called_once()
      details_render.assert_called_once()
      help_qr_render.assert_called_once()

  def test_localization_applies_tr_to_recovery_copy_and_keeps_stack_traces(self):
    def fake_tr(s: str) -> str:
      return f"TR:{s}"

    with patch.object(text_ui, "tr", side_effect=fake_tr), \
         patch.object(text_ui, "PC", False), \
         patch("openpilot.system.ui.widgets.label.gui_app.font", return_value=MagicMock()):
      win = text_ui.TextWindow(
        title="openpilot failed to build",
        summary="openpilot could not finish building. Try rebooting, or uninstall and reset the device if this keeps happening.",
        details="Traceback:\nRuntimeError: boom",
        big_ui=True,
      )
      assert win._title == "TR:openpilot failed to build"
      assert win._summary == "TR:openpilot could not finish building. Try rebooting, or uninstall and reset the device if this keeps happening."
      assert win._details_text == "Traceback:\nRuntimeError: boom"
      assert win._reboot_button._label._text == "TR:Reboot"
      assert win._uninstall_button._label._text == "TR:Uninstall / Reset"
      assert win._details_button._label._text == "TR:Details"
      assert win._confirm_cancel_button._label._text == "TR:Cancel"
      assert win._confirm_uninstall_button._label._text == "TR:Confirm Uninstall"

      win._on_details_toggled()
      assert win._details_button._label._text == "TR:Summary"

      drawn_texts: list[str] = []
      layout = text_ui.compute_recovery_layout(rl.Rectangle(0, 0, 2160, 1080), big_ui=True)
      with patch.object(text_ui.gui_app, "font", return_value=MagicMock()), \
           patch.object(text_ui, "_draw_rounded_card"), \
           patch.object(text_ui, "measure_text_cached", return_value=rl.Vector2(100, 40)), \
           patch.object(text_ui, "wrap_text", side_effect=lambda t, *args, **kwargs: [t]), \
           patch.object(text_ui.rl, "begin_scissor_mode"), \
           patch.object(text_ui.rl, "end_scissor_mode"), \
           patch.object(text_ui.rl, "draw_text_ex", side_effect=lambda _f, txt, *_args: drawn_texts.append(txt)), \
           patch.object(win, "_draw_qr"), \
           patch.object(win._scroll_panel, "update", return_value=0.0), \
           patch.object(win._confirm_cancel_button, "render"), \
           patch.object(win._confirm_uninstall_button, "render"):
        win._render_summary(layout.content_rect)
        win._render_details(layout)
        win._render_confirm_uninstall(layout)

      assert "TR:Recovery Help" in drawn_texts
      assert "TR:{} - Technical Details".format("TR:openpilot failed to build") in drawn_texts
      assert "TR:Uninstall & Reset Device?" in drawn_texts

      # Empty details falls back to translated NO_DETAILS_TEXT
      empty_win = text_ui.TextWindow(title="openpilot failed to start", details="   ", big_ui=False)
      assert empty_win._details_text == f"TR:{text_ui.NO_DETAILS_TEXT}"
      assert empty_win._help_qr_button._label._text == "TR:Help QR"
      empty_win._on_help_qr_toggled()
      assert empty_win._help_qr_button._label._text == "TR:Summary"

  def test_uninstall_requires_confirmation_and_cancel_is_safe(self):
    win = self._make_window(structured=True)
    with patch.object(text_ui, "PC", False), \
         patch.object(text_ui, "HARDWARE") as hw, \
         patch.object(text_ui, "gui_app") as app:
      win._on_uninstall_clicked()
      assert win.view == text_ui.RecoveryView.CONFIRM_UNINSTALL
      hw.uninstall.assert_not_called()
      hw.reboot.assert_not_called()
      app.request_close.assert_not_called()

      win._on_confirm_cancel()
      assert win.view == text_ui.RecoveryView.SUMMARY
      hw.uninstall.assert_not_called()
      hw.reboot.assert_not_called()
      app.request_close.assert_not_called()

  def test_confirm_uninstall_on_device_calls_hardware_uninstall(self):
    win = self._make_window(structured=True)
    with patch.object(text_ui, "PC", False), \
         patch.object(text_ui, "HARDWARE") as hw, \
         patch.object(text_ui, "gui_app") as app:
      win._on_uninstall_clicked()
      win._on_confirm_uninstall()
      app.request_close.assert_called_once()
      hw.uninstall.assert_called_once()
      hw.reboot.assert_not_called()

  def test_confirm_uninstall_on_pc_closes_without_hardware_uninstall(self):
    win = self._make_window(structured=True)
    with patch.object(text_ui, "PC", True), \
         patch.object(text_ui, "HARDWARE") as hw, \
         patch.object(text_ui, "gui_app") as app:
      win._on_uninstall_clicked()
      win._on_confirm_uninstall()
      app.request_close.assert_called_once()
      hw.uninstall.assert_not_called()
      hw.reboot.assert_not_called()

  def test_reboot_on_device_vs_exit_on_pc(self):
    win = self._make_window(structured=True)
    with patch.object(text_ui, "PC", False), \
         patch.object(text_ui, "HARDWARE") as hw, \
         patch.object(text_ui, "gui_app") as app:
      win._on_reboot_clicked()
      app.request_close.assert_called_once()
      hw.reboot.assert_called_once()

    with patch.object(text_ui, "PC", True), \
         patch.object(text_ui, "HARDWARE") as hw, \
         patch.object(text_ui, "gui_app") as app:
      win._on_reboot_clicked()
      app.request_close.assert_called_once()
      hw.reboot.assert_not_called()


class TestRecoveryLayoutBounds(unittest.TestCase):
  def test_layout_fits_and_does_not_overlap_on_both_screens(self):
    screens = [
      (True, rl.Rectangle(0, 0, 2160, 1080)),
      (False, rl.Rectangle(0, 0, 536, 240)),
    ]
    for big_ui, screen in screens:
      layout = text_ui.compute_recovery_layout(screen, big_ui=big_ui)

      assert len(layout.action_rects) == (3 if big_ui else 4)
      assert _rect_inside(layout.content_rect, screen)
      assert _rect_inside(layout.details_header_rect, layout.content_rect)
      assert _rect_inside(layout.details_box_rect, layout.content_rect)
      assert not _rects_overlap(layout.details_header_rect, layout.details_box_rect)

      for i, btn in enumerate(layout.action_rects):
        assert btn.width > 0 and btn.height > 0
        assert _rect_inside(btn, screen)
        assert not _rects_overlap(btn, layout.content_rect)
        assert not _rects_overlap(btn, layout.details_box_rect)
        for j in range(i + 1, len(layout.action_rects)):
          assert not _rects_overlap(btn, layout.action_rects[j])

      assert _rect_inside(layout.confirm_card_rect, screen)
      assert _rect_inside(layout.confirm_cancel_rect, layout.confirm_card_rect)
      assert _rect_inside(layout.confirm_ok_rect, layout.confirm_card_rect)
      assert not _rects_overlap(layout.confirm_cancel_rect, layout.confirm_ok_rect)


class TestSupportQRAndImportSafety(unittest.TestCase):
  def test_default_support_url_qr_roundtrip(self):
    url = text_ui.DEFAULT_SUPPORT_URL
    assert url.startswith("https://")
    raw = url.encode("utf-8")
    qr = qrcode._Qr(2, raw)
    decoded = qrcode.decode_matrix(np.array(qr.modules, dtype=bool))
    assert decoded == url

  def test_no_compiled_module_imports(self):
    # Verify text_window and text UI import cleanly even when compiled
    # extensions (libparams_c.so, msgq._ipc) are unavailable, e.g. after a
    # failed scons build.
    code = "\n".join([
      "import sys",
      "BLOCKED = ('openpilot.common.params', 'openpilot.cereal.messaging', 'msgq')",
      "class _BlockCompiled:",
      "  def find_spec(self, fullname, path, target=None):",
      "    if fullname == 'msgq' or fullname.startswith(('openpilot.common.params', 'openpilot.cereal.messaging', 'msgq.')):",
      "      raise OSError(f'simulated missing compiled extension: {fullname}')",
      "    return None",
      "sys.meta_path.insert(0, _BlockCompiled())",
      "import openpilot.common.text_window",
      "import openpilot.system.ui.text",
      "loaded = [m for m in BLOCKED if m in sys.modules]",
      "assert not loaded, f'unexpectedly imported: {loaded}'",
    ])
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"


if __name__ == "__main__":
  unittest.main()
