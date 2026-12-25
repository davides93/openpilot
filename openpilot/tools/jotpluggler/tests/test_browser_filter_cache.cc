#include "tools/jotpluggler/app.h"
#include "tools/jotpluggler/internal.h"

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <string>
#include <vector>

namespace {

int g_failures = 0;

void check(bool cond, const char *expr, int line) {
  if (!cond) {
    std::fprintf(stderr, "FAIL (line %d): %s\n", line, expr);
    ++g_failures;
  }
}

#define CHECK(expr) check((expr), #expr, __LINE__)

bool ref_path_matches_filter(const std::string &path, const std::string &lower_filter) {
  if (lower_filter.empty()) return true;
  return lowercase_copy(path).find(lower_filter) != std::string::npos;
}

bool ref_browser_node_matches(const BrowserNode &node, const std::string &lower_filter) {
  if (lower_filter.empty()) return true;
  if (!node.full_path.empty() && ref_path_matches_filter(node.full_path, lower_filter)) {
    return true;
  }
  for (const BrowserNode &child : node.children) {
    if (ref_browser_node_matches(child, lower_filter)) return true;
  }
  return false;
}

void ref_collect_visible_leaf_paths(const BrowserNode &node,
                                    const std::string &lower_filter,
                                    std::vector<std::string> *out) {
  if (!ref_browser_node_matches(node, lower_filter)) {
    return;
  }
  if (node.children.empty()) {
    if (!node.full_path.empty()) {
      out->push_back(node.full_path);
    }
    return;
  }
  for (const BrowserNode &child : node.children) {
    ref_collect_visible_leaf_paths(child, lower_filter, out);
  }
}

size_t ref_simulate_draw_node(const BrowserNode &node, const std::string &lower_filter, bool expanded) {
  if (!ref_browser_node_matches(node, lower_filter)) {
    return 0;
  }
  size_t drawn = 1;
  if (expanded && !node.children.empty()) {
    for (const BrowserNode &child : node.children) {
      drawn += ref_simulate_draw_node(child, lower_filter, expanded);
    }
  }
  return drawn;
}

size_t cached_simulate_draw_node(const BrowserNode &node, bool expanded) {
  if (!node.matches_filter) {
    return 0;
  }
  size_t drawn = 1;
  if (expanded && !node.children.empty()) {
    for (const BrowserNode &child : node.children) {
      drawn += cached_simulate_draw_node(child, expanded);
    }
  }
  return drawn;
}

void check_node_parity(const BrowserNode &node, const std::string &lower_filter) {
  CHECK(node.lower_full_path == lowercase_copy(node.full_path));
  CHECK(node.matches_filter == ref_browser_node_matches(node, lower_filter));
  for (const BrowserNode &child : node.children) {
    check_node_parity(child, lower_filter);
  }
}

void assert_filter_parity(AppSession *session, const UiState &state) {
  const std::vector<std::string> &cached = update_browser_filter_cache(session, &state);
  const std::string lower_filter = lowercase_copy(state.browser_filter);

  std::vector<std::string> expected;
  for (const BrowserNode &node : session->browser_nodes) {
    check_node_parity(node, lower_filter);
    ref_collect_visible_leaf_paths(node, lower_filter, &expected);
  }
  CHECK(cached == expected);
  CHECK(session->browser_filter_cache.valid);
  CHECK(session->browser_filter_cache.cached_raw_filter == state.browser_filter);
  CHECK(session->browser_filter_cache.cached_lower_filter == lower_filter);
  CHECK(session->browser_filter_cache.cached_tree_generation == session->browser_tree_generation);
}

void test_filter_match_equivalence_and_ordering() {
  AppSession session;
  UiState state;

  // Empty route must produce empty visible_paths.
  rebuild_browser_nodes(&session, &state);
  CHECK(session.browser_tree_generation == 1);
  assert_filter_parity(&session, state);
  CHECK(session.browser_filter_cache.cached_visible_paths.empty());

  // Populate mixed-case hierarchy, including a path that is both an internal node and a path.
  session.route_data.paths = {
    "/carState/vEgo",
    "/carState/aEgo",
    "/carState/steeringAngleDeg",
    "/carControl/actuators/accel",
    "/carControl/actuators/steer",
    "/controlsState/enabled",
    "/shared",
    "/shared/alpha",
    "/shared/Beta",
    "/zebraLeaf",
  };
  rebuild_browser_nodes(&session, &state);
  CHECK(session.browser_tree_generation == 2);

  // Empty filter: directories come before leaves, alphabetical within each group.
  state.browser_filter.clear();
  assert_filter_parity(&session, state);
  const std::vector<std::string> expected_all = {
    "/carControl/actuators/accel",
    "/carControl/actuators/steer",
    "/carState/aEgo",
    "/carState/steeringAngleDeg",
    "/carState/vEgo",
    "/controlsState/enabled",
    "/shared/Beta",
    "/shared/alpha",
    "/zebraLeaf",
  };
  CHECK(session.browser_filter_cache.cached_visible_paths == expected_all);

  // Case-insensitive substring queries, sparse queries, and non-matching queries.
  const std::vector<std::string> filters = {
    "ego",
    "EGO",
    "CarState",
    "steer",
    "ACTUATORS/ACCEL",
    "beta",
    "shared",
    "nonexistent_signal_xyz",
    "",
  };
  for (const std::string &f : filters) {
    state.browser_filter = f;
    assert_filter_parity(&session, state);
  }
  CHECK(session.browser_filter_cache.cached_visible_paths == expected_all);
}

void test_shift_click_range_selection() {
  AppSession session;
  UiState state;
  session.route_data.paths = {
    "/carControl/actuators/accel",
    "/carControl/actuators/steer",
    "/carState/aEgo",
    "/carState/steeringAngleDeg",
    "/carState/vEgo",
    "/controlsState/enabled",
  };
  rebuild_browser_nodes(&session, &state);

  // Full list range selection (forward and backward).
  state.browser_filter.clear();
  const std::vector<std::string> &all_visible = update_browser_filter_cache(&session, &state);
  state.browser_selection_anchor = "/carControl/actuators/steer";
  select_browser_range(&state, all_visible, "/carState/steeringAngleDeg");
  CHECK(state.selected_browser_paths == (std::vector<std::string>{
    "/carControl/actuators/steer",
    "/carState/aEgo",
    "/carState/steeringAngleDeg",
  }));
  CHECK(state.selected_browser_path == "/carState/steeringAngleDeg");

  // Backward selection from anchor to earlier path.
  state.browser_selection_anchor = "/carState/vEgo";
  select_browser_range(&state, all_visible, "/carState/aEgo");
  CHECK(state.selected_browser_paths == (std::vector<std::string>{
    "/carState/aEgo",
    "/carState/steeringAngleDeg",
    "/carState/vEgo",
  }));
  CHECK(state.selected_browser_path == "/carState/aEgo");

  // Filtered range selection: only visible filtered items are included.
  state.browser_filter = "steer";
  const std::vector<std::string> &filtered_visible = update_browser_filter_cache(&session, &state);
  CHECK(filtered_visible == (std::vector<std::string>{
    "/carControl/actuators/steer",
    "/carState/steeringAngleDeg",
  }));
  state.browser_selection_anchor = "/carControl/actuators/steer";
  select_browser_range(&state, filtered_visible, "/carState/steeringAngleDeg");
  CHECK(state.selected_browser_paths == (std::vector<std::string>{
    "/carControl/actuators/steer",
    "/carState/steeringAngleDeg",
  }));

  // Anchor not in current filtered visible_paths falls back to single selection.
  state.browser_selection_anchor = "/controlsState/enabled";
  select_browser_range(&state, filtered_visible, "/carState/steeringAngleDeg");
  CHECK(state.selected_browser_paths == (std::vector<std::string>{"/carState/steeringAngleDeg"}));
  CHECK(state.browser_selection_anchor == "/carState/steeringAngleDeg");
}

void test_invalidation_on_rebuild_deprecated_and_stream() {
  AppSession session;
  UiState state;
  state.show_deprecated_fields = false;
  session.route_data.paths = {
    "/carState/vEgo",
    "/carState/vEgoDEPRECATED",
    "/deprecated/oldSignal",
    "/controlsState/enabled",
  };
  rebuild_browser_nodes(&session, &state);
  const uint64_t gen1 = session.browser_tree_generation;
  const uint64_t data_gen_before = session.data_generation;

  state.browser_filter = "ego";
  assert_filter_parity(&session, state);
  CHECK(session.browser_filter_cache.cached_visible_paths == (std::vector<std::string>{"/carState/vEgo"}));

  // Toggling show_deprecated_fields rebuilds browser_nodes without changing data_generation.
  state.show_deprecated_fields = true;
  rebuild_browser_nodes(&session, &state);
  CHECK(session.browser_tree_generation == gen1 + 1);
  CHECK(session.data_generation == data_gen_before);
  assert_filter_parity(&session, state);
  CHECK(session.browser_filter_cache.cached_visible_paths == (std::vector<std::string>{
    "/carState/vEgo",
    "/carState/vEgoDEPRECATED",
  }));

  // Toggling back off removes deprecated paths from cached_visible_paths.
  state.show_deprecated_fields = false;
  rebuild_browser_nodes(&session, &state);
  CHECK(session.browser_tree_generation == gen1 + 2);
  assert_filter_parity(&session, state);
  CHECK(session.browser_filter_cache.cached_visible_paths == (std::vector<std::string>{"/carState/vEgo"}));

  // Streaming path update via apply_stream_batch rebuilds browser_nodes and invalidates cache.
  const uint64_t gen_before_stream = session.browser_tree_generation;
  StreamExtractBatch batch;
  RouteSeries streamed;
  streamed.path = "/carState/aEgo";
  streamed.times = {1.0, 2.0};
  streamed.values = {0.5, 0.7};
  batch.series.push_back(std::move(streamed));
  apply_stream_batch(&session, &state, std::move(batch));
  CHECK(session.browser_tree_generation > gen_before_stream);
  assert_filter_parity(&session, state);
  CHECK(session.browser_filter_cache.cached_visible_paths == (std::vector<std::string>{
    "/carState/aEgo",
    "/carState/vEgo",
  }));
}

void test_zero_work_on_steady_state_frames() {
  AppSession session;
  UiState state;
  session.route_data.paths = {
    "/carState/vEgo",
    "/carState/aEgo",
    "/controlsState/enabled",
  };
  rebuild_browser_nodes(&session, &state);
  state.browser_filter = "ego";

  const std::vector<std::string> &first = update_browser_filter_cache(&session, &state);
  CHECK(first.size() == 2);
  const std::string *data_ptr = first.data();

  // White-box check: flip a node's matches_filter sentinel; a steady-state cache hit
  // must return immediately without touching browser_nodes or reallocating cached_visible_paths.
  CHECK(!session.browser_nodes.empty());
  const bool original_flag = session.browser_nodes[0].matches_filter;
  session.browser_nodes[0].matches_filter = !original_flag;

  for (int frame = 0; frame < 10; ++frame) {
    const std::vector<std::string> &again = update_browser_filter_cache(&session, &state);
    CHECK(&again == &session.browser_filter_cache.cached_visible_paths);
    CHECK(again.data() == data_ptr);
    CHECK(session.browser_nodes[0].matches_filter == !original_flag);
  }

  // Changing the filter invalidates the cache and restores the true matches_filter value.
  state.browser_filter = "EGO";
  assert_filter_parity(&session, state);
  CHECK(session.browser_nodes[0].matches_filter == original_flag);
}

std::vector<std::string> make_5000_signal_hierarchy() {
  std::vector<std::string> paths;
  paths.reserve(5000);
  // Depth-4 hierarchy: 10 roots x 10 groups x 10 subgroups x 5 leaves = 5,000 signals.
  for (int r = 0; r < 10; ++r) {
    for (int g = 0; g < 10; ++g) {
      for (int s = 0; s < 10; ++s) {
        for (int l = 0; l < 5; ++l) {
          paths.push_back("/RootService" + std::to_string(r)
                          + "/GroupModule" + std::to_string(g)
                          + "/SubChannel" + std::to_string(s)
                          + "/SignalValue" + std::to_string(l));
        }
      }
    }
  }
  return paths;
}

struct BenchRow {
  const char *name = "";
  double baseline_ms = 0.0;
  double cached_steady_ms = 0.0;
  double cached_edit_ms = 0.0;
};

BenchRow run_benchmark_case(const char *name,
                            AppSession *session,
                            UiState *state,
                            const std::string &filter,
                            bool expanded,
                            int frames) {
  volatile size_t sink = 0;

  // Baseline: uncached lowercase_copy + collect_visible_leaf_paths + draw traversal.
  const auto t_base_0 = std::chrono::steady_clock::now();
  for (int f = 0; f < frames; ++f) {
    const std::string lower = lowercase_copy(filter);
    std::vector<std::string> visible;
    for (const BrowserNode &node : session->browser_nodes) {
      ref_collect_visible_leaf_paths(node, lower, &visible);
    }
    sink += visible.size();
    for (const BrowserNode &node : session->browser_nodes) {
      sink += ref_simulate_draw_node(node, lower, expanded);
    }
  }
  const auto t_base_1 = std::chrono::steady_clock::now();

  // Warm up cache once, then measure steady-state frames.
  state->browser_filter = filter;
  (void)update_browser_filter_cache(session, state);

  const auto t_steady_0 = std::chrono::steady_clock::now();
  for (int f = 0; f < frames; ++f) {
    const std::vector<std::string> &visible = update_browser_filter_cache(session, state);
    sink += visible.size();
    for (const BrowserNode &node : session->browser_nodes) {
      sink += cached_simulate_draw_node(node, expanded);
    }
  }
  const auto t_steady_1 = std::chrono::steady_clock::now();

  // Measure filter-edit frames (cache miss every frame using precomputed lower_full_path).
  const std::string alt_filter = filter.empty() ? "signalvalue0" : (filter + "0");
  const auto t_edit_0 = std::chrono::steady_clock::now();
  for (int f = 0; f < frames; ++f) {
    state->browser_filter = (f % 2 == 0) ? filter : alt_filter;
    const std::vector<std::string> &visible = update_browser_filter_cache(session, state);
    sink += visible.size();
    for (const BrowserNode &node : session->browser_nodes) {
      sink += cached_simulate_draw_node(node, expanded);
    }
  }
  const auto t_edit_1 = std::chrono::steady_clock::now();
  (void)sink;

  BenchRow row;
  row.name = name;
  row.baseline_ms = std::chrono::duration<double, std::milli>(t_base_1 - t_base_0).count() / frames;
  row.cached_steady_ms = std::chrono::duration<double, std::milli>(t_steady_1 - t_steady_0).count() / frames;
  row.cached_edit_ms = std::chrono::duration<double, std::milli>(t_edit_1 - t_edit_0).count() / frames;
  return row;
}

}  // namespace

