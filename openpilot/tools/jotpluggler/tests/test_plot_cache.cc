#include "tools/jotpluggler/internal.h"

#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <iostream>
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

void check_near(double actual, double expected, double tol, const char *label, int line) {
  if (!std::isfinite(actual) || !std::isfinite(expected) || std::abs(actual - expected) > tol) {
    std::fprintf(stderr, "FAIL (line %d): %s actual=%.12g expected=%.12g (tol=%.3g)\n",
                 line, label, actual, expected, tol);
    ++g_failures;
  }
}

#define CHECK(expr) check((expr), #expr, __LINE__)
#define CHECK_NEAR(a, b, tol) check_near((a), (b), (tol), #a " ~= " #b, __LINE__)

RouteSeries make_sin_series(const std::string &path, size_t count, double dt, double freq, double amp, double offset) {
  RouteSeries s;
  s.path = path;
  s.times.resize(count);
  s.values.resize(count);
  for (size_t i = 0; i < count; ++i) {
    const double t = static_cast<double>(i) * dt;
    s.times[i] = t;
    s.values[i] = offset + amp * std::sin(t * freq);
  }
  return s;
}

RouteSeries make_state_series(const std::string &path, size_t count, double dt, int num_states, size_t block_len) {
  RouteSeries s;
  s.path = path;
  s.times.resize(count);
  s.values.resize(count);
  for (size_t i = 0; i < count; ++i) {
    s.times[i] = static_cast<double>(i) * dt;
    s.values[i] = static_cast<double>((i / block_len) % static_cast<size_t>(num_states));
  }
  return s;
}

RouteData make_test_route_data(size_t count, double dt = 0.01) {
  RouteData rd;
  rd.series.push_back(make_sin_series("/carState/vEgo", count, dt, 0.25, 15.0, 20.0));
  rd.series.push_back(make_sin_series("/carControl/actuators/accel", count, dt, 0.7, 2.5, 0.0));
  rd.series.push_back(make_state_series("/controlsState/state", count, dt, 4, 250));

  EnumInfo state_enum;
  state_enum.names = {"disabled", "preEnabled", "enabled", "softDisabling"};
  rd.enum_info["/controlsState/state"] = std::move(state_enum);

  for (const RouteSeries &s : rd.series) {
    rd.paths.push_back(s.path);
  }
  rd.has_time_range = true;
  rd.x_min = 0.0;
  rd.x_max = static_cast<double>(count - 1) * dt;
  return rd;
}

std::optional<double> reference_legend_value(const AppSession &session, const Curve &curve, const UiState &state, bool stairs) {
  std::vector<double> xs;
  std::vector<double> ys;
  if (curve_has_local_samples(curve)) {
    xs = curve.xs;
    ys = curve.ys;
  } else {
    const RouteSeries *series = app_find_route_series(session, curve.name);
    if (series == nullptr || series->times.size() < 2 || series->times.size() != series->values.size()) {
      return std::nullopt;
    }
    size_t begin_index = 0;
    size_t end_index = series->times.size();
    if (state.has_shared_range && state.x_view_max > state.x_view_min) {
      auto begin_it = std::lower_bound(series->times.begin(), series->times.end(), state.x_view_min);
      auto end_it = std::upper_bound(series->times.begin(), series->times.end(), state.x_view_max);
      begin_index = begin_it == series->times.begin() ? 0 : static_cast<size_t>(std::distance(series->times.begin(), begin_it - 1));
      end_index = end_it == series->times.end() ? series->times.size() : static_cast<size_t>(std::distance(series->times.begin(), end_it + 1));
      end_index = std::min(end_index, series->times.size());
    }
    if (end_index <= begin_index + 1) return std::nullopt;
    xs.assign(series->times.begin() + static_cast<ptrdiff_t>(begin_index), series->times.begin() + static_cast<ptrdiff_t>(end_index));
    ys.assign(series->values.begin() + static_cast<ptrdiff_t>(begin_index), series->values.begin() + static_cast<ptrdiff_t>(end_index));
  }

  std::vector<double> transformed_xs;
  std::vector<double> transformed_ys;
  if (curve.derivative) {
    if (xs.size() < 2) return std::nullopt;
    for (size_t i = 1; i < xs.size(); ++i) {
      const double dt = curve.derivative_dt > 0.0 ? curve.derivative_dt : (xs[i] - xs[i - 1]);
      if (dt <= 0.0) continue;
      transformed_xs.push_back(xs[i]);
      transformed_ys.push_back((ys[i] - ys[i - 1]) / dt);
    }
  } else {
    transformed_xs = std::move(xs);
    transformed_ys = std::move(ys);
  }
  if (transformed_xs.size() < 2) return std::nullopt;
  for (double &v : transformed_ys) {
    v = v * curve.value_scale + curve.value_offset;
  }
  return app_sample_xy_value_at_time(transformed_xs, transformed_ys, stairs, state.tracker_time);
}

