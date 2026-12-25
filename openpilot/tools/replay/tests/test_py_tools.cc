#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <optional>
#include <string>
#include <sys/stat.h>
#include <sys/wait.h>
#include <thread>
#include <unistd.h>
#include <vector>
#include <zstd.h>

#include "common/tests/native_test.h"
#include "openpilot/cereal/gen/cpp/log.capnp.h"
#include "openpilot/cereal/messaging/messaging.h"
#include "tools/replay/logreader.h"
#include "tools/replay/py_tools.h"

namespace fs = std::filesystem;

namespace {

struct TempDir {
  fs::path path;
  TempDir() {
    std::string tmpl = "/tmp/test_py_tools_XXXXXX";
    char *dir = mkdtemp(tmpl.data());
    REQUIRE(dir != nullptr);
    path = dir;
  }
  ~TempDir() {
    std::error_code ec;
    fs::remove_all(path, ec);
  }
};

struct ScopedEnv {
  std::string key;
  std::optional<std::string> prev;
  ScopedEnv(const std::string &k, const std::string &v) : key(k) {
    if (const char *old = getenv(k.c_str())) {
      prev = old;
    }
    setenv(k.c_str(), v.c_str(), 1);
  }
  ~ScopedEnv() {
    if (prev) {
      setenv(key.c_str(), prev->c_str(), 1);
    } else {
      unsetenv(key.c_str());
    }
  }
};

void writeFile(const fs::path &p, const std::string &data) {
  std::ofstream out(p, std::ios::binary);
  REQUIRE(out.good());
  out.write(data.data(), static_cast<std::streamsize>(data.size()));
  REQUIRE(out.good());
}

std::string readFile(const fs::path &p) {
  std::ifstream in(p, std::ios::binary);
  REQUIRE(in.good());
  return std::string((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
}

std::string compressZst(const std::string &raw) {
  size_t bound = ZSTD_compressBound(raw.size());
  std::string out(bound, '\0');
  size_t written = ZSTD_compress(out.data(), out.size(), raw.data(), raw.size(), 1);
  REQUIRE(!ZSTD_isError(written));
  out.resize(written);
  return out;
}

std::string locateRealPython() {
  FILE *which_p = popen("which python3", "r");
  REQUIRE(which_p != nullptr);
  char py_buf[512] = {};
  REQUIRE(fgets(py_buf, sizeof(py_buf), which_p) != nullptr);
  pclose(which_p);
  std::string real_python(py_buf);
  while (!real_python.empty() && (real_python.back() == '\n' || real_python.back() == '\r')) real_python.pop_back();
  return real_python;
}

int countLines(const fs::path &p) {
  int count = 0;
  std::ifstream in(p);
  std::string line;
  while (std::getline(in, line)) {
    if (!line.empty()) ++count;
  }
  return count;
}

std::string serializeLogEvent(uint64_t mono_time) {
  MessageBuilder msg;
  auto evt = msg.initEvent(true);
  evt.setLogMonoTime(mono_time);
  auto ss = evt.initSelfdriveState();
  ss.setEnabled(true);
  auto bytes = msg.toBytes();
  return std::string(reinterpret_cast<const char *>(bytes.begin()), bytes.size());
}

struct TestHttpServer {
  pid_t pid = -1;
  int port = 0;
  fs::path stats_file;

  TestHttpServer(const fs::path &dir, const std::string &payload_b64_script) {
    fs::path port_file = dir / "port.txt";
    stats_file = dir / "stats.txt";
    fs::path script = dir / "server.py";
    writeFile(script, payload_b64_script);

    pid = fork();
    REQUIRE(pid >= 0);
    if (pid == 0) {
      execlp("python3", "python3", script.c_str(), port_file.c_str(), stats_file.c_str(), nullptr);
      _exit(1);
    }

    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (std::chrono::steady_clock::now() < deadline) {
      std::ifstream pf(port_file);
      if (pf >> port && port > 0) break;
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    REQUIRE(port > 0);
  }

  ~TestHttpServer() {
    if (pid > 0) {
      kill(pid, SIGTERM);
      waitpid(pid, nullptr, 0);
    }
  }
};

void test_persistent_worker_multiplexing_and_single_spawn() {
  PyTools::shutdownWorker();
  TempDir tmp;
  fs::path cache_dir = tmp.path / "cache";
  fs::path shim_dir = tmp.path / "shim";
  fs::create_directories(cache_dir);
  fs::create_directories(shim_dir);

  const std::string real_python = locateRealPython();
  fs::path count_file = tmp.path / "spawn_count.txt";
  fs::path shim_path = shim_dir / "python3";
  writeFile(shim_path, "#!/usr/bin/env bash\necho 1 >> \"" + count_file.string() + "\"\nexec \"" + real_python + "\" \"$@\"\n");
  REQUIRE(chmod(shim_path.c_str(), 0755) == 0);

  constexpr int kFiles = 16;
  std::vector<fs::path> files;
  std::vector<std::string> expected;
  for (int i = 0; i < kFiles; ++i) {
    std::string raw;
    for (int j = 0; j < 200; ++j) raw += "file-" + std::to_string(i) + "-chunk-" + std::to_string(j) + ";";
    fs::path p = tmp.path / ("f_" + std::to_string(i) + ".zst");
    writeFile(p, compressZst(raw));
    files.push_back(p);
    expected.push_back(std::move(raw));
  }

  ScopedEnv env_cache("COMMA_CACHE", cache_dir.string());
  const char *orig_path = getenv("PATH");
  ScopedEnv env_path("PATH", shim_dir.string() + ":" + (orig_path ? orig_path : ""));

  std::atomic<int> next_idx{0};
  std::atomic<int> ok_count{0};
  std::vector<std::thread> threads;
  for (int t = 0; t < 8; ++t) {
    threads.emplace_back([&]() {
      while (true) {
        int idx = next_idx.fetch_add(1);
        if (idx >= kFiles) return;
        std::string out_path = PyTools::decompress(files[idx].string());
        REQUIRE(!out_path.empty());
        std::string content = readFile(out_path);
        unlink(out_path.c_str());
        REQUIRE(content == expected[idx]);
        ok_count.fetch_add(1);
      }
    });
  }
  for (auto &t : threads) t.join();

  REQUIRE(ok_count.load() == kFiles);
  // Regression check: all 16 concurrent decompress calls share exactly 1 persistent Python worker.
  REQUIRE(countLines(count_file) == 1);
  REQUIRE(fs::is_empty(cache_dir));

  PyTools::shutdownWorker();
}

void test_http_keep_alive_and_progress() {
  PyTools::shutdownWorker();
  TempDir tmp;
  fs::path cache_dir = tmp.path / "cache";
  fs::path shim_dir = tmp.path / "shim";
  fs::create_directories(cache_dir);
  fs::create_directories(shim_dir);

  const std::string real_python = locateRealPython();
  fs::path count_file = tmp.path / "spawn_count.txt";
  fs::path shim_path = shim_dir / "python3";
  writeFile(shim_path, "#!/usr/bin/env bash\necho 1 >> \"" + count_file.string() + "\"\nexec \"" + real_python + "\" \"$@\"\n");
  REQUIRE(chmod(shim_path.c_str(), 0755) == 0);

  fs::path log_file = tmp.path / "sample_qlog.zst";
  writeFile(log_file, compressZst(serializeLogEvent(1000000000ULL) + serializeLogEvent(2000000000ULL)));

  std::string server_py =
      "import http.server, socketserver, sys, threading\n"
      "LOG_BYTES = open('" + log_file.string() + "', 'rb').read()\n"
      "SOCKETS = set()\n"
      "REQS = 0\n"
      "LOCK = threading.Lock()\n"
      "STATS = sys.argv[2]\n"
      "class H(http.server.BaseHTTPRequestHandler):\n"
      "  protocol_version = 'HTTP/1.1'\n"
      "  def log_message(self, *a): pass\n"
      "  def do_GET(self):\n"
      "    global REQS\n"
      "    with LOCK:\n"
      "      SOCKETS.add(self.connection.fileno())\n"
      "      REQS += 1\n"
      "      open(STATS, 'w').write(f'{REQS} {len(SOCKETS)}\\n')\n"
      "    if self.path == '/missing':\n"
      "      self.send_response(404)\n"
      "      self.send_header('Content-Length', '0')\n"
      "      self.end_headers()\n"
      "      return\n"
      "    data = LOG_BYTES if self.path.endswith('.zst') else (b'cam-data-' * 2000)\n"
      "    self.send_response(200)\n"
      "    self.send_header('Content-Length', str(len(data)))\n"
      "    self.send_header('Connection', 'keep-alive')\n"
      "    self.end_headers()\n"
      "    try: self.wfile.write(data)\n"
      "    except Exception: pass\n"
      "class S(socketserver.ThreadingMixIn, http.server.HTTPServer):\n"
      "  daemon_threads = True\n"
      "  allow_reuse_address = True\n"
      "s = S(('127.0.0.1', 0), H)\n"
      "open(sys.argv[1], 'w').write(str(s.server_address[1]))\n"
      "s.serve_forever()\n";

  TestHttpServer server(tmp.path, server_py);

  ScopedEnv env_cache("COMMA_CACHE", cache_dir.string());
  const char *orig_path = getenv("PATH");
  ScopedEnv env_path("PATH", shim_dir.string() + ":" + (orig_path ? orig_path : ""));

  std::atomic<int> progress_ok{0};
  std::atomic<int> progress_fail{0};
  installDownloadProgressHandler([&](uint64_t cur, uint64_t total, bool success) {
    if (success && cur > 0 && total > 0) {
      progress_ok.fetch_add(1);
    } else if (!success) {
      progress_fail.fetch_add(1);
    }
  });

  // Simulate concurrent Segment::loadFile calls (both LogReader::load and camera PyTools::download)
  constexpr int kItems = 12;
  std::vector<std::thread> threads;
  for (int i = 0; i < kItems; ++i) {
    threads.emplace_back([&, i]() {
      if (i % 2 == 0) {
        LogReader lr;
        std::string url = "http://127.0.0.1:" + std::to_string(server.port) + "/seg/" + std::to_string(i) + "/qlog.zst";
        REQUIRE(lr.load(url, nullptr, true));
        REQUIRE(lr.events.size() == 2);
      } else {
        std::string url = "http://127.0.0.1:" + std::to_string(server.port) + "/seg/" + std::to_string(i) + "/fcamera.hevc";
        std::string local = PyTools::download(url, true);
        REQUIRE(!local.empty());
        REQUIRE(readFile(local).size() == 18000);
      }
    });
  }
  for (auto &t : threads) t.join();

  // Trigger a 404 failure and confirm progress handler receives failure notification
  std::string missing = PyTools::download("http://127.0.0.1:" + std::to_string(server.port) + "/missing", false);
  REQUIRE(missing.empty());
  installDownloadProgressHandler(nullptr);

  REQUIRE(countLines(count_file) == 1);
  REQUIRE(progress_ok.load() > 0);
  REQUIRE(progress_fail.load() >= 1);

  int reqs = 0, sockets = 0;
  std::ifstream sf(server.stats_file);
  REQUIRE(bool(sf >> reqs >> sockets));
  REQUIRE(reqs == kItems + 1);
  // HTTP keep-alive reuse across concurrent LogReader + camera downloads
  REQUIRE(sockets < reqs);

  PyTools::shutdownWorker();
}

void test_per_request_abort_does_not_affect_concurrent_requests() {
  PyTools::shutdownWorker();
  TempDir tmp;
  fs::path cache_dir = tmp.path / "cache";
  fs::create_directories(cache_dir);

  std::string server_py =
      "import http.server, socketserver, sys, time\n"
      "class H(http.server.BaseHTTPRequestHandler):\n"
      "  protocol_version = 'HTTP/1.1'\n"
      "  def log_message(self, *a): pass\n"
      "  def do_GET(self):\n"
      "    if self.path == '/slow':\n"
      "      self.send_response(200)\n"
      "      self.send_header('Content-Length', str(65536 * 30))\n"
      "      self.end_headers()\n"
      "      try:\n"
      "        for _ in range(30):\n"
      "          self.wfile.write(b'X' * 65536)\n"
      "          self.wfile.flush()\n"
      "          time.sleep(0.1)\n"
      "      except Exception: pass\n"
      "      return\n"
      "    data = b'fast-ok-' * 100\n"
      "    self.send_response(200)\n"
      "    self.send_header('Content-Length', str(len(data)))\n"
      "    self.send_header('Connection', 'keep-alive')\n"
      "    self.end_headers()\n"
      "    try: self.wfile.write(data)\n"
      "    except Exception: pass\n"
      "class S(socketserver.ThreadingMixIn, http.server.HTTPServer):\n"
      "  daemon_threads = True\n"
      "  allow_reuse_address = True\n"
      "s = S(('127.0.0.1', 0), H)\n"
      "open(sys.argv[1], 'w').write(str(s.server_address[1]))\n"
      "s.serve_forever()\n";

  TestHttpServer server(tmp.path, server_py);
  ScopedEnv env_cache("COMMA_CACHE", cache_dir.string());

  // Warm up worker and record PID
  std::string warm = PyTools::download("http://127.0.0.1:" + std::to_string(server.port) + "/fast0", true);
  REQUIRE(!warm.empty());
  const int64_t worker_pid_before = PyTools::workerPid();
  REQUIRE(worker_pid_before > 0);

  std::atomic<bool> abort_slow{false};
  std::string slow_res = "sentinel";
  auto t0 = std::chrono::steady_clock::now();
  std::thread slow_thread([&]() {
    slow_res = PyTools::download("http://127.0.0.1:" + std::to_string(server.port) + "/slow", false, &abort_slow);
  });

  std::this_thread::sleep_for(std::chrono::milliseconds(100));
  abort_slow.store(true);

  // Concurrent unrelated request on the same worker must succeed
  std::string fast_res = PyTools::download("http://127.0.0.1:" + std::to_string(server.port) + "/fast1", false);
  slow_thread.join();
  auto elapsed_ms = std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - t0).count();

  REQUIRE(slow_res.empty());
  REQUIRE(elapsed_ms < 1500);
  REQUIRE(!fast_res.empty());
  REQUIRE(readFile(fast_res).size() == 800);
  unlink(fast_res.c_str());
  // Worker stayed alive (abort was per-request, not killing the worker)
  REQUIRE(PyTools::workerPid() == worker_pid_before);

  PyTools::shutdownWorker();
}

void test_worker_crash_recovery_and_shutdown_cleanup() {
  PyTools::shutdownWorker();
  TempDir tmp;
  fs::path cache_dir = tmp.path / "cache";
  fs::create_directories(cache_dir);
  ScopedEnv env_cache("COMMA_CACHE", cache_dir.string());

  fs::path zst_file = tmp.path / "recover.zst";
  const std::string payload = "crash-recovery-payload";
  writeFile(zst_file, compressZst(payload));

  std::string first = PyTools::decompress(zst_file.string());
  REQUIRE(!first.empty());
  REQUIRE(readFile(first) == payload);
  unlink(first.c_str());

  const int64_t pid1 = PyTools::workerPid();
  REQUIRE(pid1 > 0);

  // Start a slow HTTP server so we can kill the worker while a request is actively in-flight.
  std::string slow_py =
      "import http.server, socketserver, sys, time\n"
      "class H(http.server.BaseHTTPRequestHandler):\n"
      "  def log_message(self, *a): pass\n"
      "  def do_GET(self):\n"
      "    time.sleep(5.0)\n"
      "    self.send_response(200)\n"
      "    self.send_header('Content-Length', '4')\n"
      "    self.end_headers()\n"
      "    try: self.wfile.write(b'done')\n"
      "    except Exception: pass\n"
      "class S(socketserver.ThreadingMixIn, http.server.HTTPServer):\n"
      "  daemon_threads = True\n"
      "  allow_reuse_address = True\n"
      "s = S(('127.0.0.1', 0), H)\n"
      "open(sys.argv[1], 'w').write(str(s.server_address[1]))\n"
      "s.serve_forever()\n";
  TestHttpServer slow_server(tmp.path, slow_py);

  std::string inflight_res = "sentinel";
  auto t0 = std::chrono::steady_clock::now();
  std::thread inflight([&]() {
    inflight_res = PyTools::download("http://127.0.0.1:" + std::to_string(slow_server.port) + "/hang", false);
  });
  std::this_thread::sleep_for(std::chrono::milliseconds(100));

  // Kill the worker unexpectedly with SIGKILL while request is in-flight
  REQUIRE(kill(static_cast<pid_t>(pid1), SIGKILL) == 0);
  inflight.join();
  auto crash_ms = std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - t0).count();
  REQUIRE(inflight_res.empty());
  REQUIRE(crash_ms < 2000);

  // Next request must automatically respawn a new worker and succeed
  std::string second = PyTools::decompress(zst_file.string());
  REQUIRE(!second.empty());
  REQUIRE(readFile(second) == payload);
  const int64_t pid2 = PyTools::workerPid();
  REQUIRE(pid2 > 0);
  REQUIRE(pid2 != pid1);

  // Leave `second` temp file on disk and verify shutdownWorker() cleans it up via SIGTERM
  REQUIRE(fs::exists(second));
  PyTools::shutdownWorker();
  REQUIRE(!fs::exists(second));
  REQUIRE(fs::is_empty(cache_dir));
}

void run_all_tests() {
  test_persistent_worker_multiplexing_and_single_spawn();
  test_http_keep_alive_and_progress();
  test_per_request_abort_does_not_affect_concurrent_requests();
  test_worker_crash_recovery_and_shutdown_cleanup();
}

}  // namespace

int main() {
  return run_native_test(run_all_tests);
}