int main(int argc, char **argv) {
  bool run_bench = false;
  for (int i = 1; i < argc; ++i) {
    if (std::string(argv[i]) == "--bench") {
      run_bench = true;
    }
  }

  test_filter_match_equivalence_and_ordering();
  test_shift_click_range_selection();
  test_invalidation_on_rebuild_deprecated_and_stream();
  test_zero_work_on_steady_state_frames();

  AppSession bench_session;
  UiState bench_state;
  bench_session.route_data.paths = make_5000_signal_hierarchy();
  rebuild_browser_nodes(&bench_session, &bench_state);

  if (run_bench) {
    const std::vector<BenchRow> rows = {
      run_benchmark_case("idle_empty", &bench_session, &bench_state, "", false, 120),
      run_benchmark_case("collapsed_sparse", &bench_session, &bench_state, "subchannel7/signalvalue3", false, 120),
      run_benchmark_case("expanded_sparse", &bench_session, &bench_state, "subchannel7/signalvalue3", true, 120),
      run_benchmark_case("no_match", &bench_session, &bench_state, "does_not_match_anything", true, 120),
    };
    std::printf("%-18s | %11s | %13s | %12s | %8s\n",
                "Scenario (5000)", "Baseline ms", "Steady ms", "Edit-miss ms", "Speedup");
    std::printf("-------------------+-------------+---------------+--------------+---------\n");
    for (const BenchRow &r : rows) {
      const double speedup = r.cached_steady_ms > 0.0 ? (r.baseline_ms / r.cached_steady_ms) : 0.0;
      std::printf("%-18s | %11.4f | %13.5f | %12.4f | %7.1fx\n",
                  r.name, r.baseline_ms, r.cached_steady_ms, r.cached_edit_ms, speedup);
      CHECK(r.cached_steady_ms < 0.05);
      CHECK(r.cached_steady_ms * 10.0 < r.baseline_ms);
    }
  } else {
    const BenchRow r = run_benchmark_case("expanded_sparse", &bench_session, &bench_state, "subchannel7/signalvalue3", true, 30);
    CHECK(r.cached_steady_ms < 0.05);
    CHECK(r.cached_steady_ms * 10.0 < r.baseline_ms);
  }

  if (g_failures > 0) {
    std::fprintf(stderr, "%d test check(s) FAILED\n", g_failures);
    return 1;
  }
  std::printf("All browser filter cache tests PASSED\n");
  return 0;
}