void test_cache_hit_reuse_and_metadata_updates() {
  AppSession session;
  UiState state;
  WorkspaceTab tab;
  Pane pane;

  Curve c0;
  c0.name = "/carState/vEgo";
  c0.color = {10, 20, 30};
  Curve c1;
  c1.name = "/controlsState/state";
  c1.color = {40, 50, 60};
  Curve c2;
  c2.name = "/carControl/actuators/accel";
  c2.visible = false;
  pane.curves = {c0, c1, c2};
  tab.panes.push_back(pane);
  session.layout.tabs.push_back(tab);
  sync_ui_state(&state, session.layout);

  apply_route_data(&session, &state, make_test_route_data(5000));
  CHECK(session.data_generation >= 1);
  CHECK(state.tabs.size() == 1);
  CHECK(state.tabs[0].plot_panes.size() == 1);

  state.has_shared_range = true;
  state.x_view_min = 5.0;
  state.x_view_max = 45.0;
  state.has_tracker_time = true;
  state.tracker_time = 12.345;

  TabUiState::PlotPaneCache &cache = state.tabs[0].plot_panes[0];
  std::vector<CachedPlotCurve *> curves1;
  prepare_pane_curves(session, session.layout.tabs[0].panes[0], state, 1024, &cache, &curves1);
  CHECK(curves1.size() == 2);
  CHECK(!curves1[0]->prepared.stairs);
  CHECK(curves1[1]->prepared.stairs);
  CHECK(curves1[1]->prepared.enum_info != nullptr);
  CHECK(curves1[1]->prepared.display_info.integer_like);

  const double *xs_ptr_0 = curves1[0]->prepared.xs.data();
  const double *ys_ptr_0 = curves1[0]->prepared.ys.data();
  const double *xs_ptr_1 = curves1[1]->prepared.xs.data();
  const std::vector<StateBlock> &blocks1 = cached_state_blocks_for_curve(curves1[1]);
  CHECK(!blocks1.empty());
  const StateBlock *blocks_ptr = blocks1.data();

  // Second frame with identical viewport and moved tracker_time -> 100% cache hit.
  state.tracker_time = 25.678;
  session.layout.tabs[0].panes[0].curves[0].color = {200, 100, 50};
  std::vector<CachedPlotCurve *> curves2;
  prepare_pane_curves(session, session.layout.tabs[0].panes[0], state, 1024, &cache, &curves2);
  CHECK(curves2.size() == 2);
  CHECK(curves2[0]->prepared.xs.data() == xs_ptr_0);
  CHECK(curves2[0]->prepared.ys.data() == ys_ptr_0);
  CHECK(curves2[1]->prepared.xs.data() == xs_ptr_1);
  CHECK((curves2[0]->prepared.color == std::array<uint8_t, 3>{200, 100, 50}));
  const std::vector<StateBlock> &blocks2 = cached_state_blocks_for_curve(curves2[1]);
  CHECK(blocks2.data() == blocks_ptr);

  // Toggle visibility off and back on -> hidden skipped, re-shown hits cache.
  session.layout.tabs[0].panes[0].curves[0].visible = false;
  std::vector<CachedPlotCurve *> curves3;
  prepare_pane_curves(session, session.layout.tabs[0].panes[0], state, 1024, &cache, &curves3);
  CHECK(curves3.size() == 1);
  CHECK(curves3[0]->prepared.pane_curve_index == 1);

  session.layout.tabs[0].panes[0].curves[0].visible = true;
  std::vector<CachedPlotCurve *> curves4;
  prepare_pane_curves(session, session.layout.tabs[0].panes[0], state, 1024, &cache, &curves4);
  CHECK(curves4.size() == 2);
  CHECK(curves4[0]->prepared.xs.data() == xs_ptr_0);
}

