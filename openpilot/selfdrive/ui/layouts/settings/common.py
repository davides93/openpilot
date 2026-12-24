import datetime
import re
import subprocess
import threading
from openpilot.common.time_helpers import system_time_valid
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.multilang import tr, trn

UPDATER_PROC = "openpilot.system.updated.updated"
UPDATER_CHECK_SIGNAL = "SIGUSR1"
UPDATER_DOWNLOAD_SIGNAL = "SIGHUP"
PRIORITY_BRANCHES = ("devel-staging", "devel", "nightly", "nightly-dev", "master")


def restart_needed_callback(_=None):
  ui_state.params.put_bool("OnroadCycleRequested", True)


def time_ago(date: datetime.datetime | None) -> str:
  if not date:
    return tr("never")

  if not system_time_valid():
    return date.strftime("%a %b %d %Y")

  now = datetime.datetime.now(datetime.UTC)
  if date.tzinfo is None:
    date = date.replace(tzinfo=datetime.UTC)

  diff_seconds = int((now - date).total_seconds())
  if diff_seconds < 60:
    return tr("now")
  if diff_seconds < 3600:
    m = diff_seconds // 60
    return trn("{} minute ago", "{} minutes ago", m).format(m)
  if diff_seconds < 86400:
    h = diff_seconds // 3600
    return trn("{} hour ago", "{} hours ago", h).format(h)
  if diff_seconds < 604800:
    d = diff_seconds // 86400
    return trn("{} day ago", "{} days ago", d).format(d)
  return date.strftime("%a %b %d %Y")


def format_updater_state(updater_state: str) -> str:
  state_map = {
    "checking...": tr("checking..."),
    "downloading...": tr("downloading..."),
    "finalizing update...": tr("finalizing update..."),
  }
  if updater_state in state_map:
    return state_map[updater_state]
  prefix, sep, suffix = updater_state.rpartition(" ")
  if sep and prefix in state_map and suffix.endswith("%"):
    return f"{state_map[prefix]} {suffix}"
  return updater_state


def signal_updater(sig: str) -> threading.Thread:
  def run():
    subprocess.run(["pkill", f"-{sig}", "-f", UPDATER_PROC], check=False)

  thread = threading.Thread(target=run, daemon=True)
  thread.start()
  return thread


def get_sorted_branches(branches_str: str | None, current_git_branch: str | None = None) -> list[str]:
  branches = [b for b in (branches_str or "").split(",") if b]
  for b in (current_git_branch or "", *PRIORITY_BRANCHES):
    if b in branches:
      branches.remove(b)
      branches.insert(0, b)
  return branches


class SoftwareParamsRefreshGuard:
  def __init__(self):
    self._active = False

  def on_show(self) -> None:
    if not self._active:
      self._active = True
      ui_state.enable_software_params_refresh()
    else:
      ui_state.request_software_params_refresh()

  def on_hide(self) -> None:
    if self._active:
      self._active = False
      ui_state.disable_software_params_refresh()


def classify_update_exception(exception: str | None) -> str | None:
  if not exception:
    return None

  msg = exception.lower()
  if any(s in msg for s in ("ssl", "gnutls", "certificate")) or re.search(r"\btls\b", msg):
    return tr("update failed: SSL error")
  if any(s in msg for s in ("timed out", "timeout")):
    return tr("update failed: timed out")
  if any(s in msg for s in ("returned error: 5", "http 5", "internal server error", "bad gateway",
                            "service unavailable", "remote end hung up", "rpc failed")):
    return tr("update failed: server error")
  if any(s in msg for s in ("could not resolve host", "failed to connect", "network is unreachable",
                            "no route to host", "temporary failure in name resolution",
                            "name or service not known", "connection refused", "connection reset",
                            "unable to access")):
    return tr("update failed: no internet")
  if "no space left" in msg:
    return tr("update failed: no space left")
  return None

