#include "common/tests/native_test.h"
#include "tools/jotpluggler/app.h"
#include "tools/jotpluggler/internal.h"

#include <algorithm>
#include <string>
#include <vector>

namespace {

LogEntry make_log(double mono_time,
                  uint8_t level,
                  std::string source,
                  std::string func,
                  std::string message) {
  LogEntry entry;
  entry.mono_time = mono_time;
  entry.level = level;
  entry.source = std::move(source);
  entry.func = std::move(func);
  entry.message = std::move(message);
  return entry;
}

bool ref_log_matches_search(const LogEntry &entry, std::string_view query) {
  if (query.empty()) return true;
  const std::string needle = lowercase_copy(query);
  const auto contains = [&](std::string_view haystack) {
    return lowercase_copy(haystack).find(needle) != std::string::npos;
  };
  return contains(entry.message) || contains(entry.source) || contains(entry.func);
}

std::vector<std::string> ref_collect_log_sources(const std::vector<LogEntry> &logs) {
  std::vector<std::string> sources;
  for (const LogEntry &entry : logs) {
    if (entry.source.empty()) continue;
    if (std::find(sources.begin(), sources.end(), entry.source) == sources.end()) {
      sources.push_back(entry.source);
    }
  }
  std::sort(sources.begin(), sources.end());
  return sources;
}

std::vector<int> ref_filter_log_indices(const RouteData &route_data, const LogsUiState &logs_state) {
  std::vector<int> indices;
  for (size_t i = 0; i < route_data.logs.size(); ++i) {
    const LogEntry &entry = route_data.logs[i];
    int level_index = 0;
    if (entry.level >= 50) {
      level_index = 4;
    } else if (entry.level >= 40) {
      level_index = 3;
    } else if (entry.level >= 30) {
      level_index = 2;
    } else if (entry.level >= 20) {
      level_index = 1;
    }
    if ((logs_state.enabled_levels_mask & (1u << level_index)) == 0) {
      continue;
    }
    if (!logs_state.all_sources) {
      const auto it = std::find(logs_state.selected_sources.begin(),
                                logs_state.selected_sources.end(),
                                entry.source);
      if (it == logs_state.selected_sources.end()) continue;
    }
    if (!ref_log_matches_search(entry, logs_state.search)) continue;
    indices.push_back(static_cast<int>(i));
  }
  return indices;
}

void assert_cache_parity(const RouteData &route_data, uint64_t generation, LogsUiState *logs_state) {
  const auto &sources = ensure_cached_log_sources(route_data, generation, logs_state);
  const auto &filtered = ensure_cached_filtered_log_indices(route_data, generation, logs_state);
  REQUIRE(sources == ref_collect_log_sources(route_data.logs));
  REQUIRE(filtered == ref_filter_log_indices(route_data, *logs_state));
}

void test_cache_reuse_on_unchanged_frames() {
  RouteData route_data;
  route_data.logs = {
    make_log(1.0, 10, "controlsd.py:10", "step", "Debug tick"),
    make_log(2.0, 20, "plannerd.py:42", "update_plan", "Cruising steady"),
    make_log(3.0, 30, "controlsd.py:10", "check_limits", "Steering torque saturated"),
    make_log(4.0, 40, "", "alert_handler", "Missing source alert"),
    make_log(5.0, 50, "radard.py:88", "publish", "CRITICAL radar timeout"),
  };

  LogsUiState logs_state;
  const auto &sources_1 = ensure_cached_log_sources(route_data, 1, &logs_state);
  const auto &filtered_1 = ensure_cached_filtered_log_indices(route_data, 1, &logs_state);
  REQUIRE(sources_1 == (std::vector<std::string>{"controlsd.py:10", "plannerd.py:42", "radard.py:88"}));
  REQUIRE(filtered_1 == (std::vector<int>{1, 2, 3, 4}));

  const std::string *sources_ptr = sources_1.data();
  const int *filtered_ptr = filtered_1.data();

  // Repeated calls with identical inputs must reuse the cached buffers without reallocation.
  for (int frame = 0; frame < 5; ++frame) {
    const auto &sources_n = ensure_cached_log_sources(route_data, 1, &logs_state);
    const auto &filtered_n = ensure_cached_filtered_log_indices(route_data, 1, &logs_state);
    REQUIRE(&sources_n == &logs_state.cached_sources);
    REQUIRE(&filtered_n == &logs_state.cached_filtered_indices);
    REQUIRE(sources_n.data() == sources_ptr);
    REQUIRE(filtered_n.data() == filtered_ptr);
  }
}

void test_invalidation_on_route_reload_same_count() {
  AppSession session;
  UiState ui_state;
  ui_state.logs.all_sources = false;
  ui_state.logs.selected_sources = {"alpha.py:1", "beta.py:2"};

  RouteData route_a;
  route_a.logs = {
    make_log(1.0, 20, "alpha.py:1", "fn_a", "First route alpha"),
    make_log(2.0, 30, "beta.py:2", "fn_b", "First route beta"),
    make_log(3.0, 40, "alpha.py:1", "fn_c", "First route error"),
  };

  apply_route_data(&session, &ui_state, std::move(route_a));
  const uint64_t gen_a = session.logs_generation;
  REQUIRE(gen_a == 1);

  ui_state.logs.expanded_index = 2;
  assert_cache_parity(session.route_data, session.logs_generation, &ui_state.logs);
  REQUIRE(ui_state.logs.cached_sources == (std::vector<std::string>{"alpha.py:1", "beta.py:2"}));
  REQUIRE(ui_state.logs.cached_filtered_indices == (std::vector<int>{0, 1, 2}));

  // Reload a new route with the exact same number of logs (3) but different sources/content.
  RouteData route_b;
  route_b.logs = {
    make_log(10.0, 20, "beta.py:2", "fn_b", "Second route beta"),
    make_log(11.0, 30, "gamma.py:3", "fn_g", "Second route gamma"),
    make_log(12.0, 40, "gamma.py:3", "fn_g", "Second route gamma error"),
  };

  apply_route_data(&session, &ui_state, std::move(route_b));
  REQUIRE(session.logs_generation == gen_a + 1);
  REQUIRE(ui_state.logs.expanded_index == -1);

  assert_cache_parity(session.route_data, session.logs_generation, &ui_state.logs);
  REQUIRE(ui_state.logs.cached_sources == (std::vector<std::string>{"beta.py:2", "gamma.py:3"}));
  // Stale "alpha.py:1" must be pruned from selected_sources when the source cache rebuilds.
  REQUIRE(ui_state.logs.selected_sources == (std::vector<std::string>{"beta.py:2"}));
  REQUIRE(ui_state.logs.cached_filtered_indices == (std::vector<int>{0}));
}

void test_invalidation_on_stream_append_and_inplace_merge() {
  AppSession session;
  UiState ui_state;
  session.data_mode = SessionDataMode::Stream;

  StreamExtractBatch batch1;
  batch1.logs = {
    make_log(10.0, 20, "stream_a.py:1", "poll", "Initial stream log"),
    make_log(20.0, 30, "stream_b.py:2", "poll", "Second stream log"),
  };
  apply_stream_batch(&session, &ui_state, std::move(batch1));
  const uint64_t gen1 = session.logs_generation;
  REQUIRE(gen1 == 1);
  ui_state.logs.expanded_index = 1;
  assert_cache_parity(session.route_data, session.logs_generation, &ui_state.logs);
  REQUIRE(ui_state.logs.cached_filtered_indices == (std::vector<int>{0, 1}));

  // Empty logs batch must not bump logs_generation.
  StreamExtractBatch empty_batch;
  apply_stream_batch(&session, &ui_state, std::move(empty_batch));
  REQUIRE(session.logs_generation == gen1);
  REQUIRE(ui_state.logs.expanded_index == 1);

  // In-order append bumps logs_generation and updates caches without clearing expanded_index.
  StreamExtractBatch batch2;
  batch2.logs = {
    make_log(30.0, 40, "stream_c.py:3", "check", "Third stream log"),
  };
  apply_stream_batch(&session, &ui_state, std::move(batch2));
  REQUIRE(session.logs_generation == gen1 + 1);
  REQUIRE(ui_state.logs.expanded_index == 1);
  assert_cache_parity(session.route_data, session.logs_generation, &ui_state.logs);
  REQUIRE(ui_state.logs.cached_sources == (std::vector<std::string>{"stream_a.py:1", "stream_b.py:2", "stream_c.py:3"}));
  REQUIRE(ui_state.logs.cached_filtered_indices == (std::vector<int>{0, 1, 2}));

  // Out-of-order append triggers std::inplace_merge, bumps logs_generation, and resets expanded_index.
  StreamExtractBatch batch3;
  batch3.logs = {
    make_log(15.0, 50, "stream_d.py:4", "panic", "Out of order critical log"),
  };
  apply_stream_batch(&session, &ui_state, std::move(batch3));
  REQUIRE(session.logs_generation == gen1 + 2);
  REQUIRE(ui_state.logs.expanded_index == -1);
  REQUIRE(session.route_data.logs[1].source == "stream_d.py:4");

  ui_state.logs.enabled_levels_mask = 0b10000;  // CRITICAL only
  assert_cache_parity(session.route_data, session.logs_generation, &ui_state.logs);
  REQUIRE(ui_state.logs.cached_filtered_indices == (std::vector<int>{1}));
}

void test_invalidation_on_filter_edits_and_parity() {
  RouteData route_data;
  route_data.logs = {
    make_log(1.0, 10, "controlsd.py:10", "step_loop", "Debug frame"),
    make_log(2.0, 20, "controlsd.py:20", "update_state", "Vehicle Engaged"),
    make_log(3.0, 30, "plannerd.py:30", "plan_path", "Path curvature warning"),
    make_log(4.0, 40, "radard.py:40", "radar_check", "Lead Track Lost"),
    make_log(5.0, 50, "manager.py:50", "supervise", "Process CRASHED"),
  };

  LogsUiState logs_state;
  const uint64_t gen = 7;

  // Level mask variations
  for (uint32_t mask : {0b11111u, 0b11110u, 0b11100u, 0b11000u, 0b10000u, 0b00101u, 0u}) {
    logs_state.enabled_levels_mask = mask;
    assert_cache_parity(route_data, gen, &logs_state);
  }

  // Source selection variations
  logs_state.enabled_levels_mask = 0b11111u;
  logs_state.all_sources = false;
  logs_state.selected_sources = {"controlsd.py:20", "radard.py:40"};
  assert_cache_parity(route_data, gen, &logs_state);
  REQUIRE(logs_state.cached_filtered_indices == (std::vector<int>{1, 3}));

  logs_state.selected_sources = {"manager.py:50"};
  assert_cache_parity(route_data, gen, &logs_state);
  REQUIRE(logs_state.cached_filtered_indices == (std::vector<int>{4}));

  logs_state.selected_sources.clear();
  assert_cache_parity(route_data, gen, &logs_state);
  REQUIRE(logs_state.cached_filtered_indices.empty());

  logs_state.all_sources = true;
  assert_cache_parity(route_data, gen, &logs_state);
  REQUIRE(logs_state.cached_filtered_indices.size() == 5);

  // Case-insensitive search across message, source, and func
  for (const std::string &query : {"engaged", "PLANNERD", "SUPERVISE", "CrAsHeD", "nonexistent", ""}) {
    logs_state.search = query;
    assert_cache_parity(route_data, gen, &logs_state);
  }
}

void test_logs_cache_suite() {
  test_cache_reuse_on_unchanged_frames();
  test_invalidation_on_route_reload_same_count();
  test_invalidation_on_stream_append_and_inplace_merge();
  test_invalidation_on_filter_edits_and_parity();
}

}  // namespace

int main() {
  return run_native_test(test_logs_cache_suite);
}