void test_cache_invalidation() {
  AppSession session;
  UiState state;
  WorkspaceTab tab;
  Pane pane;
  Curve c0;
  c0.name = "/carState/vEgo";
  Curve c1;
  c1.name = "/controlsState/state";
  pane.curves = {c0, c1};
  tab.panes.push_back(pane);
  session.layout.tabs.push_back(tab);
  sync_ui_state(&state, session.layout);

  apply_route_data(&session, &state, make_test_route_data(3000));
  state.has_shared_range = true;
  state.x_view_min = 0.0;
  state.x_view_max = 29.0;

  TabUiState::PlotPaneCache &cache = state.tabs[0].plot_panes[0];
  std::vector<CachedPlotCurve *> out;
  prepare_pane_curves(session, session.layout.tabs[0].panes[0], state, 512, &cache, &out);
  CHECK(out.size() == 2);
  const uint64_t gen0 = cache.curves[0].key.data_generation;
  const double initial_y0 = out[0]->prepared.ys.front();
  const EnumInfo *old_enum_ptr = out[1]->prepared.enum_info;
  CHECK(old_enum_ptr == &session.route_data.enum_info.at("/controlsState/state"));

  // 1. Invalidation on route reload (also checks enum_info pointer is refreshed, not dangling).
  RouteData new_rd = make_test_route_data(3000);
  for (double &v : new_rd.series[0].values) v += 100.0;
  apply_route_data(&session, &state, std::move(new_rd));
  CHECK(session.data_generation > gen0);
  state.has_shared_range = true;
  state.x_view_min = 0.0;
  state.x_view_max = 29.0;
  prepare_pane_curves(session, session.layout.tabs[0].panes[0], state, 512, &cache, &out);
  CHECK(cache.curves[0].key.data_generation == session.data_generation);
  CHECK_NEAR(out[0]->prepared.ys.front(), initial_y0 + 100.0, 1e-9);
  CHECK(out[1]->prepared.enum_info == &session.route_data.enum_info.at("/controlsState/state"));

  // 2. Invalidation on stream batch append.
  const uint64_t gen_before_stream = session.data_generation;
  StreamExtractBatch batch;
  RouteSeries appended;
  appended.path = "/carState/vEgo";
  appended.times = {30.0, 30.01, 30.02};
  appended.values = {250.0, 251.0, 252.0};
  batch.series.push_back(std::move(appended));
  apply_stream_batch(&session, &state, std::move(batch));
  CHECK(session.data_generation > gen_before_stream);
  state.x_view_max = 31.0;
  prepare_pane_curves(session, session.layout.tabs[0].panes[0], state, 512, &cache, &out);
  CHECK(cache.curves[0].key.data_generation == session.data_generation);
  CHECK_NEAR(out[0]->prepared.ys.back(), 252.0, 1e-9);

  // 3. Invalidation on transform edits (scale, offset, derivative, derivative_dt, label).
  Curve &mc = session.layout.tabs[0].panes[0].curves[0];
  mc.value_scale = -2.0;
  mc.value_offset = 10.0;
  prepare_pane_curves(session, session.layout.tabs[0].panes[0], state, 512, &cache, &out);
  CHECK_NEAR(out[0]->prepared.ys.back(), 252.0 * -2.0 + 10.0, 1e-9);

  mc.derivative = true;
  prepare_pane_curves(session, session.layout.tabs[0].panes[0], state, 512, &cache, &out);
  CHECK(cache.curves[0].key.derivative);
  const double deriv_y = out[0]->prepared.ys.back();

  mc.derivative_dt = 0.5;
  prepare_pane_curves(session, session.layout.tabs[0].panes[0], state, 512, &cache, &out);
  CHECK(std::abs(out[0]->prepared.ys.back() - deriv_y) > 1e-6);

  // 4. Invalidation on refresh_all_custom_curves.
  const uint64_t gen_before_refresh = session.data_generation;
  refresh_all_custom_curves(&session, &state);
  CHECK(session.data_generation > gen_before_refresh);
}

