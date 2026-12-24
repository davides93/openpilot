#pragma once

#include <unistd.h>
#include <string>

#include "common/hardware/base.h"
#include "common/util.h"

#if __COMMA_HARDWARE__
#include "common/hardware/comma/hardware.h"
#define Hardware HardwareComma
#else
#include "common/hardware/pc/hardware.h"
#define Hardware HardwarePC
#endif

namespace Path {
  inline std::string openpilot_prefix() {
    return util::getenv("OPENPILOT_PREFIX", "");
  }

  inline std::string comma_home() {
    return util::getenv("HOME") + "/.comma" + Path::openpilot_prefix();
  }

  inline std::string log_root() {
    if (const char *env = getenv("LOG_ROOT")) {
      return env;
    }
    return Hardware::PC() ? Path::comma_home() + "/media/0/realdata" : "/data/media/0/realdata";
  }

  inline std::string params() {
    return util::getenv("PARAMS_ROOT", Hardware::PC() ? (Path::comma_home() + "/params") : "/data/params");
  }

  inline std::string swaglog_ipc() {
    return "/tmp/logmessage" + Path::openpilot_prefix();
  }

  inline std::string download_cache_root() {
    if (const char *env = getenv("COMMA_CACHE"); env != nullptr && env[0] != '\0') {
      std::string path(env);
      while (path.size() > 1 && path.back() == '/') {
        path.pop_back();
      }
      return (path == "/" ? "" : path) + "/";
    }
    std::string base;
    if (const char *xdg = getenv("XDG_CACHE_HOME"); xdg != nullptr && xdg[0] == '/') {
      base = std::string(xdg);
      while (base.size() > 1 && base.back() == '/') {
        base.pop_back();
      }
      base += (base == "/" ? "" : "/") + std::string("comma_download_cache");
    } else if (const char *home = getenv("HOME"); home != nullptr && home[0] == '/') {
      base = std::string(home);
      while (base.size() > 1 && base.back() == '/') {
        base.pop_back();
      }
      base += (base == "/" ? "" : "/") + std::string(".cache/comma_download_cache");
    } else {
      const char *tmp = getenv("TMPDIR");
      base = (tmp != nullptr && tmp[0] != '\0') ? std::string(tmp) : "/tmp";
      while (base.size() > 1 && base.back() == '/') {
        base.pop_back();
      }
      base += (base == "/" ? "" : "/") + std::string("comma_download_cache_") + std::to_string(geteuid());
    }
    return base + Path::openpilot_prefix() + "/";
  }
}  // namespace Path
