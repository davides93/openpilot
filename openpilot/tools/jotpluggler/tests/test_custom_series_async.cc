#include "tools/jotpluggler/internal.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <iostream>
#include <set>
#include <signal.h>
#include <string>
#include <thread>
#include <vector>

namespace fs = std::filesystem;

namespace {

int g_failures = 0;

void check(bool cond, const char *expr, int line) {
  if (!cond) {
    std::fprintf(stderr, "FAIL (line %d): %s\n", line, expr);
    ++g_failures;
  }
}

void check_near(double actual, double expected, double tol, const char *label, int line) {
  if (!std::isfinite(actual) || !std::isfinite(expected) || std::abs(actual - expected) > tol) {
    std::fprintf(stderr, "FAIL (line %d): %s actual=%.12g expected=%.12g (tol=%.3g)\n",
                 line, label, actual, expected, tol);
    ++g_failures;
  }
}

#define CHECK(expr) check((expr), #expr, __LINE__)
#define CHECK_NEAR(a, b, tol) check_near((a), (b), (tol), #a " ~= " #b, __LINE__)

RouteSeries make_series(const std::string &path, size_t count, double offset, double scale = 1.0) {
  RouteSeries s;
  s.path = path;
  s.times.resize(count);
  s.values.resize(count);
  for (size_t i = 0; i < count; ++i) {
    const double t = static_cast<double>(i) * 0.02;
    s.times[i] = t;
    s.values[i] = offset + scale * (1.0 + 0.1 * std::sin(t));
  }
  return s;
}

RouteData make_route_for_layout(const SketchLayout &layout, size_t samples_per_series) {
  std::set<std::string> all_paths;
  for (const WorkspaceTab &tab : layout.tabs) {
    for (const Pane &pane : tab.panes) {
      for (const Curve &curve : pane.curves) {
        if (!curve.name.empty() && curve.name.front() == '/') {
          all_paths.insert(curve.name);
        }
        if (curve.custom_python.has_value()) {
          if (!curve.custom_python->linked_source.empty()) {
            all_paths.insert(curve.custom_python->linked_source);
          }
          for (const std::string &p : curve.custom_python->additional_sources) {
            if (!p.empty()) all_paths.insert(p);
          }
        }
      }
    }
  }

  RouteData rd;
  int idx = 0;
  for (const std::string &path : all_paths) {
    if (path == "/carState/vEgo") {
      rd.series.push_back(make_series(path, samples_per_series, 15.0, 2.0));
    } else if (path == "/carControl/enabled") {
      RouteSeries s = make_series(path, samples_per_series, 1.0, 0.0);
      rd.series.push_back(std::move(s));
    } else if (path == "/carState/steeringPressed" || path == "/carState/brakePressed" || path == "/carState/gasPressed") {
      RouteSeries s = make_series(path, samples_per_series, 0.0, 0.0);
      rd.series.push_back(std::move(s));
    } else {
      rd.series.push_back(make_series(path, samples_per_series, 0.5 + 0.1 * idx, 0.2));
    }
    rd.paths.push_back(path);
    ++idx;
  }
  rd.has_time_range = !rd.series.empty();
  rd.x_min = 0.0;
  rd.x_max = static_cast<double>(samples_per_series - 1) * 0.02;
  return rd;
}

double median_ms(std::vector<double> values) {
  std::sort(values.begin(), values.end());
  return values[values.size() / 2];
}

void test_tuning_layout_nonblocking_and_warm_latency() {
  const fs::path tuning_path = repo_root() / "openpilot" / "tools" / "jotpluggler" / "layouts" / "tuning.json";
  AppSession session;
  UiState state;
  session.layout = load_sketch_layout(tuning_path);
  session.layout_custom_python_trusted = true;
  session.route_data = make_route_for_layout(session.layout, 500);
  rebuild_route_index(&session);

  // Warmup refresh (spawns the persistent worker once).
  refresh_all_custom_curves(&session, &state);
  flush_async_custom_curves(&session, &state);

  CHECK(session.custom_series_evaluator != nullptr);
  CHECK(session.custom_series_evaluator->workerSpawnCount() == 1);
  CHECK(!state.open_error_popup);

  int populated_custom = 0;
  for (const WorkspaceTab &tab : session.layout.tabs) {
    for (const Pane &pane : tab.panes) {
      for (const Curve &curve : pane.curves) {
        if (curve.custom_python.has_value()) {
          CHECK(curve.runtime_error_message.empty());
          CHECK(curve.xs.size() == 500);
          CHECK(curve.ys.size() == 500);
          ++populated_custom;
        }
      }
    }
  }
  CHECK(populated_custom == 8);

  // Measure 5 warm refreshes: UI-thread enqueue and full end-to-end latency.
  std::vector<double> enqueue_times_ms;
  std::vector<double> total_times_ms;
  for (int i = 0; i < 5; ++i) {
    const auto t0 = std::chrono::steady_clock::now();
    refresh_all_custom_curves(&session, &state);
    const auto t1 = std::chrono::steady_clock::now();
    flush_async_custom_curves(&session, &state);
    const auto t2 = std::chrono::steady_clock::now();

    enqueue_times_ms.push_back(std::chrono::duration<double, std::milli>(t1 - t0).count());
    total_times_ms.push_back(std::chrono::duration<double, std::milli>(t2 - t0).count());
  }

  const double med_enqueue = median_ms(enqueue_times_ms);
  const double med_total = median_ms(total_times_ms);
  std::printf("tuning.json (8 curves, 500 samples): enqueue median=%.3f ms, warm end-to-end median=%.2f ms, spawns=%llu\n",
              med_enqueue, med_total, static_cast<unsigned long long>(session.custom_series_evaluator->workerSpawnCount()));

  CHECK(session.custom_series_evaluator->workerSpawnCount() == 1);
  CHECK(med_enqueue < 2.0);
  CHECK(med_total < 100.0);
}

void test_active_tab_prioritization() {
  AppSession session;
  UiState state;
  session.layout_custom_python_trusted = true;
  session.route_data.series.push_back(make_series("/sig/a", 200, 1.0));
  session.route_data.paths = {"/sig/a"};
  session.route_data.has_time_range = true;
  session.route_data.x_min = 0.0;
  session.route_data.x_max = 4.0;
  rebuild_route_index(&session);

  WorkspaceTab tab0;
  tab0.tab_name = "Inactive";
  Pane pane0;
  Curve c0;
  c0.name = "inactive_curve";
  c0.custom_python = CustomPythonSeries{
    .linked_source = "/sig/a",
    .function_code = "acc = 0.0\nfor i in range(4000000):\n    acc += i * 1e-9\nreturn value + acc",
  };
  pane0.curves.push_back(c0);
  tab0.panes.push_back(pane0);

  WorkspaceTab tab1;
  tab1.tab_name = "Active";
  Pane pane1;
  Curve c1;
  c1.name = "active_curve";
  c1.custom_python = CustomPythonSeries{
    .linked_source = "/sig/a",
    .function_code = "return value * 2.0",
  };
  pane1.curves.push_back(c1);
  tab1.panes.push_back(pane1);

  session.layout.tabs = {tab0, tab1};
  state.active_tab_index = 1;

  // Warm up worker first so startup overhead does not skew timing.
  session.custom_series_evaluator = std::make_unique<AsyncCustomSeriesEvaluator>();
  refresh_all_custom_curves(&session, &state);
  flush_async_custom_curves(&session, &state);

  // Clear curve samples and re-trigger refresh; verify priority batch arrives first.
  session.layout.tabs[0].panes[0].curves[0].xs.clear();
  session.layout.tabs[0].panes[0].curves[0].ys.clear();
  session.layout.tabs[1].panes[0].curves[0].xs.clear();
  session.layout.tabs[1].panes[0].curves[0].ys.clear();

  refresh_all_custom_curves(&session, &state);

  bool saw_active_before_inactive = false;
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
  while (std::chrono::steady_clock::now() < deadline) {
    poll_async_custom_curves(&session, &state);
    const bool active_done = !session.layout.tabs[1].panes[0].curves[0].xs.empty();
    const bool inactive_done = !session.layout.tabs[0].panes[0].curves[0].xs.empty();
    if (active_done && !inactive_done) {
      saw_active_before_inactive = true;
    }
    if (active_done && inactive_done) {
      break;
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(1));
  }
  CHECK(!session.layout.tabs[1].panes[0].curves[0].xs.empty());
  CHECK(!session.layout.tabs[0].panes[0].curves[0].xs.empty());
  CHECK(saw_active_before_inactive);
}

void test_request_coalescing() {
  AppSession session;
  UiState state;
  session.layout_custom_python_trusted = true;
  session.route_data.series.push_back(make_series("/sig/a", 200, 1.0, 0.0));
  session.route_data.paths = {"/sig/a"};
  session.route_data.has_time_range = true;
  session.route_data.x_min = 0.0;
  session.route_data.x_max = 4.0;
  rebuild_route_index(&session);

  WorkspaceTab tab;
  tab.tab_name = "Main";
  Pane pane;
  Curve c;
  c.name = "coalesce_curve";
  c.custom_python = CustomPythonSeries{
    .linked_source = "/sig/a",
    .function_code = "s = 0.0\nfor i in range(60000):\n    s += 0.0\nreturn value + s",
  };
  pane.curves.push_back(c);
  tab.panes.push_back(pane);
  session.layout.tabs = {tab};

  // Warm up worker.
  refresh_all_custom_curves(&session, &state);
  flush_async_custom_curves(&session, &state);

  const uint64_t coalesced_before = session.custom_series_evaluator->coalescedRefreshCount();
  for (int k = 1; k <= 8; ++k) {
    std::fill(session.route_data.series[0].values.begin(),
              session.route_data.series[0].values.end(),
              static_cast<double>(k * 10));
    refresh_all_custom_curves(&session, &state);
  }
  flush_async_custom_curves(&session, &state);

  CHECK(session.custom_series_evaluator->coalescedRefreshCount() > coalesced_before);
  CHECK(!session.layout.tabs[0].panes[0].curves[0].ys.empty());
  CHECK_NEAR(session.layout.tabs[0].panes[0].curves[0].ys[0], 80.0, 1e-9);
}

void test_stale_result_discarded_on_spec_and_trust_change() {
  AppSession session;
  UiState state;
  session.layout_custom_python_trusted = true;
  session.route_data.series.push_back(make_series("/sig/a", 200, 5.0, 0.0));
  session.route_data.paths = {"/sig/a"};
  session.route_data.has_time_range = true;
  session.route_data.x_min = 0.0;
  session.route_data.x_max = 4.0;
  rebuild_route_index(&session);

  WorkspaceTab tab;
  Pane pane;
  Curve c;
  c.name = "stale_curve";
  c.custom_python = CustomPythonSeries{
    .linked_source = "/sig/a",
    .function_code = "s = 0.0\nfor i in range(60000):\n    s += 0.0\nreturn value * 2.0 + s",
  };
  pane.curves.push_back(c);
  tab.panes.push_back(pane);
  session.layout.tabs = {tab};

  // Enqueue refresh, then immediately mutate curve spec before polling.
  refresh_all_custom_curves(&session, &state);
  session.layout.tabs[0].panes[0].curves[0].custom_python->function_code = "return value * 9.0";
  session.layout.tabs[0].panes[0].curves[0].ys = {42.0, 42.0};
  session.layout.tabs[0].panes[0].curves[0].xs = {0.0, 1.0};

  flush_async_custom_curves(&session, &state);
  // Stale result (value * 2.0 = 10.0) must not overwrite newer curve.
  CHECK(session.layout.tabs[0].panes[0].curves[0].ys.size() == 2);
  CHECK_NEAR(session.layout.tabs[0].panes[0].curves[0].ys[0], 42.0, 1e-9);

  // Now test untrusted gating: results must not apply when trust becomes false.
  session.layout.tabs[0].panes[0].curves[0].custom_python->function_code = "return value * 3.0";
  refresh_all_custom_curves(&session, &state);
  session.layout_custom_python_trusted = false;
  flush_async_custom_curves(&session, &state);
  CHECK(session.layout.tabs[0].panes[0].curves[0].ys.size() == 2);
  CHECK_NEAR(session.layout.tabs[0].panes[0].curves[0].ys[0], 42.0, 1e-9);
}

void test_worker_crash_and_timeout_recovery() {
  AppSession session;
  UiState state;
  session.layout_custom_python_trusted = true;
  session.route_data.series.push_back(make_series("/sig/a", 100, 3.0, 0.0));
  session.route_data.paths = {"/sig/a"};
  session.route_data.has_time_range = true;
  session.route_data.x_min = 0.0;
  session.route_data.x_max = 2.0;
  rebuild_route_index(&session);

  WorkspaceTab tab;
  Pane pane;
  Curve c;
  c.name = "recover_curve";
  c.custom_python = CustomPythonSeries{
    .linked_source = "/sig/a",
    .function_code = "return value * 4.0",
  };
  pane.curves.push_back(c);
  tab.panes.push_back(pane);
  session.layout.tabs = {tab};

  refresh_all_custom_curves(&session, &state);
  flush_async_custom_curves(&session, &state);
  CHECK(session.layout.tabs[0].panes[0].curves[0].ys.size() == 100);
  CHECK_NEAR(session.layout.tabs[0].panes[0].curves[0].ys[0], 12.0, 1e-9);

  // 1. Crash recovery: kill the worker process with SIGKILL and verify automatic respawn + retry.
  const int pid_before = session.custom_series_evaluator->workerPid();
  const uint64_t spawns_before = session.custom_series_evaluator->workerSpawnCount();
  CHECK(pid_before > 0);
  ::kill(static_cast<pid_t>(pid_before), SIGKILL);
  std::this_thread::sleep_for(std::chrono::milliseconds(50));

  session.layout.tabs[0].panes[0].curves[0].custom_python->function_code = "return value * 5.0";
  refresh_all_custom_curves(&session, &state);
  flush_async_custom_curves(&session, &state);

  CHECK(session.custom_series_evaluator->workerSpawnCount() > spawns_before);
  CHECK(session.custom_series_evaluator->workerPid() > 0);
  CHECK(session.custom_series_evaluator->workerPid() != pid_before);
  CHECK(session.layout.tabs[0].panes[0].curves[0].runtime_error_message.empty());
  CHECK_NEAR(session.layout.tabs[0].panes[0].curves[0].ys[0], 15.0, 1e-9);

  // 2. Timeout recovery: hung curve times out without freezing main thread, then next valid curve works.
  session.custom_series_evaluator->setRequestTimeoutMs(250);
  session.layout.tabs[0].panes[0].curves[0].custom_python->function_code = "while True:\n    pass\nreturn value";
  const auto t0 = std::chrono::steady_clock::now();
  refresh_all_custom_curves(&session, &state);
  const double enqueue_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
  CHECK(enqueue_ms < 5.0);

  flush_async_custom_curves(&session, &state);
  CHECK(session.layout.tabs[0].panes[0].curves[0].ys.empty());
  CHECK(session.layout.tabs[0].panes[0].curves[0].runtime_error_message.find("timed out") != std::string::npos);

  // Restore timeout and verify freshly respawned worker evaluates a normal curve.
  session.custom_series_evaluator->setRequestTimeoutMs(5000);
  state.open_error_popup = false;
  session.layout.tabs[0].panes[0].curves[0].custom_python->function_code = "return value * 7.0";
  refresh_all_custom_curves(&session, &state);
  flush_async_custom_curves(&session, &state);
  CHECK(session.layout.tabs[0].panes[0].curves[0].runtime_error_message.empty());
  CHECK(session.layout.tabs[0].panes[0].curves[0].ys.size() == 100);
  CHECK_NEAR(session.layout.tabs[0].panes[0].curves[0].ys[0], 21.0, 1e-9);
}

void test_untrusted_and_stream_missing_series_guardrails() {
  AppSession session;
  UiState state;
  session.layout_custom_python_trusted = false;
  session.route_data.series.push_back(make_series("/sig/a", 50, 1.0));
  session.route_data.paths = {"/sig/a"};
  session.route_data.has_time_range = true;
  rebuild_route_index(&session);

  WorkspaceTab tab;
  Pane pane;
  Curve c;
  c.name = "untrusted_curve";
  c.custom_python = CustomPythonSeries{.linked_source = "/sig/a", .function_code = "return value"};
  pane.curves.push_back(c);
  tab.panes.push_back(pane);
  session.layout.tabs = {tab};

  refresh_all_custom_curves(&session, &state);
  CHECK(session.custom_series_evaluator == nullptr);
  CHECK(session.layout.tabs[0].panes[0].curves[0].runtime_error_message
        == "Custom Python execution disabled until external layout is trusted.");

  // Stream mode missing series must not trigger error popup.
  session.layout_custom_python_trusted = true;
  session.data_mode = SessionDataMode::Stream;
  session.layout.tabs[0].panes[0].curves[0].custom_python->linked_source = "/missing/series";
  refresh_all_custom_curves(&session, &state);
  CHECK(!state.open_error_popup);
  CHECK(session.layout.tabs[0].panes[0].curves[0].runtime_error_message == "Missing route series /missing/series");
}

void test_async_editor_preview_and_apply() {
  AppSession session;
  UiState state;
  session.route_data.series.push_back(make_series("/sig/a", 100, 2.0, 0.0));
  session.route_data.paths = {"/sig/a"};
  session.route_data.has_time_range = true;
  rebuild_route_index(&session);

  WorkspaceTab tab;
  tab.tab_name = "Tab1";
  tab.panes.push_back(Pane{});
  session.layout.tabs = {tab};
  state.active_tab_index = 0;
  state.tabs.resize(1);
  state.tabs[0].active_pane_index = 0;

  session.custom_series_evaluator = std::make_unique<AsyncCustomSeriesEvaluator>();

  // 1. Preview
  CustomSeriesEditorRequest preview_req;
  preview_req.apply_to_pane = false;
  preview_req.preview_label = "my_preview";
  preview_req.spec = CustomPythonSeries{.linked_source = "/sig/a", .function_code = "return value + 10.0"};
  preview_req.paths = session.route_data.paths;
  preview_req.series.push_back(CustomSeriesSnapshotSeries{
    .path = "/sig/a",
    .times = session.route_data.series[0].times,
    .values = session.route_data.series[0].values,
  });
  state.custom_series.pending_request_id = session.custom_series_evaluator->enqueueEditorEval(std::move(preview_req));
  state.custom_series.evaluating = true;
  flush_async_custom_curves(&session, &state);

  CHECK(!state.custom_series.evaluating);
  CHECK(state.custom_series.preview_is_result);
  CHECK(state.custom_series.preview_ys.size() == 100);
  CHECK_NEAR(state.custom_series.preview_ys[0], 12.0, 1e-9);

  // 2. Apply
  CustomSeriesEditorRequest apply_req;
  apply_req.apply_to_pane = true;
  apply_req.tab_index = 0;
  apply_req.pane_index = 0;
  apply_req.curve_name = "custom_added";
  apply_req.preview_label = "custom_added";
  apply_req.spec = CustomPythonSeries{.linked_source = "/sig/a", .function_code = "return value * 6.0"};
  apply_req.series.push_back(CustomSeriesSnapshotSeries{
    .path = "/sig/a",
    .times = session.route_data.series[0].times,
    .values = session.route_data.series[0].values,
  });
  const uint64_t gen_before = session.data_generation;
  state.custom_series.pending_request_id = session.custom_series_evaluator->enqueueEditorEval(std::move(apply_req));
  state.custom_series.evaluating = true;
  flush_async_custom_curves(&session, &state);

  CHECK(!state.custom_series.evaluating);
  CHECK(session.data_generation > gen_before);
  CHECK(session.layout.tabs[0].panes[0].curves.size() == 1);
  CHECK(session.layout.tabs[0].panes[0].curves[0].name == "custom_added");
  CHECK_NEAR(session.layout.tabs[0].panes[0].curves[0].ys[0], 12.0, 1e-9);
}

}  // namespace

int main() {
  test_tuning_layout_nonblocking_and_warm_latency();
  test_active_tab_prioritization();
  test_request_coalescing();
  test_stale_result_discarded_on_spec_and_trust_change();
  test_worker_crash_and_timeout_recovery();
  test_untrusted_and_stream_missing_series_guardrails();
  test_async_editor_preview_and_apply();

  if (g_failures > 0) {
    std::fprintf(stderr, "FAILED: %d assertions failed\n", g_failures);
    return 1;
  }
  std::printf("ALL test_custom_series_async tests passed\n");
  return 0;
}