void test_legend_sampling_parity_and_cache_hits() {
  AppSession session;
  UiState state;
  RouteData rd = make_test_route_data(4000, 0.01);
  // Add a series with duplicate timestamps to test derivative edge cases.
  RouteSeries dup;
  dup.path = "/test/dup";
  dup.times = {0.0, 1.0, 1.0, 2.0, 3.0, 3.0, 4.0, 5.0};
  dup.values = {0.0, 2.0, 5.0, 9.0, 12.0, 15.0, 23.0, 25.0};
  rd.series.push_back(dup);
  rd.paths.push_back(dup.path);

  WorkspaceTab tab;
  Pane pane;

  Curve c_cont;
  c_cont.name = "/carState/vEgo";

  Curve c_enum;
  c_enum.name = "/controlsState/state";

  Curve c_scaled;
  c_scaled.name = "/carControl/actuators/accel";
  c_scaled.value_scale = 2.5;
  c_scaled.value_offset = -3.0;

  Curve c_neg;
  c_neg.name = "/carControl/actuators/accel";
  c_neg.value_scale = -1.75;
  c_neg.value_offset = 4.0;

  Curve c_local;
  c_local.name = "custom_local";
  c_local.xs = {0.0, 1.5, 4.0, 10.0, 20.0};
  c_local.ys = {1.0, 3.5, -2.0, 7.25, 0.5};
  c_local.value_scale = 0.5;
  c_local.value_offset = 1.25;

  Curve c_deriv;
  c_deriv.name = "/test/dup";
  c_deriv.derivative = true;
  c_deriv.value_scale = 1.5;
  c_deriv.value_offset = -0.5;

  Curve c_deriv_dt;
  c_deriv_dt.name = "/test/dup";
  c_deriv_dt.derivative = true;
  c_deriv_dt.derivative_dt = 0.25;

  pane.curves = {c_cont, c_enum, c_scaled, c_neg, c_local, c_deriv, c_deriv_dt};
  tab.panes.push_back(pane);
  session.layout.tabs.push_back(tab);
  sync_ui_state(&state, session.layout);

  apply_route_data(&session, &state, std::move(rd));
  state.has_shared_range = true;
  state.x_view_min = 0.5;
  state.x_view_max = 35.0;
  state.has_tracker_time = true;

  TabUiState::PlotPaneCache &cache = state.tabs[0].plot_panes[0];
  std::vector<CachedPlotCurve *> out;
  state.tracker_time = 0.0;
  prepare_pane_curves(session, session.layout.tabs[0].panes[0], state, 512, &cache, &out);
  CHECK(out.size() == 7);

  std::vector<const double *> initial_ptrs;
  for (CachedPlotCurve *entry : out) {
    initial_ptrs.push_back(entry->prepared.xs.data());
  }

  const std::vector<double> test_times = {
    -1.0, 0.0, 0.5, 1.0, 1.25, 2.0, 2.5, 3.0, 3.5, 4.0, 5.0, 10.0, 12.345, 20.0, 34.995, 35.0, 40.0
  };
  for (double tm : test_times) {
    state.tracker_time = tm;
    prepare_pane_curves(session, session.layout.tabs[0].panes[0], state, 512, &cache, &out);
    CHECK(out.size() == 7);
    for (size_t i = 0; i < out.size(); ++i) {
      CHECK(out[i]->prepared.xs.data() == initial_ptrs[i]);
      const Curve &curve = session.layout.tabs[0].panes[0].curves[i];
      const std::optional<double> expected = reference_legend_value(session, curve, state, out[i]->prepared.stairs);
      CHECK(out[i]->prepared.legend_value.has_value() == expected.has_value());
      if (expected.has_value() && out[i]->prepared.legend_value.has_value()) {
        CHECK_NEAR(*out[i]->prepared.legend_value, *expected, 1e-12);
      }
    }
  }
}

