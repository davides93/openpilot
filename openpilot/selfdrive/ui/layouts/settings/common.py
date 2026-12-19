import re
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.multilang import tr


def restart_needed_callback(_=None):
  ui_state.params.put_bool("OnroadCycleRequested", True)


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

