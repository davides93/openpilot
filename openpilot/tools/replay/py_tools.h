#pragma once

#include <atomic>
#include <functional>
#include <string>
#include <vector>

typedef std::function<void(uint64_t cur, uint64_t total, bool success)> DownloadProgressHandler;
void installDownloadProgressHandler(DownloadProgressHandler handler);

namespace PyTools {

struct BatchFetchRequest {
  int seg_num = 0;
  std::string op;    // "download" or "decompress"
  std::string path;  // URL or local file path
  bool use_cache = true;
};

struct BatchFetchResult {
  int seg_num = 0;
  std::string local_path;
  bool is_temp = false;
  std::string error;
};

using BatchFetchCallback = std::function<void(const BatchFetchResult &result)>;

// Fetches/decompresses a batch of files in one persistent Python worker process,
// invoking callback as each item finishes (possibly out of order).
bool batchFetch(const std::vector<BatchFetchRequest> &requests,
                const BatchFetchCallback &callback,
                std::atomic<bool> *abort = nullptr,
                int max_workers = 8);

// Downloads url to local cache, returns local file path. Reports progress via installDownloadProgressHandler.
std::string download(const std::string &url, bool use_cache = true, std::atomic<bool> *abort = nullptr);

// Decompresses a local log file and returns the temporary output path.
std::string decompress(const std::string &path, std::atomic<bool> *abort = nullptr);

// Terminates the shared persistent download/decompress worker if running (restarts lazily on next request).
void shutdownWorker();

// Returns the PID of the shared persistent worker if running, or -1 if not started.
int64_t workerPid();

// Returns JSON string of route files (same format as /v1/route/.../files API)
std::string getRouteFiles(const std::string &route);

// Resolves API/internal files into a JSON manifest keyed by segment number. End is inclusive.
std::string resolveRouteFiles(const std::string &route, int begin, int end, const std::string &selector);

// Browser sign-in; abort closes the local callback server. Returns a JSON status.
std::string authenticate(const std::string &provider, std::atomic<bool> *abort);

// Returns JSON string of user's devices
std::string getDevices();

// Returns JSON string of device routes
std::string getDeviceRoutes(const std::string &dongle_id, int64_t start_ms = 0, int64_t end_ms = 0, bool preserved = false);

// Migrates a log segment through the Python migration CLI. Returns the migrated bytes (empty on failure).
std::string migrateLog(const std::string &log_path);

}  // namespace PyTools