void test_inplace_decimation_parity() {
  AppSession session;
  UiState state;
  apply_route_data(&session, &state, make_test_route_data(10000, 0.01));
  state.has_shared_range = true;
  state.x_view_min = 10.0;
  state.x_view_max = 90.0;

  const RouteSeries *series = app_find_route_series(session, "/carControl/actuators/accel");
  CHECK(series != nullptr);

  struct ScaleCase {
    double scale;
    double offset;
  };
  const std::vector<ScaleCase> cases = {
    {1.0, 0.0},
    {3.2, -1.5},
    {-2.0, 5.0},
    {0.0, 7.5},
  };

  for (const ScaleCase &sc : cases) {
    Curve curve;
    curve.name = "/carControl/actuators/accel";
    curve.value_scale = sc.scale;
    curve.value_offset = sc.offset;

    PreparedCurve prepared;
    size_t begin_idx = 0, end_idx = 0;
    CHECK(build_curve_series(session, curve, state, 1024, &prepared, &begin_idx, &end_idx));

    std::vector<double> ref_xs_in(series->times.begin() + static_cast<ptrdiff_t>(begin_idx),
                                  series->times.begin() + static_cast<ptrdiff_t>(end_idx));
    std::vector<double> ref_ys_in(series->values.begin() + static_cast<ptrdiff_t>(begin_idx),
                                  series->values.begin() + static_cast<ptrdiff_t>(end_idx));
    for (double &v : ref_ys_in) {
      v = v * sc.scale + sc.offset;
    }
    std::vector<double> ref_xs_out, ref_ys_out;
    app_decimate_samples(ref_xs_in, ref_ys_in, 1024, &ref_xs_out, &ref_ys_out);

    CHECK(prepared.xs.size() == ref_xs_out.size());
    CHECK(prepared.ys.size() == ref_ys_out.size());
    for (size_t i = 0; i < std::min(prepared.xs.size(), ref_xs_out.size()); ++i) {
      CHECK_NEAR(prepared.xs[i], ref_xs_out[i], 1e-12);
      CHECK_NEAR(prepared.ys[i], ref_ys_out[i], 1e-12);
    }
  }
}

struct BenchResult {
  double baseline_ms_per_frame = 0.0;
  double cached_scrub_ms_per_frame = 0.0;
  double cache_miss_pan_ms_per_frame = 0.0;
};

