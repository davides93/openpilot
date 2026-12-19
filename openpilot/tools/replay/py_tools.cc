#include "tools/replay/py_tools.h"

#include <cstdio>
#include <cstring>
#include <mutex>
#include <vector>

#include "json11/json11.hpp"
#include "tools/replay/py_process.h"

namespace {

constexpr const char *AUTH_MODULE = "openpilot.tools.lib.auth";
constexpr const char *DOWNLOADER_MODULE = "openpilot.tools.lib.file_downloader";
constexpr const char *MIGRATION_MODULE = "openpilot.selfdrive.test.process_replay.migration";

static std::mutex handler_mutex;
static DownloadProgressHandler progress_handler = nullptr;

void reportProgress(const char *line) {
  uint64_t cur = 0, total = 0;
  if (sscanf(line, "PROGRESS:%llu:%llu", (unsigned long long *)&cur, (unsigned long long *)&total) != 2) return;
  std::lock_guard<std::mutex> lk(handler_mutex);
  if (progress_handler && total > 0) progress_handler(cur, total, true);
}

// Run a Python module, report download progress from PROGRESS lines on stderr,
// and notify the progress handler on failure.
std::string runModuleWithProgress(const std::string &module, const std::vector<std::string> &args, std::atomic<bool> *abort = nullptr) {
  std::string result = PyProcess::runModule(module, args, abort, true, [](const char *line) {
    if (strncmp(line, "PROGRESS:", 9) == 0) {
      reportProgress(line);
    } else {
      fputs(line, stderr);
    }
  });
  if (result.empty()) {
    std::lock_guard<std::mutex> lk(handler_mutex);
    if (progress_handler) progress_handler(0, 0, false);
  }
  return result;
}

}  // namespace

void installDownloadProgressHandler(DownloadProgressHandler handler) {
  std::lock_guard<std::mutex> lk(handler_mutex);
  progress_handler = handler;
}

namespace PyTools {

bool batchFetch(const std::vector<BatchFetchRequest> &requests,
                const BatchFetchCallback &callback,
                std::atomic<bool> *abort,
                int max_workers) {
  if (requests.empty()) return true;

  std::string stdin_data;
  stdin_data.reserve(requests.size() * 160);
  for (const auto &req : requests) {
    json11::Json::object obj = {
      {"seg", req.seg_num},
      {"op", req.op},
      {"path", req.path},
      {"cache", req.use_cache},
    };
    stdin_data += json11::Json(obj).dump();
    stdin_data.push_back('\n');
  }

  const int workers = max_workers > 0 ? max_workers : 8;
  return PyProcess::runModuleStream(
      DOWNLOADER_MODULE, {"worker", "--workers", std::to_string(workers)}, stdin_data,
      [&](const std::string &line) {
        if (line.empty()) return;
        std::string parse_err;
        json11::Json resp = json11::Json::parse(line, parse_err);
        if (!parse_err.empty() || !resp.is_object() || !resp["seg"].is_number()) return;

        BatchFetchResult res;
        res.seg_num = resp["seg"].int_value();
        if (resp["error"].is_string()) {
          res.error = resp["error"].string_value();
        } else {
          res.local_path = resp["path"].string_value();
          res.is_temp = resp["temp"].bool_value();
        }
        if (callback) callback(res);
      },
      abort);
}

std::string download(const std::string &url, bool use_cache, std::atomic<bool> *abort) {
  std::vector<std::string> args = {"download", url};
  if (!use_cache) {
    args.push_back("--no-cache");
  }
  return runModuleWithProgress(DOWNLOADER_MODULE, args, abort);
}

std::string decompress(const std::string &path, std::atomic<bool> *abort) {
  return runModuleWithProgress(DOWNLOADER_MODULE, {"decompress", path}, abort);
}

std::string getRouteFiles(const std::string &route) {
  return runModuleWithProgress(DOWNLOADER_MODULE, {"route-files", route});
}

std::string resolveRouteFiles(const std::string &route, int begin, int end, const std::string &selector) {
  return runModuleWithProgress(DOWNLOADER_MODULE, {"resolve-route-files", route, "--begin", std::to_string(begin),
                                                  "--end", std::to_string(end), "--selector", selector});
}

std::string authenticate(const std::string &provider, std::atomic<bool> *abort) {
  return runModuleWithProgress(AUTH_MODULE, {provider, "--json"}, abort);
}

std::string getDevices() {
  return runModuleWithProgress(DOWNLOADER_MODULE, {"devices"});
}

std::string getDeviceRoutes(const std::string &dongle_id, int64_t start_ms, int64_t end_ms, bool preserved) {
  std::vector<std::string> args = {"device-routes", dongle_id};
  if (preserved) {
    args.push_back("--preserved");
  } else {
    if (start_ms > 0) {
      args.push_back("--start");
      args.push_back(std::to_string(start_ms));
    }
    if (end_ms > 0) {
      args.push_back("--end");
      args.push_back(std::to_string(end_ms));
    }
  }
  return runModuleWithProgress(DOWNLOADER_MODULE, args);
}

std::string migrateLog(const std::string &log_path) {
  return PyProcess::runModule(MIGRATION_MODULE, {log_path, "/dev/stdout"}, nullptr, false);
}

}  // namespace PyTools
