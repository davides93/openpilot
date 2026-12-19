#!/usr/bin/env python3
import signal
import threading

from openpilot.common.hardware import HARDWARE
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.system.hardware.usb_export import UsbExportController, UsbMassStorageGadget


def main() -> None:
  params = Params()
  exit_event = threading.Event()

  def _handle_signal(_signum, _frame):
    exit_event.set()

  signal.signal(signal.SIGINT, _handle_signal)
  signal.signal(signal.SIGTERM, _handle_signal)

  serial = params.get("HardwareSerial") or HARDWARE.get_serial() or "openpilot"
  controller = UsbExportController(
    params=params,
    log_root=Paths.log_root(),
    gadget=UsbMassStorageGadget(serial_number=serial),
  )

  try:
    summary = controller.start()
    cloudlog.info(
      f"usb_exportd started: {summary.segment_count} segments " +
      f"({summary.bookmarked_count} bookmarked, {summary.file_count} files)"
    )
    while not exit_event.is_set():
      if not params.get_bool("UsbExportMode") or not params.get_bool("IsOffroad"):
        break
      exit_event.wait(0.2)
  except Exception:
    cloudlog.exception("usb_exportd failed")
  finally:
    controller.stop()
    cloudlog.info("usb_exportd stopped")


if __name__ == "__main__":
  main()
