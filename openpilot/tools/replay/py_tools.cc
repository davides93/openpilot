#include "tools/replay/py_tools.h"

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <mutex>
#include <thread>
#include <unistd.h>
#include <unordered_map>
#include <utility>
#include <vector>

#include "json11/json11.hpp"
#include "tools/replay/py_process.h"

namespace {

constexpr const char *AUTH_MODULE = "openpilot.tools.lib.auth";
constexpr const char *DOWNLOADER_MODULE = "openpilot.tools.lib.file_downloader";
constexpr const char *MIGRATION_MODULE = "openpilot.selfdrive.test.process_replay.migration";

static std::mutex handler_mutex;
static DownloadProgressHandler progress_handler = nullptr;

bool hasProgressHandler() {
  std::lock_guard<std::mutex> lk(handler_mutex);
  return static_cast<bool>(progress_handler);
}

void notifyProgress(uint64_t cur, uint64_t total, bool success) {
  DownloadProgressHandler handler;
  {
    std::lock_guard<std::mutex> lk(handler_mutex);
    handler = progress_handler;
  }
  if (handler && (!success || total > 0)) {
    handler(cur, total, success);
  }
}

void reportProgress(const char *line) {
  uint64_t cur = 0, total = 0;
  if (sscanf(line, "PROGRESS:%llu:%llu", (unsigned long long *)&cur, (unsigned long long *)&total) != 2) return;
  notifyProgress(cur, total, true);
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
    notifyProgress(0, 0, false);
  }
  return result;
}

std::string currentWorkerEnvKey() {
  const char *cache = std::getenv("COMMA_CACHE");
  const char *prefix = std::getenv("OPENPILOT_PREFIX");
  std::string key;
  if (cache) key += cache;
  key.push_back('\0');
  if (prefix) key += prefix;
  return key;
}

class WorkerClient {
public:
  ~WorkerClient() {
    shutdown(true);
  }

  std::string request(const std::string &op, const std::string &path, bool use_cache,
                      bool want_progress, std::atomic<bool> *abort) {
    if (abort && *abort) return {};

    for (int attempt = 0; attempt < 2; ++attempt) {
      const std::string env_key = currentWorkerEnvKey();
      uint64_t req_id = 0;
      uint64_t gen = 0;
      auto pending = std::make_shared<PendingRequest>();

      if (!registerRequest(env_key, pending, req_id, gen)) {
        return {};
      }

      json11::Json::object obj = {
        {"id", static_cast<double>(req_id)},
        {"op", op},
        {"path", path},
        {"cache", use_cache},
      };
      if (want_progress) {
        obj["progress"] = true;
      }
      std::string line = json11::Json(obj).dump();
      line.push_back('\n');

      if (!writeLine(line, gen)) {
        erasePending(req_id);
        markGenerationDead(gen);
        if (attempt == 0 && !(abort && *abort)) {
          continue;
        }
        return {};
      }

      std::unique_lock<std::mutex> lk(pending->mu);
      if (abort) {
        while (!pending->done) {
          if (*abort) {
            lk.unlock();
            cancelRequest(req_id, gen, pending);
            return {};
          }
          pending->cv.wait_for(lk, std::chrono::milliseconds(20));
        }
      } else {
        pending->cv.wait(lk, [&] { return pending->done; });
      }

      if ((abort && *abort) || !pending->error.empty() || pending->local_path.empty()) {
        if (pending->is_temp && !pending->local_path.empty()) {
          unlink(pending->local_path.c_str());
          pending->local_path.clear();
        }
        return {};
      }
      return pending->local_path;
    }
    return {};
  }

  void shutdown(bool permanent = false) {
    std::lock_guard<std::mutex> lifecycle_lk(lifecycle_mutex_);
    stopLocked(permanent);
  }

  int64_t pid() {
    std::lock_guard<std::mutex> lk(mutex_);
    return running_ ? static_cast<int64_t>(pid_) : -1;
  }

private:
  struct PendingRequest {
    std::mutex mu;
    std::condition_variable cv;
    bool done = false;
    std::string local_path;
    bool is_temp = false;
    std::string error;
  };

  bool registerRequest(const std::string &env_key, const std::shared_ptr<PendingRequest> &pending,
                       uint64_t &out_id, uint64_t &out_gen) {
    {
      std::lock_guard<std::mutex> lk(mutex_);
      if (running_ && !shutting_down_ && env_key_ == env_key) {
        out_id = next_id_++;
        out_gen = generation_;
        pending_[out_id] = pending;
        return true;
      }
    }

    std::lock_guard<std::mutex> lifecycle_lk(lifecycle_mutex_);
    {
      std::lock_guard<std::mutex> lk(mutex_);
      if (shutting_down_) return false;
      if (running_ && env_key_ == env_key) {
        out_id = next_id_++;
        out_gen = generation_;
        pending_[out_id] = pending;
        return true;
      }
    }

    // Stop stale worker (if env changed or previous reader thread hasn't been joined yet) and spawn a fresh one.
    stopLocked(false);
    if (!startLocked(env_key)) {
      return false;
    }

    std::lock_guard<std::mutex> lk(mutex_);
    if (!running_ || shutting_down_) return false;
    out_id = next_id_++;
    out_gen = generation_;
    pending_[out_id] = pending;
    return true;
  }

