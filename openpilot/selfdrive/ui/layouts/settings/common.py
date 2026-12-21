import datetime
import re
from openpilot.common.time_helpers import system_time_valid
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.multilang import tr, trn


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