BenchResult run_workload_benchmark(int num_curves, int num_enum_curves, size_t samples_per_curve, int frames) {
  AppSession session;
  UiState state;

  RouteData rd;
  const double dt = 0.01;
  for (int i = 0; i < num_curves; ++i) {
    const std::string path = "/bench/sig_" + std::to_string(i);
    if (i < num_enum_curves) {
      rd.series.push_back(make_state_series(path, samples_per_curve, dt, 5, 600));
      EnumInfo info;
      info.names = {"s0", "s1", "s2", "s3", "s4"};
      rd.enum_info[path] = std::move(info);
    } else {
      rd.series.push_back(make_sin_series(path, samples_per_curve, dt, 0.1 + 0.03 * i, 10.0, static_cast<double>(i)));
    }
    rd.paths.push_back(path);
  }
  rd.has_time_range = true;
  rd.x_min = 0.0;
  rd.x_max = static_cast<double>(samples_per_curve - 1) * dt;

  WorkspaceTab tab;
  Pane numeric_pane;
  Pane state_pane;
  for (int i = 0; i < num_curves; ++i) {
    Curve c;
    c.name = "/bench/sig_" + std::to_string(i);
    if (i < num_enum_curves) {
      state_pane.curves.push_back(c);
    } else {
      numeric_pane.curves.push_back(c);
    }
  }
  tab.panes.push_back(numeric_pane);
  tab.panes.push_back(state_pane);
  session.layout.tabs.push_back(tab);
  sync_ui_state(&state, session.layout);
  apply_route_data(&session, &state, std::move(rd));

  state.has_shared_range = true;
  state.x_view_min = 0.0;
  state.x_view_max = static_cast<double>(samples_per_curve - 1) * dt;
  state.has_tracker_time = true;
  state.tracker_time = 10.0;

  constexpr int kMaxPoints = 2048;
  volatile double sink = 0.0;

  // 1. Baseline: uncached copy + scale + decimate + state blocks every frame.
  const auto t_base_0 = std::chrono::steady_clock::now();
  for (int f = 0; f < frames; ++f) {
    state.tracker_time = 10.0 + 0.05 * f;
    for (const Pane &pane : session.layout.tabs[0].panes) {
      for (const Curve &curve : pane.curves) {
        const RouteSeries *series = app_find_route_series(session, curve.name);
        std::vector<double> xs = series->times;
        std::vector<double> ys = series->values;
        for (double &v : ys) v = v * curve.value_scale + curve.value_offset;
        const bool is_enum = session.route_data.enum_info.find(curve.name) != session.route_data.enum_info.end();
        const SeriesFormat fmt = is_enum ? compute_series_format(ys, true) : session.route_data.series_formats.at(curve.name);
        const bool stairs = fmt.integer_like;
        auto lv = app_sample_xy_value_at_time(xs, ys, stairs, state.tracker_time);
        if (lv) sink += *lv;
        if (stairs) {
          PreparedCurve tmp;
          tmp.xs = std::move(xs);
          tmp.ys = std::move(ys);
          tmp.enum_info = is_enum ? &session.route_data.enum_info.at(curve.name) : nullptr;
          if (is_enum) {
            int cur = static_cast<int>(std::llround(tmp.ys.front()));
            size_t transitions = 1;
            for (size_t i = 1; i < tmp.ys.size(); ++i) {
              int v = static_cast<int>(std::llround(tmp.ys[i]));
              if (v != cur) { cur = v; ++transitions; }
            }
            sink += static_cast<double>(transitions);
          }
        } else {
          std::vector<double> dxs, dys;
          app_decimate_samples(std::move(xs), std::move(ys), kMaxPoints, &dxs, &dys);
          sink += dys.empty() ? 0.0 : dys.back();
        }
      }
    }
  }
  const auto t_base_1 = std::chrono::steady_clock::now();

  // 2. Cached playback / cursor scrubbing (tracker_time moves every frame, viewport fixed).
  std::vector<CachedPlotCurve *> active;
  // Warm up frame 0.
  for (size_t p = 0; p < session.layout.tabs[0].panes.size(); ++p) {
    prepare_pane_curves(session, session.layout.tabs[0].panes[p], state, kMaxPoints, &state.tabs[0].plot_panes[p], &active);
    if (p == 1) {
      for (CachedPlotCurve *e : active) sink += static_cast<double>(cached_state_blocks_for_curve(e).size());
    }
  }
  const auto t_cache_0 = std::chrono::steady_clock::now();
  for (int f = 0; f < frames; ++f) {
    state.tracker_time = 10.0 + 0.05 * f;
    for (size_t p = 0; p < session.layout.tabs[0].panes.size(); ++p) {
      prepare_pane_curves(session, session.layout.tabs[0].panes[p], state, kMaxPoints, &state.tabs[0].plot_panes[p], &active);
      for (CachedPlotCurve *e : active) {
        if (e->prepared.legend_value) sink += *e->prepared.legend_value;
        if (p == 1) sink += static_cast<double>(cached_state_blocks_for_curve(e).size());
      }
    }
  }
  const auto t_cache_1 = std::chrono::steady_clock::now();

  // 3. Cache-miss interactive panning (viewport shifts every frame, testing in-place decimation).
  const auto t_pan_0 = std::chrono::steady_clock::now();
  for (int f = 0; f < frames; ++f) {
    state.x_view_min = 0.01 * f;
    state.x_view_max = static_cast<double>(samples_per_curve - 1) * dt - 0.01 * (frames - f);
    for (size_t p = 0; p < session.layout.tabs[0].panes.size(); ++p) {
      prepare_pane_curves(session, session.layout.tabs[0].panes[p], state, kMaxPoints, &state.tabs[0].plot_panes[p], &active);
      for (CachedPlotCurve *e : active) {
        if (!e->prepared.ys.empty()) sink += e->prepared.ys.back();
        if (p == 1) sink += static_cast<double>(cached_state_blocks_for_curve(e).size());
      }
    }
  }
  const auto t_pan_1 = std::chrono::steady_clock::now();
  (void)sink;

  BenchResult r;
  r.baseline_ms_per_frame = std::chrono::duration<double, std::milli>(t_base_1 - t_base_0).count() / frames;
  r.cached_scrub_ms_per_frame = std::chrono::duration<double, std::milli>(t_cache_1 - t_cache_0).count() / frames;
  r.cache_miss_pan_ms_per_frame = std::chrono::duration<double, std::milli>(t_pan_1 - t_pan_0).count() / frames;
  return r;
}

}  // namespace

