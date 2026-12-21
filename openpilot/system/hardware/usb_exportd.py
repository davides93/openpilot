#!/usr/bin/env python3
import signal
import threading

from openpilot.common.hardware import HARDWARE
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.system.hardware.usb_export import (
  USB_EXPORT_STATUS_PARAM,
  USB_EXPORT_STATUS_STARTING,
  UsbExportController,
  UsbMassStorageGadget,
  format_usb_export_error_status,
)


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

  failed = False
  try:
    params.put(USB_EXPORT_STATUS_PARAM, USB_EXPORT_STATUS_STARTING, block=True)
    summary = controller.start()
    cloudlog.info(
      f"usb_exportd started: {summary.segment_count} segments " +
      f"({summary.bookmarked_count} bookmarked, {summary.file_count} files)"
    )
    while not exit_event.is_set():
      if not params.get_bool("UsbExportMode") or not params.get_bool("IsOffroad"):
        break
      exit_event.wait(0.2)
  except Exception as e:
    failed = True
    cloudlog.exception("usb_exportd failed")
    if not controller.error:
      try:
        params.put(USB_EXPORT_STATUS_PARAM, format_usb_export_error_status(str(e)), block=True)
      except Exception:
        cloudlog.exception("failed to write UsbExportStatus error")
  finally:
    controller.stop(clear_status=not failed)
    cloudlog.info("usb_exportd stopped")


if __name__ == "__main__":
  main()