  bool startLocked(const std::string &env_key) {
    const unsigned int hw = std::thread::hardware_concurrency();
    const unsigned int workers = std::clamp(hw == 0 ? 8u : hw, 4u, 16u);
    PyProcess::SpawnedProcess proc;
    if (!PyProcess::spawnModule(DOWNLOADER_MODULE, {"worker", "--workers", std::to_string(workers)}, true, proc)) {
      return false;
    }

    uint64_t gen = 0;
    {
      std::lock_guard<std::mutex> lk(mutex_);
      if (shutting_down_) {
        close(proc.stdin_fd);
        close(proc.stdout_fd);
        close(proc.stderr_fd);
        PyProcess::reapProcess(proc.pid, true);
        return false;
      }
      gen = ++generation_;
      pid_ = proc.pid;
      env_key_ = env_key;
      running_ = true;
      reader_exited_ = false;
      {
        std::lock_guard<std::mutex> wlk(write_mutex_);
        stdin_fd_ = proc.stdin_fd;
        stdin_generation_ = gen;
      }
    }

    reader_thread_ = std::thread(&WorkerClient::readerLoop, this, gen, proc.pid, proc.stdout_fd, proc.stderr_fd);
    return true;
  }

  void stopLocked(bool permanent) {
    pid_t pid_to_stop = -1;
    uint64_t gen_to_stop = 0;
    std::unordered_map<uint64_t, std::shared_ptr<PendingRequest>> to_fail;

    {
      std::lock_guard<std::mutex> lk(mutex_);
      if (permanent) {
        shutting_down_ = true;
      }
      running_ = false;
      pid_to_stop = pid_;
      gen_to_stop = generation_;
      to_fail.swap(pending_);
      {
        std::lock_guard<std::mutex> wlk(write_mutex_);
        if (stdin_fd_ >= 0) {
          close(stdin_fd_);
          stdin_fd_ = -1;
        }
      }
    }

    failPendingMap(to_fail, "worker stopped");

    if (pid_to_stop > 0) {
      kill(pid_to_stop, SIGTERM);
      std::unique_lock<std::mutex> lk(mutex_);
      const bool exited = reader_exit_cv_.wait_for(lk, std::chrono::milliseconds(500), [&] {
        return reader_exited_ || generation_ != gen_to_stop;
      });
      lk.unlock();
      if (!exited) {
        kill(pid_to_stop, SIGKILL);
      }
    }

    if (reader_thread_.joinable()) {
      reader_thread_.join();
    }

    std::lock_guard<std::mutex> lk(mutex_);
    if (generation_ == gen_to_stop) {
      pid_ = -1;
    }
  }

  bool writeLine(const std::string &line, uint64_t expected_gen) {
    std::lock_guard<std::mutex> wlk(write_mutex_);
    if (stdin_fd_ < 0 || stdin_generation_ != expected_gen) {
      return false;
    }
    return PyProcess::writeAllIgnoringSigpipe(stdin_fd_, line.data(), line.size());
  }

  void erasePending(uint64_t req_id) {
    std::lock_guard<std::mutex> lk(mutex_);
    pending_.erase(req_id);
  }

  void markGenerationDead(uint64_t gen) {
    std::lock_guard<std::mutex> lk(mutex_);
    if (generation_ == gen) {
      running_ = false;
      std::lock_guard<std::mutex> wlk(write_mutex_);
      if (stdin_generation_ == gen && stdin_fd_ >= 0) {
        close(stdin_fd_);
        stdin_fd_ = -1;
      }
    }
  }

  void cancelRequest(uint64_t req_id, uint64_t gen, const std::shared_ptr<PendingRequest> &pending) {
    erasePending(req_id);
    {
      std::lock_guard<std::mutex> plk(pending->mu);
      if (pending->done && pending->is_temp && !pending->local_path.empty()) {
        unlink(pending->local_path.c_str());
        pending->local_path.clear();
      }
    }
    json11::Json::object obj = {
      {"op", "cancel"},
      {"id", static_cast<double>(req_id)},
    };
    std::string line = json11::Json(obj).dump();
    line.push_back('\n');
    writeLine(line, gen);
  }

  static void failPendingMap(std::unordered_map<uint64_t, std::shared_ptr<PendingRequest>> &items,
                             const std::string &err) {
    for (auto &[_, req] : items) {
      std::lock_guard<std::mutex> plk(req->mu);
      if (!req->done) {
        req->error = err;
        req->done = true;
        req->cv.notify_one();
      }
    }
  }

