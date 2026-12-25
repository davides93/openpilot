import os
import platform
import tempfile
from pathlib import Path

from openpilot.common.hardware import PC


def default_download_cache_root() -> str:
  if (xdg_cache_home := os.environ.get("XDG_CACHE_HOME")) and os.path.isabs(xdg_cache_home):
    return os.path.join(xdg_cache_home.rstrip("/") or "/", "comma_download_cache")
  if (home := os.environ.get("HOME")) and os.path.isabs(home):
    return os.path.join(home.rstrip("/") or "/", ".cache", "comma_download_cache")
  return os.path.join(tempfile.gettempdir(), f"comma_download_cache_{os.geteuid()}")


DEFAULT_DOWNLOAD_CACHE_ROOT = default_download_cache_root()

class Paths:
  @staticmethod
  def comma_home() -> str:
    return os.path.join(str(Path.home()), ".comma" + os.environ.get("OPENPILOT_PREFIX", ""))

  @staticmethod
  def log_root() -> str:
    if os.environ.get('LOG_ROOT'):
      return os.environ['LOG_ROOT']
    elif PC:
      return str(Path(Paths.comma_home()) / "media" / "0" / "realdata")
    else:
      return '/data/media/0/realdata/'

  @staticmethod
  def swaglog_root() -> str:
    if PC:
      return os.path.join(Paths.comma_home(), "log")
    else:
      return "/data/log/"

  @staticmethod
  def swaglog_ipc() -> str:
    return "/tmp/logmessage" + os.environ.get("OPENPILOT_PREFIX", "")

  @staticmethod
  def download_cache_root() -> str:
    if comma_cache := os.environ.get('COMMA_CACHE'):
      return comma_cache.rstrip("/") + "/"
    return default_download_cache_root() + os.environ.get("OPENPILOT_PREFIX", "") + "/"

  @staticmethod
  def persist_root() -> str:
    if PC:
      return os.path.join(Paths.comma_home(), "persist")
    else:
      return "/persist/"

  @staticmethod
  def config_root() -> str:
    if PC:
      return Paths.comma_home()
    else:
      return "/tmp/.comma"

  @staticmethod
  def shm_path() -> str:
    if PC and platform.system() == "Darwin":
      return "/tmp"  # This is not really shared memory on macOS, but it's the closest we can get
    return "/dev/shm"
