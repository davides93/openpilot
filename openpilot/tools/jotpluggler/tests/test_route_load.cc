#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <optional>
#include <string>
#include <sys/stat.h>
#include <vector>
#include <zstd.h>

#include "common/tests/native_test.h"
#include "openpilot/cereal/gen/cpp/log.capnp.h"
#include "openpilot/cereal/messaging/messaging.h"
#include "tools/jotpluggler/app.h"
#include "tools/replay/py_tools.h"

namespace fs = std::filesystem;

namespace {

struct TempDir {
  fs::path path;
  TempDir() {
    std::string tmpl = "/tmp/test_route_load_XXXXXX";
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

std::string buildSegmentLog(int seg_idx) {
  std::string raw;
  const uint64_t base_ns = static_cast<uint64_t>(seg_idx) * 60'000'000'000ULL;

  {
    MessageBuilder msg;
    auto evt = msg.initEvent(true);
    evt.setLogMonoTime(base_ns + 1'000'000ULL);
    auto cp = evt.initCarParams();
    cp.setCarFingerprint("TOYOTA_COROLLA_TSS2");
    auto bytes = msg.toBytes();
    raw.append(reinterpret_cast<const char *>(bytes.begin()), bytes.size());
  }

  for (int i = 0; i < 5; ++i) {
    MessageBuilder msg;
    auto evt = msg.initEvent(true);
    evt.setLogMonoTime(base_ns + static_cast<uint64_t>(i + 1) * 1'000'000'000ULL);
    auto cs = evt.initCarState();
    cs.setVEgo(static_cast<float>(seg_idx * 10 + i));
    auto bytes = msg.toBytes();
    raw.append(reinterpret_cast<const char *>(bytes.begin()), bytes.size());
  }

  {
    MessageBuilder msg;
    auto evt = msg.initEvent(true);
    evt.setLogMonoTime(base_ns + 10'000'000'000ULL);
    auto ss = evt.initSelfdriveState();
    ss.setEnabled(seg_idx % 2 == 0);
    auto bytes = msg.toBytes();
    raw.append(reinterpret_cast<const char *>(bytes.begin()), bytes.size());
  }

  return raw;
}

void test_route_load_single_worker_and_segment0_reuse() {
  PyTools::shutdownWorker();
  TempDir tmp;
  fs::path cache_dir = tmp.path / "cache";
  fs::path data_dir = tmp.path / "data";
  fs::path shim_dir = tmp.path / "shim";
  fs::create_directories(cache_dir);
  fs::create_directories(data_dir);
  fs::create_directories(shim_dir);

  const std::string route_id = "2024-01-01--00-00-00";
  constexpr int kNumSegments = 10;
  for (int i = 0; i < kNumSegments; ++i) {
    fs::path seg_dir = data_dir / (route_id + "--" + std::to_string(i));
    fs::create_directories(seg_dir);
    writeFile(seg_dir / "qlog.zst", compressZst(buildSegmentLog(i)));
  }

  const std::string real_python = locateRealPython();
  fs::path count_file = tmp.path / "spawn_count.txt";
  fs::path stdin_log = tmp.path / "worker_stdin.jsonl";
  fs::path shim_path = shim_dir / "python3";
  // Record every python3 spawn and tee worker stdin so we can count exact decompress requests.
  writeFile(shim_path,
            "#!/usr/bin/env bash\n"
            "echo 1 >> \"" + count_file.string() + "\"\n"
            "tee -a \"" + stdin_log.string() + "\" | exec \"" + real_python + "\" \"$@\"\n");
  REQUIRE(chmod(shim_path.c_str(), 0755) == 0);

  ScopedEnv env_cache("COMMA_CACHE", cache_dir.string());
  const char *orig_path = getenv("PATH");
  ScopedEnv env_path("PATH", shim_dir.string() + ":" + (orig_path ? orig_path : ""));

  int downloading_callbacks = 0;
  int parsing_callbacks = 0;
  bool saw_finished = false;
  RouteData route_data = load_route_data(
      route_id,
      data_dir.string(),
      "",
      false,
      [&](const RouteLoadProgress &p) {
        if (p.stage == RouteLoadStage::DownloadingSegment) ++downloading_callbacks;
        if (p.stage == RouteLoadStage::ParsingSegment) ++parsing_callbacks;
        if (p.stage == RouteLoadStage::Finished) saw_finished = true;
      });

  REQUIRE(saw_finished);
  REQUIRE(downloading_callbacks == kNumSegments);
  REQUIRE(parsing_callbacks == kNumSegments);
  REQUIRE(route_data.car_fingerprint == "TOYOTA_COROLLA_TSS2");
  REQUIRE(!route_data.dbc_name.empty());

  // Verify extracted vEgo series contains all 5 samples per segment across all 10 segments
  const RouteSeries *v_ego = nullptr;
  for (const RouteSeries &s : route_data.series) {
    if (s.path == "/carState/vEgo") {
      v_ego = &s;
      break;
    }
  }
  REQUIRE(v_ego != nullptr);
  REQUIRE(v_ego->values.size() == static_cast<size_t>(kNumSegments * 5));
  REQUIRE(v_ego->values.front() == 0.0);
  REQUIRE(v_ego->values.back() == 94.0);

  // Regression check 1: exactly 1 persistent Python worker spawned for the entire route load
  int spawn_count = 0;
  {
    std::ifstream cf(count_file);
    std::string line;
    while (std::getline(cf, line)) {
      if (!line.empty()) ++spawn_count;
    }
  }
  REQUIRE(spawn_count == 1);

  // Regression check 2: segment 0 is NOT loaded twice (10 decompress requests total, seg 0 appears once)
  int total_decompress = 0;
  int seg0_decompress = 0;
  const std::string seg0_marker = route_id + "--0/qlog.zst";
  {
    std::ifstream sf(stdin_log);
    std::string line;
    while (std::getline(sf, line)) {
      if (line.find("\"op\": \"decompress\"") != std::string::npos ||
          line.find("\"op\":\"decompress\"") != std::string::npos) {
        ++total_decompress;
        if (line.find(seg0_marker) != std::string::npos) {
          ++seg0_decompress;
        }
      }
    }
  }
  REQUIRE(total_decompress == kNumSegments);
  REQUIRE(seg0_decompress == 1);

  REQUIRE(fs::is_empty(cache_dir));
  PyTools::shutdownWorker();
}

void run_all_tests() {
  test_route_load_single_worker_and_segment0_reuse();
}

}  // namespace

int main() {
  return run_native_test(run_all_tests);
}
