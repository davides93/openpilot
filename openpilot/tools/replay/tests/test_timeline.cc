#include <atomic>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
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
#include "tools/replay/route.h"
#include "tools/replay/timeline.h"

namespace fs = std::filesystem;

namespace {

class SyntheticRoute : public Route {
public:
  SyntheticRoute() : Route("0000000000000000/0000-00-00--00-00-00") {}
  void setQLog(int seg, const std::string &path) {
    segments_[seg].qlog = path;
  }
};

struct TempDir {
  fs::path path;
  TempDir() {
    std::string tmpl = "/tmp/test_timeline_XXXXXX";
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

std::string serializeSelfdriveState(uint64_t mono_time, bool enabled,
                                    cereal::SelfdriveState::AlertSize alert_size = cereal::SelfdriveState::AlertSize::NONE,
                                    cereal::SelfdriveState::AlertStatus alert_status = cereal::SelfdriveState::AlertStatus::NORMAL,
                                    const std::string &text1 = "", const std::string &text2 = "") {
  MessageBuilder msg;
  auto evt = msg.initEvent(true);
  evt.setLogMonoTime(mono_time);
  auto ss = evt.initSelfdriveState();
  ss.setEnabled(enabled);
  ss.setAlertSize(alert_size);
  ss.setAlertStatus(alert_status);
  ss.setAlertText1(text1);
  ss.setAlertText2(text2);
  auto bytes = msg.toBytes();
  return std::string(reinterpret_cast<const char *>(bytes.begin()), bytes.size());
}

std::string serializeUserBookmark(uint64_t mono_time) {
  MessageBuilder msg;
  auto evt = msg.initEvent(true);
  evt.setLogMonoTime(mono_time);
  evt.initUserBookmark();
  auto bytes = msg.toBytes();
  return std::string(reinterpret_cast<const char *>(bytes.begin()), bytes.size());
}

std::string compressZst(const std::string &raw) {
  size_t bound = ZSTD_compressBound(raw.size());
  std::string out(bound, '\0');
  size_t written = ZSTD_compress(out.data(), out.size(), raw.data(), raw.size(), 1);
  REQUIRE(!ZSTD_isError(written));
  out.resize(written);
  return out;
}

void writeFile(const fs::path &p, const std::string &data) {
  std::ofstream out(p, std::ios::binary);
  REQUIRE(out.good());
  out.write(data.data(), static_cast<std::streamsize>(data.size()));
  REQUIRE(out.good());
}

std::string buildSegmentQLog(int seg_idx) {
  std::string raw;
  const uint64_t base_ns = static_cast<uint64_t>(seg_idx) * 60'000'000'000ULL;
  for (int i = 0; i < 6; ++i) {
    uint64_t ts = base_ns + static_cast<uint64_t>(i) * 10'000'000'000ULL;
    // Engagement crosses seg 0 -> seg 1 -> seg 2 (disengages mid-seg 2) and seg 4 -> seg 5
    bool enabled = (seg_idx == 0) || (seg_idx == 1) || (seg_idx == 2 && i < 3) ||
                   (seg_idx == 4 && i >= 2) || (seg_idx == 5);
    // Alert crosses seg 1 -> seg 2 with identical text, then changes text in seg 2
    auto alert_size = cereal::SelfdriveState::AlertSize::NONE;
    auto alert_status = cereal::SelfdriveState::AlertStatus::NORMAL;
    std::string t1, t2;
    if ((seg_idx == 1 && i >= 3) || (seg_idx == 2 && i < 2)) {
      alert_size = cereal::SelfdriveState::AlertSize::SMALL;
      alert_status = cereal::SelfdriveState::AlertStatus::USER_PROMPT;
      t1 = "Steering Required";
      t2 = "Hold Wheel";
    } else if (seg_idx == 2 && i >= 2 && i < 4) {
      alert_size = cereal::SelfdriveState::AlertSize::FULL;
      alert_status = cereal::SelfdriveState::AlertStatus::CRITICAL;
      t1 = "TAKE CONTROL IMMEDIATELY";
      t2 = "Brake Now";
    }
    raw += serializeSelfdriveState(ts, enabled, alert_size, alert_status, t1, t2);
  }
  if (seg_idx % 3 == 0) {
    raw += serializeUserBookmark(base_ns + 25'000'000'000ULL);
  }
  return raw;
}

std::vector<Timeline::Entry> computeSequentialExpected(const SyntheticRoute &route, uint64_t route_start_ts) {
  std::vector<Timeline::Entry> staging;
  std::optional<size_t> engaged_idx, alert_idx;
  static const std::array alert_types = {TimelineType::AlertInfo, TimelineType::AlertWarning, TimelineType::AlertCritical};

  for (const auto &[seg_num, files] : route.segments()) {
    LogReader log;
    if (!log.load(files.qlog, nullptr, true) || log.events.empty()) continue;
    for (const Event &e : log.events) {
      double seconds = (e.mono_time - route_start_ts) / 1e9;
      if (e.which == cereal::Event::Which::SELFDRIVE_STATE) {
        capnp::FlatArrayMessageReader reader(e.data);
        auto cs = reader.getRoot<cereal::Event>().getSelfdriveState();
        if (engaged_idx) staging[*engaged_idx].end_time = seconds;
        if (cs.getEnabled()) {
          if (!engaged_idx) {
            engaged_idx = staging.size();
            staging.emplace_back(Timeline::Entry{seconds, seconds, TimelineType::Engaged});
          }
        } else {
          engaged_idx.reset();
        }
        Timeline::Entry *entry = alert_idx ? &staging[*alert_idx] : nullptr;
        if (entry) entry->end_time = seconds;
        if (cs.getAlertSize() != cereal::SelfdriveState::AlertSize::NONE) {
          auto type = alert_types[(int)cs.getAlertStatus()];
          std::string text1 = cs.getAlertText1().cStr();
          std::string text2 = cs.getAlertText2().cStr();
          if (!entry || entry->type != type || entry->text1 != text1 || entry->text2 != text2) {
            alert_idx = staging.size();
            staging.emplace_back(Timeline::Entry{seconds, seconds, type, text1, text2});
          }
        } else {
          alert_idx.reset();
        }
      } else if (e.which == cereal::Event::Which::USER_BOOKMARK) {
        staging.emplace_back(Timeline::Entry{seconds, seconds, TimelineType::UserBookmark});
      }
    }
  }
  std::sort(staging.begin(), staging.end(), [](const auto &a, const auto &b) { return a.start_time < b.start_time; });
  return staging;
}

void assertEntriesEqual(const std::vector<Timeline::Entry> &actual, const std::vector<Timeline::Entry> &expected) {
  REQUIRE(actual.size() == expected.size());
  for (size_t i = 0; i < actual.size(); ++i) {
    REQUIRE(actual[i].type == expected[i].type);
    REQUIRE(std::abs(actual[i].start_time - expected[i].start_time) < 1e-6);
    REQUIRE(std::abs(actual[i].end_time - expected[i].end_time) < 1e-6);
    REQUIRE(actual[i].text1 == expected[i].text1);
    REQUIRE(actual[i].text2 == expected[i].text2);
  }
}

void test_timeline_matches_sequential_and_single_worker() {
  TempDir tmp;
  fs::path cache_dir = tmp.path / "cache";
  fs::path shim_dir = tmp.path / "shim";
  fs::create_directories(cache_dir);
  fs::create_directories(shim_dir);

  // Locate real python3 before prepending shim_dir to PATH
  FILE *which_p = popen("which python3", "r");
  REQUIRE(which_p != nullptr);
  char py_buf[512] = {};
  REQUIRE(fgets(py_buf, sizeof(py_buf), which_p) != nullptr);
  pclose(which_p);
  std::string real_python(py_buf);
  while (!real_python.empty() && (real_python.back() == '\n' || real_python.back() == '\r')) real_python.pop_back();

  fs::path count_file = tmp.path / "spawn_count.txt";
  fs::path shim_path = shim_dir / "python3";
  writeFile(shim_path, "#!/usr/bin/env bash\necho 1 >> \"" + count_file.string() + "\"\nexec \"" + real_python + "\" \"$@\"\n");
  REQUIRE(chmod(shim_path.c_str(), 0755) == 0);

  SyntheticRoute route;
  constexpr int kNumSegments = 10;
  for (int i = 0; i < kNumSegments; ++i) {
    fs::path p = tmp.path / ("seg_" + std::to_string(i) + "_qlog.zst");
    writeFile(p, compressZst(buildSegmentQLog(i)));
    route.setQLog(i, p.string());
  }

  ScopedEnv env_cache("COMMA_CACHE", cache_dir.string());
  const auto expected = computeSequentialExpected(route, 0);

  // Now wrap PATH with the python3 spawn counter shim and run Timeline
  const char *orig_path = getenv("PATH");
  ScopedEnv env_path("PATH", shim_dir.string() + ":" + (orig_path ? orig_path : ""));

  std::vector<uint64_t> callback_first_ts;
  std::atomic<int> callbacks{0};
  std::vector<Timeline::Entry> actual;
  {
    Timeline tl;
    tl.initialize(route, 0, true, [&](std::shared_ptr<LogReader> log) {
      REQUIRE(log != nullptr && !log->events.empty());
      callback_first_ts.push_back(log->events.front().mono_time);
      callbacks.fetch_add(1);
    });
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(15);
    while (callbacks.load() < kNumSegments && std::chrono::steady_clock::now() < deadline) {
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    REQUIRE(callbacks.load() == kNumSegments);
    actual = *tl.getEntries();
  }

  assertEntriesEqual(actual, expected);

  // Callbacks must arrive in strict ascending segment order
  REQUIRE(callback_first_ts.size() == kNumSegments);
  for (size_t i = 1; i < callback_first_ts.size(); ++i) {
    REQUIRE(callback_first_ts[i] > callback_first_ts[i - 1]);
  }

  // Regression check: exactly 1 Python worker spawned for 10 segments
  int spawn_count = 0;
  std::ifstream cf(count_file);
  std::string line;
  while (std::getline(cf, line)) {
    if (!line.empty()) ++spawn_count;
  }
  REQUIRE(spawn_count == 1);

  // Temp decompressed files must all be deleted
  REQUIRE(fs::is_empty(cache_dir));
}

void test_timeline_skips_missing_and_corrupt() {
  TempDir tmp;
  fs::path cache_dir = tmp.path / "cache";
  fs::create_directories(cache_dir);
  ScopedEnv env_cache("COMMA_CACHE", cache_dir.string());

  SyntheticRoute route;
  for (int i : {0, 2, 4}) {
    fs::path p = tmp.path / ("seg_" + std::to_string(i) + "_qlog.zst");
    writeFile(p, compressZst(buildSegmentQLog(i)));
    route.setQLog(i, p.string());
  }
  // Missing file at seg 1
  route.setQLog(1, (tmp.path / "does_not_exist.zst").string());
  // Corrupt zst file at seg 3
  fs::path corrupt = tmp.path / "corrupt.zst";
  writeFile(corrupt, std::string("\x28\xb5\x2f\xfd", 4) + "not_valid_zstd_stream");
  route.setQLog(3, corrupt.string());

  std::vector<uint64_t> callback_first_ts;
  std::atomic<int> callbacks{0};
  {
    Timeline tl;
    tl.initialize(route, 0, true, [&](std::shared_ptr<LogReader> log) {
      callback_first_ts.push_back(log->events.front().mono_time);
      callbacks.fetch_add(1);
    });
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(15);
    while (callbacks.load() < 3 && std::chrono::steady_clock::now() < deadline) {
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    REQUIRE(callbacks.load() == 3);
  }
  REQUIRE(callback_first_ts.size() == 3);
  REQUIRE(callback_first_ts[0] < callback_first_ts[1]);
  REQUIRE(callback_first_ts[1] < callback_first_ts[2]);
  REQUIRE(fs::is_empty(cache_dir));
}

void test_timeline_abort_mid_load() {
  TempDir tmp;
  fs::path cache_dir = tmp.path / "cache";
  fs::create_directories(cache_dir);
  ScopedEnv env_cache("COMMA_CACHE", cache_dir.string());

  // Start a tiny local HTTP server that sleeps 3 seconds per request
  fs::path port_file = tmp.path / "port.txt";
  fs::path server_script = tmp.path / "slow_server.py";
  writeFile(server_script,
            "import http.server, socketserver, sys, time\n"
            "class H(http.server.BaseHTTPRequestHandler):\n"
            "  def log_message(self, *a): pass\n"
            "  def do_GET(self):\n"
            "    time.sleep(3.0)\n"
            "    self.send_response(200)\n"
            "    self.send_header('Content-Length', '4')\n"
            "    self.end_headers()\n"
            "    try: self.wfile.write(b'test')\n"
            "    except Exception: pass\n"
            "class S(socketserver.ThreadingMixIn, http.server.HTTPServer):\n"
            "  daemon_threads = True\n"
            "s = S(('127.0.0.1', 0), H)\n"
            "open(sys.argv[1], 'w').write(str(s.server_address[1]))\n"
            "s.serve_forever()\n");

  pid_t srv_pid = fork();
  REQUIRE(srv_pid >= 0);
  if (srv_pid == 0) {
    execlp("python3", "python3", server_script.c_str(), port_file.c_str(), nullptr);
    _exit(1);
  }

  int port = 0;
  const auto wait_deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
  while (std::chrono::steady_clock::now() < wait_deadline) {
    std::ifstream pf(port_file);
    if (pf >> port && port > 0) break;
    std::this_thread::sleep_for(std::chrono::milliseconds(10));
  }
  REQUIRE(port > 0);

  SyntheticRoute route;
  for (int i = 0; i < 10; ++i) {
    route.setQLog(i, "http://127.0.0.1:" + std::to_string(port) + "/seg/" + std::to_string(i) + "/qlog.zst");
  }

  auto t0 = std::chrono::steady_clock::now();
  {
    Timeline tl;
    tl.initialize(route, 0, false, [](std::shared_ptr<LogReader>) {});
    std::this_thread::sleep_for(std::chrono::milliseconds(150));
    // Destructor aborts mid-load
  }
  auto elapsed_ms = std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - t0).count();

  kill(srv_pid, SIGTERM);
  waitpid(srv_pid, nullptr, 0);

  REQUIRE(elapsed_ms < 2000);
  REQUIRE(fs::is_empty(cache_dir));
}

void run_all_tests() {
  test_timeline_matches_sequential_and_single_worker();
  test_timeline_skips_missing_and_corrupt();
  test_timeline_abort_mid_load();
}

}  // namespace

int main() {
  return run_native_test(run_all_tests);
}
