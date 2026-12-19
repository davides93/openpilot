#!/usr/bin/env python3
import json
import os
import time
import subprocess
from openpilot.common.basedir import BASEDIR


class TextWindow:
  def __init__(self, text: str = "", *, title: str | None = None, summary: str | None = None,
               details: str | None = None, support_url: str | None = None):
    structured = any(v is not None for v in (title, summary, details, support_url))
    cmd = ["./text.py", "--json"] if structured else ["./text.py", text]
    try:
      self.text_proc = subprocess.Popen(cmd,
                                        stdin=subprocess.PIPE,
                                        cwd=os.path.join(BASEDIR, "openpilot/system", "ui"),
                                        close_fds=True)
      if structured and self.text_proc.stdin is not None:
        payload: dict[str, str] = {}
        if title is not None:
          payload["title"] = title
        if summary is not None:
          payload["summary"] = summary
        if details is not None:
          payload["details"] = details
        elif text:
          payload["details"] = text
        if support_url is not None:
          payload["support_url"] = support_url
        try:
          self.text_proc.stdin.write(json.dumps(payload).encode("utf-8"))
          self.text_proc.stdin.flush()
        except OSError:
          pass
        finally:
          try:
            self.text_proc.stdin.close()
          except OSError:
            pass
    except OSError:
      self.text_proc = None

  def get_status(self):
    if self.text_proc is not None:
      self.text_proc.poll()
      return self.text_proc.returncode
    return None

  def __enter__(self):
    return self

  def close(self):
    if self.text_proc is not None:
      self.text_proc.terminate()
      self.text_proc = None

  def wait_for_exit(self):
    if self.text_proc is not None:
      while True:
        if self.get_status() is not None:
          return
        time.sleep(0.1)

  def __del__(self):
    self.close()

  def __exit__(self, exc_type, exc_value, traceback):
    self.close()


if __name__ == "__main__":
  text = """Traceback (most recent call last):
  File "./controlsd.py", line 608, in <module>
    main()
  File "./controlsd.py", line 604, in main
    controlsd_thread(sm, pm, logcan)
  File "./controlsd.py", line 455, in controlsd_thread
    1/0
ZeroDivisionError: division by zero"""
  print(text)

  with TextWindow(text) as s:
    for _ in range(100):
      if s.get_status() == 1:
        print("Got exit button")
        break
      time.sleep(0.1)
  print("gone")