  void handleStdoutLine(const std::string &line) {
    if (line.empty()) return;
    std::string parse_err;
    json11::Json resp = json11::Json::parse(line, parse_err);
    if (!parse_err.empty() || !resp.is_object() || !resp["id"].is_number()) return;

    if (resp["type"].is_string() && resp["type"].string_value() == "progress") {
      const uint64_t cur = static_cast<uint64_t>(std::max(0.0, resp["cur"].number_value()));
      const uint64_t total = static_cast<uint64_t>(std::max(0.0, resp["total"].number_value()));
      notifyProgress(cur, total, true);
      return;
    }

    const uint64_t req_id = static_cast<uint64_t>(resp["id"].number_value());
    std::shared_ptr<PendingRequest> req;
    {
      std::lock_guard<std::mutex> lk(mutex_);
      auto it = pending_.find(req_id);
      if (it != pending_.end()) {
        req = std::move(it->second);
        pending_.erase(it);
      }
    }

    const std::string local_path = resp["path"].string_value();
    const bool is_temp = resp["temp"].bool_value();

    if (!req) {
      // Request was already canceled/abandoned; unlink any temp file so nothing leaks.
      if (is_temp && !local_path.empty()) {
        unlink(local_path.c_str());
      }
      return;
    }

    std::lock_guard<std::mutex> plk(req->mu);
    if (resp["error"].is_string()) {
      req->error = resp["error"].string_value();
    } else {
      req->local_path = local_path;
      req->is_temp = is_temp;
    }
    req->done = true;
    req->cv.notify_one();
  }

  void readerLoop(uint64_t gen, pid_t child_pid, int stdout_fd, int stderr_fd) {
    std::thread stderr_thread([stderr_fd]() {
      FILE *f = fdopen(stderr_fd, "r");
      if (!f) {
        close(stderr_fd);
        return;
      }
      char *line = nullptr;
      size_t cap = 0;
      while (getline(&line, &cap, f) > 0) {
        fputs(line, stderr);
      }
      free(line);
      fclose(f);
    });

    std::string line_buf;
    char buf[4096];
    while (true) {
      ssize_t n = read(stdout_fd, buf, sizeof(buf));
      if (n > 0) {
        line_buf.append(buf, static_cast<size_t>(n));
        size_t start = 0;
        while (true) {
          size_t nl = line_buf.find('\n', start);
          if (nl == std::string::npos) break;
          std::string line = line_buf.substr(start, nl - start);
          if (!line.empty() && line.back() == '\r') line.pop_back();
          start = nl + 1;
          handleStdoutLine(line);
        }
        if (start > 0) {
          line_buf.erase(0, start);
        }
      } else if (n < 0 && errno == EINTR) {
        continue;
      } else {
        break;
      }
    }
    if (!line_buf.empty()) {
      if (line_buf.back() == '\r') line_buf.pop_back();
      handleStdoutLine(line_buf);
    }

    close(stdout_fd);
    stderr_thread.join();
    PyProcess::reapProcess(child_pid, false);

    std::unordered_map<uint64_t, std::shared_ptr<PendingRequest>> to_fail;
    {
      std::lock_guard<std::mutex> lk(mutex_);
      if (generation_ == gen) {
        running_ = false;
        pid_ = -1;
        reader_exited_ = true;
        to_fail.swap(pending_);
        {
          std::lock_guard<std::mutex> wlk(write_mutex_);
          if (stdin_generation_ == gen && stdin_fd_ >= 0) {
            close(stdin_fd_);
            stdin_fd_ = -1;
          }
        }
      }
    }
    reader_exit_cv_.notify_all();
    failPendingMap(to_fail, "worker exited unexpectedly");
  }

  // Lock ordering: lifecycle_mutex_ -> mutex_ -> write_mutex_
  std::mutex lifecycle_mutex_;
  std::mutex mutex_;
  std::mutex write_mutex_;
  std::condition_variable reader_exit_cv_;

  bool running_ = false;
  bool shutting_down_ = false;
  bool reader_exited_ = true;
  pid_t pid_ = -1;
  int stdin_fd_ = -1;
  uint64_t stdin_generation_ = 0;
  uint64_t generation_ = 0;
  uint64_t next_id_ = 1;
  std::string env_key_;
  std::thread reader_thread_;
  std::unordered_map<uint64_t, std::shared_ptr<PendingRequest>> pending_;
};

WorkerClient &getWorkerClient() {
  static WorkerClient client;
  return client;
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
  std::string result = getWorkerClient().request("download", url, use_cache, hasProgressHandler(), abort);
  if (result.empty()) {
    notifyProgress(0, 0, false);
  }
  return result;
}

std::string decompress(const std::string &path, std::atomic<bool> *abort) {
  std::string result = getWorkerClient().request("decompress", path, true, false, abort);
  if (result.empty()) {
    notifyProgress(0, 0, false);
  }
  return result;
}

void shutdownWorker() {
  getWorkerClient().shutdown(false);
}

int64_t workerPid() {
  return getWorkerClient().pid();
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