int main(int argc, char **argv) {
  bool run_bench = false;
  for (int i = 1; i < argc; ++i) {
    if (std::string(argv[i]) == "--bench") {
      run_bench = true;
    }
  }

  test_cache_hit_reuse_and_metadata_updates();
  test_cache_invalidation();
  test_legend_sampling_parity_and_cache_hits();
  test_inplace_decimation_parity();

  if (run_bench) {
    struct Workload {
      const char *name;
      int curves;
      int enum_curves;
      size_t samples;
    };
    const std::vector<Workload> workloads = {
      {"10min_20curves", 20, 2, 60000},
      {"10min_26curves", 26, 3, 60000},
      {"30min_20curves", 20, 2, 180000},
      {"30min_26curves", 26, 3, 180000},
    };
    std::printf("%-16s | %12s | %14s | %14s | %8s\n",
                "Workload", "Baseline ms", "Cached ms", "Pan-miss ms", "Speedup");
    std::printf("-----------------+--------------+----------------+----------------+---------\n");
    for (const Workload &w : workloads) {
      const BenchResult r = run_workload_benchmark(w.curves, w.enum_curves, w.samples, 60);
      const double speedup = r.cached_scrub_ms_per_frame > 0.0 ? (r.baseline_ms_per_frame / r.cached_scrub_ms_per_frame) : 0.0;
      std::printf("%-16s | %12.3f | %14.4f | %14.3f | %7.1fx\n",
                  w.name, r.baseline_ms_per_frame, r.cached_scrub_ms_per_frame, r.cache_miss_pan_ms_per_frame, speedup);
      CHECK(r.cached_scrub_ms_per_frame < 1.0);
      CHECK(r.cached_scrub_ms_per_frame * 20.0 < r.baseline_ms_per_frame);
    }
  } else {
    // Quick regression check in default unit-test mode.
    const BenchResult r = run_workload_benchmark(20, 2, 60000, 15);
    CHECK(r.cached_scrub_ms_per_frame < 1.0);
    CHECK(r.cached_scrub_ms_per_frame * 20.0 < r.baseline_ms_per_frame);
  }

  if (g_failures > 0) {
    std::fprintf(stderr, "%d test check(s) FAILED\n", g_failures);
    return 1;
  }
  std::printf("All plot cache tests PASSED\n");
  return 0;
}
