#include "tools/jotpluggler/app.h"
#include "tools/jotpluggler/common.h"

#include "implot.h"

#include <atomic>
#include <cerrno>
#include <cfloat>
#include <chrono>
#include <condition_variable>
#include <cstring>
#include <fcntl.h>
#include <mutex>
#include <poll.h>
#include <regex>
#include <set>
#include <signal.h>
#include <spawn.h>
#include <stdexcept>
#include <sys/wait.h>
#include <thread>
#include <unistd.h>
#include <unordered_map>
#include <unordered_set>

#include "json11/json11.hpp"

extern char **environ;

namespace fs = std::filesystem;

namespace {

struct CustomSeriesTemplate {
  const char *name;
  const char *globals_code;
  const char *function_code;
  const char *preview_text;
  int required_additional_sources;
  const char *requirement_text;
};

enum class IoStatus {
  Ok,
  Timeout,
  BrokenPipe,
  Canceled,
};

constexpr size_t kFrameHeaderBytes = 12;

void encode_le32(uint8_t *dst, uint32_t v) {
  dst[0] = static_cast<uint8_t>(v & 0xFFu);
  dst[1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
  dst[2] = static_cast<uint8_t>((v >> 16) & 0xFFu);
  dst[3] = static_cast<uint8_t>((v >> 24) & 0xFFu);
}

void encode_le64(uint8_t *dst, uint64_t v) {
  for (int i = 0; i < 8; ++i) {
    dst[i] = static_cast<uint8_t>((v >> (i * 8)) & 0xFFu);
  }
}

uint32_t decode_le32(const uint8_t *src) {
  return static_cast<uint32_t>(src[0])
       | (static_cast<uint32_t>(src[1]) << 8)
       | (static_cast<uint32_t>(src[2]) << 16)
       | (static_cast<uint32_t>(src[3]) << 24);
}

uint64_t decode_le64(const uint8_t *src) {
  uint64_t v = 0;
  for (int i = 0; i < 8; ++i) {
    v |= static_cast<uint64_t>(src[i]) << (i * 8);
  }
  return v;
}

void set_fd_nonblock_and_cloexec(int fd) {
  const int flags = ::fcntl(fd, F_GETFL, 0);
  if (flags >= 0) {
    ::fcntl(fd, F_SETFL, flags | O_NONBLOCK);
  }
  const int fd_flags = ::fcntl(fd, F_GETFD, 0);
  if (fd_flags >= 0) {
    ::fcntl(fd, F_SETFD, fd_flags | FD_CLOEXEC);
  }
}

IoStatus write_all_with_timeout(int fd,
                                const uint8_t *data,
                                size_t size,
                                std::chrono::steady_clock::time_point deadline,
                                const std::atomic<bool> &stop_flag) {
  size_t written = 0;
  while (written < size) {
    if (stop_flag.load()) return IoStatus::Canceled;
    const auto now = std::chrono::steady_clock::now();
    if (now >= deadline) return IoStatus::Timeout;
    const auto rem_ms = std::chrono::duration_cast<std::chrono::milliseconds>(deadline - now).count();
    const int timeout_ms = static_cast<int>(std::min<int64_t>(std::max<int64_t>(rem_ms, 1), 50));

    struct pollfd pfd {};
    pfd.fd = fd;
    pfd.events = POLLOUT;
    const int rc = ::poll(&pfd, 1, timeout_ms);
    if (rc < 0) {
      if (errno == EINTR) continue;
      return IoStatus::BrokenPipe;
    }
    if (rc == 0) continue;
    if (pfd.revents & (POLLERR | POLLHUP | POLLNVAL)) {
      return IoStatus::BrokenPipe;
    }
    const ssize_t n = ::write(fd, data + written, size - written);
    if (n > 0) {
      written += static_cast<size_t>(n);
    } else if (n < 0) {
      if (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK) continue;
      return IoStatus::BrokenPipe;
    } else {
      return IoStatus::BrokenPipe;
    }
  }
  return IoStatus::Ok;
}

IoStatus read_exact_with_timeout(int fd,
                                 uint8_t *data,
                                 size_t size,
                                 std::chrono::steady_clock::time_point deadline,
                                 const std::atomic<bool> &stop_flag) {
  size_t received = 0;
  while (received < size) {
    if (stop_flag.load()) return IoStatus::Canceled;
    const auto now = std::chrono::steady_clock::now();
    if (now >= deadline) return IoStatus::Timeout;
    const auto rem_ms = std::chrono::duration_cast<std::chrono::milliseconds>(deadline - now).count();
    const int timeout_ms = static_cast<int>(std::min<int64_t>(std::max<int64_t>(rem_ms, 1), 50));

    struct pollfd pfd {};
    pfd.fd = fd;
    pfd.events = POLLIN;
    const int rc = ::poll(&pfd, 1, timeout_ms);
    if (rc < 0) {
      if (errno == EINTR) continue;
      return IoStatus::BrokenPipe;
    }
    if (rc == 0) continue;
    if (pfd.revents & (POLLERR | POLLNVAL)) {
      return IoStatus::BrokenPipe;
    }
    const ssize_t n = ::read(fd, data + received, size - received);
    if (n > 0) {
      received += static_cast<size_t>(n);
    } else if (n == 0) {
      return IoStatus::BrokenPipe;
    } else {
      if (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK) continue;
      return IoStatus::BrokenPipe;
    }
  }
  return IoStatus::Ok;
}

void reset_custom_series_editor(CustomSeriesEditorState *editor) {
  *editor = CustomSeriesEditorState{};
}

bool add_additional_source(CustomSeriesEditorState *editor, const std::string &path) {
  if (path.empty() || path == editor->linked_source) return false;
  if (std::find(editor->additional_sources.begin(), editor->additional_sources.end(), path) != editor->additional_sources.end()) {
    return false;
  }
  editor->additional_sources.push_back(path);
  return true;
}

std::string next_custom_curve_name(const Pane &pane) {
  std::set<std::string> used;
  for (const Curve &curve : pane.curves) {
    if (!curve.label.empty()) {
      used.insert(curve.label);
    }
    if (!curve.name.empty()) {
      used.insert(curve.name);
    }
  }
  for (int i = 1; i < 1000; ++i) {
    const std::string candidate = "series" + std::to_string(i);
    if (used.find(candidate) == used.end()) {
      return candidate;
    }
  }
  return "series";
}

Curve make_custom_curve(const Pane &pane,
                        const std::string &name,
                        const CustomPythonSeries &spec,
                        std::vector<double> xs,
                        std::vector<double> ys) {
  Curve curve;
  curve.name = name;
  curve.label = name;
  curve.color = app_next_curve_color(pane);
  curve.runtime_only = true;
  curve.custom_python = spec;
  curve.xs = std::move(xs);
  curve.ys = std::move(ys);
  return curve;
}

bool upsert_custom_curve_in_pane(WorkspaceTab *tab, int pane_index, Curve curve) {
  if (pane_index < 0 || pane_index >= static_cast<int>(tab->panes.size())) {
    return false;
  }
  Pane &pane = tab->panes[static_cast<size_t>(pane_index)];
  for (Curve &existing : pane.curves) {
    if (existing.runtime_only && existing.name == curve.name) {
      existing.visible = true;
      existing.label = curve.label;
      existing.custom_python = curve.custom_python;
      existing.xs = std::move(curve.xs);
      existing.ys = std::move(curve.ys);
      existing.runtime_error_message.clear();
      return false;
    }
  }
  pane.curves.push_back(std::move(curve));
  return true;
}

std::set<std::string> collect_custom_series_paths(const CustomPythonSeries &spec,
                                                  std::string_view globals_code,
                                                  std::string_view function_code) {
  std::set<std::string> paths;
  if (!spec.linked_source.empty()) {
    paths.insert(spec.linked_source);
  }
  paths.insert(spec.additional_sources.begin(), spec.additional_sources.end());

  static const std::regex kPathRegex(R"([tv]\(\s*["']([^"']+)["']\s*\))");
  const auto collect_from = [&](std::string_view code) {
    std::string owned(code);
    for (std::sregex_iterator it(owned.begin(), owned.end(), kPathRegex), end; it != end; ++it) {
      paths.insert((*it)[1].str());
    }
  };
  collect_from(globals_code);
  collect_from(function_code);
  return paths;
}

void apply_curve_error(AppSession *session, UiState *state, Curve *curve, const std::string &err_text) {
  curve->xs.clear();
  curve->ys.clear();
  if (session->data_mode == SessionDataMode::Stream && util::starts_with(err_text, "Missing route series ")) {
    curve->runtime_error_message = err_text;
    return;
  }
  const std::string error_message = std::string("Failed to evaluate custom series \"")
    + app_curve_display_name(*curve) + "\":\n\n" + err_text;
  if (curve->runtime_error_message != error_message) {
    curve->runtime_error_message = error_message;
    if (state != nullptr) {
      state->error_text = error_message;
      state->open_error_popup = true;
    }
  }
}

AsyncCustomSeriesEvaluator &ensure_evaluator(AppSession *session) {
  if (!session->custom_series_evaluator) {
    session->custom_series_evaluator = std::make_unique<AsyncCustomSeriesEvaluator>();
  }
  return *session->custom_series_evaluator;
}

std::optional<std::vector<std::string>> snapshot_paths_if_changed(AppSession *session) {
  const bool changed = session->custom_series_paths_sent_generation == 0
    || session->custom_series_paths_sent_generation != session->route_paths_generation
    || session->custom_series_paths_sent_count != session->route_data.paths.size();
  if (!changed) {
    return std::nullopt;
  }
  session->custom_series_paths_sent_generation = session->route_paths_generation == 0 ? 1 : session->route_paths_generation;
  session->custom_series_paths_sent_count = session->route_data.paths.size();
  return session->route_data.paths;
}

const std::array<CustomSeriesTemplate, 4> &custom_series_templates() {
  static constexpr std::array<CustomSeriesTemplate, 4> kTemplates = {{
    {
      .name = "Derivative",
      .globals_code = "",
      .function_code = "return np.gradient(value, time)",
      .preview_text = "return np.gradient(value, time)",
      .required_additional_sources = 0,
      .requirement_text = "",
    },
    {
      .name = "Difference",
      .globals_code = "",
      .function_code = "return value - v1",
      .preview_text = "Requires one additional source timeseries.\n\nreturn value - v1",
      .required_additional_sources = 1,
      .requirement_text = "Difference requires one additional source timeseries for v1.",
    },
    {
      .name = "Smoothing",
      .globals_code = "window = 20\nweights = np.ones(window) / window",
      .function_code = "return np.convolve(value, weights, mode='same')",
      .preview_text = "window = 20\nweights = np.ones(window) / window\n\nreturn np.convolve(value, weights, mode='same')",
      .required_additional_sources = 0,
      .requirement_text = "",
    },
    {
      .name = "Integral",
      .globals_code = "",
      .function_code = "dt = np.mean(np.diff(time))\nreturn np.cumsum(value) * dt",
      .preview_text = "dt = np.mean(np.diff(time))\nreturn np.cumsum(value) * dt",
      .required_additional_sources = 0,
      .requirement_text = "",
    },
  }};
  return kTemplates;
}

void draw_custom_series_help_popup(CustomSeriesEditorState *editor) {
  if (editor->open_help) {
    ImGui::OpenPopup("Custom Series Help");
    editor->open_help = false;
  }
  if (!app_begin_popup_modal("Custom Series Help")) {
    return;
  }
  ImGui::TextUnformatted("Available variables");
  ImGui::Separator();
  ImGui::BulletText("np: numpy");
  ImGui::BulletText("t(path), v(path): timestamps and values for a route series");
  ImGui::BulletText("paths: all available route series paths");
  ImGui::BulletText("time, value: linked input timeseries");
  ImGui::BulletText("t1, v1, t2, v2, ...: additional source timeseries");
  ImGui::Spacing();
  ImGui::TextWrapped("Write either a single expression like \"return np.gradient(value, time)\" "
                     "or a multi-line Python body that returns an array or a (times, values) tuple.");
  ImGui::Spacing();
  if (ImGui::Button("Close", ImVec2(120.0f, 0.0f))) {
    ImGui::CloseCurrentPopup();
  }
  ImGui::EndPopup();
}

void draw_custom_series_preview(const AppSession &session, CustomSeriesEditorState *editor) {
  std::vector<double> preview_xs;
  std::vector<double> preview_ys;
  std::string preview_label = editor->preview_label;
  if (editor->preview_is_result && editor->preview_xs.size() > 1 && editor->preview_xs.size() == editor->preview_ys.size()) {
    preview_xs = editor->preview_xs;
    preview_ys = editor->preview_ys;
    if (preview_label.empty()) {
      preview_label = "Result preview";
    }
  } else if (!editor->linked_source.empty()) {
    if (const RouteSeries *series = app_find_route_series(session, editor->linked_source); series != nullptr
        && series->times.size() > 1 && series->times.size() == series->values.size()) {
      preview_xs = series->times;
      preview_ys = series->values;
      preview_label = "Input preview (not result)";
    }
  }

  if (!preview_xs.empty() && preview_xs.size() == preview_ys.size()) {
    std::vector<double> plot_xs;
    std::vector<double> plot_ys;
    app_decimate_samples(preview_xs, preview_ys, 1200, &plot_xs, &plot_ys);
    const double preview_x_min = preview_xs.front();
    const double preview_x_max = preview_xs.back() > preview_xs.front()
      ? preview_xs.back()
      : preview_xs.front() + 1e-6;
    std::string plot_id = "##custom_series_preview";
    if (editor->preview_is_result) {
      plot_id += "_result_";
      plot_id += editor->name.empty() ? preview_label : editor->name;
    } else if (!editor->linked_source.empty()) {
      plot_id += "_input_";
      plot_id += editor->linked_source;
    }
    ImGui::TextUnformatted(preview_label.c_str());
    if (!editor->linked_source.empty() && !editor->preview_is_result) {
      ImGui::SameLine();
      ImGui::TextDisabled("%s", editor->linked_source.c_str());
    }
    if (ImPlot::BeginPlot(plot_id.c_str(),
                          ImVec2(-1.0f, std::max(180.0f, ImGui::GetContentRegionAvail().y - 6.0f)),
                          ImPlotFlags_NoTitle | ImPlotFlags_NoMenus | ImPlotFlags_NoLegend)) {
      ImPlot::SetupAxes(nullptr, nullptr, ImPlotAxisFlags_NoMenus | ImPlotAxisFlags_NoHighlight,
                        ImPlotAxisFlags_NoMenus | ImPlotAxisFlags_NoHighlight | ImPlotAxisFlags_AutoFit | ImPlotAxisFlags_RangeFit);
      ImPlot::SetupAxisLimitsConstraints(ImAxis_X1, preview_x_min, preview_x_max);
      ImPlot::SetupAxisLimits(ImAxis_X1, preview_x_min, preview_x_max, ImPlotCond_Once);
      ImPlot::SetupAxisFormat(ImAxis_X1, "%.1f");
      ImPlot::SetupAxisFormat(ImAxis_Y1, "%.6g");
      ImPlotSpec spec;
      spec.LineColor = color_rgb(35, 107, 180);
      spec.LineWeight = 2.0f;
      ImPlot::PlotLine("##custom_preview_line", plot_xs.data(), plot_ys.data(), static_cast<int>(plot_xs.size()), spec);
      ImPlot::EndPlot();
    }
  } else {
    ImGui::SetCursorPosY(ImGui::GetCursorPosY() + 72.0f);
    ImGui::PushStyleColor(ImGuiCol_Text, color_rgb(116, 124, 133));
    ImGui::TextWrapped("Choose an input timeseries or click Preview to evaluate the custom result.");
    ImGui::PopStyleColor();
  }
}

std::string custom_series_name_status(const Pane &pane, std::string_view name) {
  const std::string trimmed = util::strip(std::string(name));
  if (trimmed.empty()) return "name required";
  if (!trimmed.empty() && trimmed.front() == '/') {
    return "cannot start with /";
  }
  for (const Curve &curve : pane.curves) {
    if (curve.runtime_only && curve.name == trimmed) return "updates existing curve";
  }
  return "new curve";
}

const CustomSeriesTemplate &selected_custom_series_template(const CustomSeriesEditorState &editor) {
  const auto &templates = custom_series_templates();
  return templates[static_cast<size_t>(std::clamp(editor.selected_template, 0, static_cast<int>(templates.size()) - 1))];
}

bool custom_series_template_ready(const CustomSeriesEditorState &editor) {
  const CustomSeriesTemplate &templ = selected_custom_series_template(editor);
  return !editor.linked_source.empty()
      && static_cast<int>(editor.additional_sources.size()) >= templ.required_additional_sources;
}

bool prepare_custom_series_spec(CustomSeriesEditorState *editor,
                                UiState *state,
                                bool require_name,
                                CustomPythonSeries *out_spec) {
  editor->name = util::strip(editor->name);
  editor->linked_source = util::strip(editor->linked_source);
  for (std::string &path : editor->additional_sources) {
    path = util::strip(path);
  }
  editor->additional_sources.erase(
    std::remove_if(editor->additional_sources.begin(), editor->additional_sources.end(),
                   [&](const std::string &path) { return path.empty() || path == editor->linked_source; }),
    editor->additional_sources.end());

  if (require_name && editor->name.empty()) {
    state->error_text = "Custom series name is required.";
    state->open_error_popup = true;
    return false;
  }
  if (require_name && !editor->name.empty() && editor->name.front() == '/') {
    state->error_text = "Custom series names may not start with '/'.";
    state->open_error_popup = true;
    return false;
  }

  *out_spec = CustomPythonSeries{
    .linked_source = editor->linked_source,
    .additional_sources = editor->additional_sources,
    .globals_code = editor->globals_code,
    .function_code = editor->function_code,
  };
  return true;
}

bool build_editor_eval_request(AppSession *session,
                               const CustomPythonSeries &spec,
                               bool apply_to_pane,
                               int tab_index,
                               int pane_index,
                               const std::string &curve_name,
                               const std::string &preview_label,
                               CustomSeriesEditorRequest *out_req,
                               std::string *error_out) {
  const std::set<std::string> referenced_paths =
    collect_custom_series_paths(spec, spec.globals_code, spec.function_code);
  if (referenced_paths.empty()) {
    *error_out = "No input series referenced. Set an input timeseries or reference route paths in code.";
    return false;
  }
  out_req->apply_to_pane = apply_to_pane;
  out_req->tab_index = tab_index;
  out_req->pane_index = pane_index;
  out_req->curve_name = curve_name;
  out_req->preview_label = preview_label;
  out_req->spec = spec;
  out_req->paths = snapshot_paths_if_changed(session);
  out_req->series.clear();
  out_req->series.reserve(referenced_paths.size());
  for (const std::string &path : referenced_paths) {
    const RouteSeries *series = app_find_route_series(*session, path);
    if (series == nullptr || series->times.size() < 2 || series->times.size() != series->values.size()) {
      *error_out = "Missing route series " + path;
      return false;
    }
    out_req->series.push_back(CustomSeriesSnapshotSeries{
      .path = path,
      .times = series->times,
      .values = series->values,
    });
  }
  return true;
}

bool preview_custom_series_editor(AppSession *session, UiState *state) {
  CustomSeriesEditorState &editor = state->custom_series;
  const CustomSeriesTemplate &templ = selected_custom_series_template(editor);
  if (editor.linked_source.empty()) {
    state->error_text = "Choose an input timeseries before previewing.";
    state->open_error_popup = true;
    state->status_text = "Custom series preview failed";
    return false;
  }
  if (static_cast<int>(editor.additional_sources.size()) < templ.required_additional_sources) {
    state->error_text = templ.requirement_text;
    state->open_error_popup = true;
    state->status_text = "Custom series preview failed";
    return false;
  }
  CustomPythonSeries spec;
  if (!prepare_custom_series_spec(&editor, state, false, &spec)) return false;

  CustomSeriesEditorRequest req;
  std::string err;
  const std::string label = editor.name.empty() ? "Result preview" : editor.name;
  if (!build_editor_eval_request(session, spec, false, -1, -1, editor.name, label, &req, &err)) {
    state->error_text = err;
    state->open_error_popup = true;
    state->status_text = "Custom series preview failed";
    return false;
  }

  editor.pending_request_id = ensure_evaluator(session).enqueueEditorEval(std::move(req));
  editor.evaluating = true;
  state->status_text = "Previewing custom series...";
  return true;
}

bool apply_custom_series_editor(AppSession *session, UiState *state) {
  WorkspaceTab *tab = app_active_tab(&session->layout, *state);
  TabUiState *tab_state = app_active_tab_state(state);
  if (tab == nullptr || tab_state == nullptr) {
    state->status_text = "No active pane";
    return false;
  }
  if (tab_state->active_pane_index < 0 || tab_state->active_pane_index >= static_cast<int>(tab->panes.size())) {
    state->status_text = "No active pane";
    return false;
  }

  CustomSeriesEditorState &editor = state->custom_series;
  CustomPythonSeries spec;
  if (!prepare_custom_series_spec(&editor, state, true, &spec)) return false;

  CustomSeriesEditorRequest req;
  std::string err;
  if (!build_editor_eval_request(session, spec, true, state->active_tab_index, tab_state->active_pane_index,
                                 editor.name, editor.name, &req, &err)) {
    state->error_text = err;
    state->open_error_popup = true;
    state->status_text = "Custom series failed";
    return false;
  }

  editor.pending_request_id = ensure_evaluator(session).enqueueEditorEval(std::move(req));
  editor.evaluating = true;
  state->status_text = "Applying custom series...";
  return true;
}

}  // namespace

struct AsyncCustomSeriesEvaluator::Impl {
  explicit Impl(int request_timeout_ms)
      : request_timeout_ms_(std::max(50, request_timeout_ms)),
        script_path_((repo_root() / "openpilot" / "tools" / "jotpluggler" / "math_eval.py").string()) {
    worker_thread_ = std::thread([this]() { worker_loop(); });
  }

  ~Impl() {
    {
      std::lock_guard<std::mutex> lock(mutex_);
      stop_requested_ = true;
      stop_flag_.store(true);
    }
    cv_.notify_all();
    if (worker_thread_.joinable()) {
      worker_thread_.join();
    }
    shutdown_worker(false);
  }

  uint64_t enqueueRefresh(CustomSeriesRefreshRequest request) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (pending_refresh_.has_value()) {
      coalesced_refresh_count_.fetch_add(1);
    }
    const uint64_t gen = ++current_refresh_generation_;
    request.generation = gen;
    pending_refresh_ = std::move(request);
    completed_refreshes_.clear();
    cv_.notify_all();
    return gen;
  }

  uint64_t enqueueEditorEval(CustomSeriesEditorRequest request) {
    std::lock_guard<std::mutex> lock(mutex_);
    const uint64_t id = ++current_editor_request_id_;
    request.request_id = id;
    pending_editor_ = std::move(request);
    completed_editor_.reset();
    cv_.notify_all();
    return id;
  }

  void invalidateRefresh() {
    std::lock_guard<std::mutex> lock(mutex_);
    ++current_refresh_generation_;
    pending_refresh_.reset();
    completed_refreshes_.clear();
  }

  void invalidateEditor() {
    std::lock_guard<std::mutex> lock(mutex_);
    ++current_editor_request_id_;
    pending_editor_.reset();
    completed_editor_.reset();
  }

  uint64_t currentRefreshGeneration() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return current_refresh_generation_;
  }

  bool consumeRefreshResults(std::vector<CustomSeriesRefreshBatchResult> *out) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (completed_refreshes_.empty()) return false;
    *out = std::move(completed_refreshes_);
    completed_refreshes_.clear();
    return true;
  }

  bool consumeEditorResult(CustomSeriesEditorResult *out) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!completed_editor_.has_value()) return false;
    *out = std::move(*completed_editor_);
    completed_editor_.reset();
    return true;
  }

  bool hasPendingWork() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return busy_ || pending_refresh_.has_value() || pending_editor_.has_value();
  }

  void waitForIdle() {
    std::unique_lock<std::mutex> lock(mutex_);
    idle_cv_.wait(lock, [this]() {
      return !busy_ && !pending_refresh_.has_value() && !pending_editor_.has_value();
    });
  }

  void setRequestTimeoutMs(int timeout_ms) {
    request_timeout_ms_.store(std::max(50, timeout_ms));
  }

  int workerPid() const { return worker_pid_.load(); }
  uint64_t workerSpawnCount() const { return worker_spawn_count_.load(); }
  uint64_t completedRefreshBatches() const { return completed_refresh_batches_.load(); }
  uint64_t coalescedRefreshCount() const { return coalesced_refresh_count_.load(); }

private:
  bool ensure_worker() {
    if (pid_ > 0 && stdin_fd_ >= 0 && stdout_fd_ >= 0) {
      int status = 0;
      const pid_t res = ::waitpid(pid_, &status, WNOHANG);
      if (res == 0) {
        return true;
      }
      // Worker exited unexpectedly; clean up fds and respawn.
      close_pipes();
      pid_ = -1;
      worker_pid_.store(-1);
      worker_synced_paths_version_ = 0;
    }

    int stdin_pipe[2] = {-1, -1};
    int stdout_pipe[2] = {-1, -1};
    if (::pipe(stdin_pipe) != 0) return false;
    if (::pipe(stdout_pipe) != 0) {
      ::close(stdin_pipe[0]);
      ::close(stdin_pipe[1]);
      return false;
    }

    posix_spawn_file_actions_t actions;
    posix_spawn_file_actions_init(&actions);
    posix_spawn_file_actions_adddup2(&actions, stdin_pipe[0], STDIN_FILENO);
    posix_spawn_file_actions_adddup2(&actions, stdout_pipe[1], STDOUT_FILENO);
    posix_spawn_file_actions_addclose(&actions, stdin_pipe[0]);
    posix_spawn_file_actions_addclose(&actions, stdin_pipe[1]);
    posix_spawn_file_actions_addclose(&actions, stdout_pipe[0]);
    posix_spawn_file_actions_addclose(&actions, stdout_pipe[1]);

    std::string py_bin = "python3";
    std::string script = script_path_;
    std::string worker_flag = "--worker";
    char *argv[] = {py_bin.data(), script.data(), worker_flag.data(), nullptr};

    pid_t child_pid = -1;
    const int spawn_rc = ::posix_spawnp(&child_pid, "python3", &actions, nullptr, argv, environ);
    posix_spawn_file_actions_destroy(&actions);

    ::close(stdin_pipe[0]);
    ::close(stdout_pipe[1]);

    if (spawn_rc != 0 || child_pid <= 0) {
      ::close(stdin_pipe[1]);
      ::close(stdout_pipe[0]);
      return false;
    }

    set_fd_nonblock_and_cloexec(stdin_pipe[1]);
    set_fd_nonblock_and_cloexec(stdout_pipe[0]);

    pid_ = child_pid;
    stdin_fd_ = stdin_pipe[1];
    stdout_fd_ = stdout_pipe[0];
    worker_synced_paths_version_ = 0;
    worker_pid_.store(static_cast<int>(pid_));
    worker_spawn_count_.fetch_add(1);
    return true;
  }

  void close_pipes() {
    if (stdin_fd_ >= 0) {
      ::close(stdin_fd_);
      stdin_fd_ = -1;
    }
    if (stdout_fd_ >= 0) {
      ::close(stdout_fd_);
      stdout_fd_ = -1;
    }
  }

  void shutdown_worker(bool forceful) {
    close_pipes();
    if (pid_ <= 0) {
      worker_pid_.store(-1);
      worker_synced_paths_version_ = 0;
      return;
    }
    int status = 0;
    bool reaped = false;
    if (!forceful) {
      const auto grace_end = std::chrono::steady_clock::now() + std::chrono::milliseconds(300);
      while (std::chrono::steady_clock::now() < grace_end) {
        const pid_t r = ::waitpid(pid_, &status, WNOHANG);
        if (r == pid_ || (r < 0 && errno == ECHILD)) {
          reaped = true;
          break;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
      }
      if (!reaped) {
        ::kill(pid_, SIGTERM);
        const auto term_end = std::chrono::steady_clock::now() + std::chrono::milliseconds(200);
        while (std::chrono::steady_clock::now() < term_end) {
          const pid_t r = ::waitpid(pid_, &status, WNOHANG);
          if (r == pid_ || (r < 0 && errno == ECHILD)) {
            reaped = true;
            break;
          }
          std::this_thread::sleep_for(std::chrono::milliseconds(5));
        }
      }
    }
    if (!reaped) {
      ::kill(pid_, SIGKILL);
      while (::waitpid(pid_, &status, 0) < 0 && errno == EINTR) {}
    }
    pid_ = -1;
    worker_pid_.store(-1);
    worker_synced_paths_version_ = 0;
  }

  IoStatus send_and_recv(const json11::Json &req_json,
                         const std::vector<uint8_t> &req_bin,
                         json11::Json *resp_json,
                         std::vector<uint8_t> *resp_bin) {
    const auto deadline = std::chrono::steady_clock::now()
                        + std::chrono::milliseconds(request_timeout_ms_.load());
    const std::string json_str = req_json.dump();
    uint8_t header[kFrameHeaderBytes];
    encode_le32(header, static_cast<uint32_t>(json_str.size()));
    encode_le64(header + 4, static_cast<uint64_t>(req_bin.size()));

    IoStatus st = write_all_with_timeout(stdin_fd_, header, kFrameHeaderBytes, deadline, stop_flag_);
    if (st != IoStatus::Ok) return st;
    if (!json_str.empty()) {
      st = write_all_with_timeout(stdin_fd_, reinterpret_cast<const uint8_t *>(json_str.data()),
                                  json_str.size(), deadline, stop_flag_);
      if (st != IoStatus::Ok) return st;
    }
    if (!req_bin.empty()) {
      st = write_all_with_timeout(stdin_fd_, req_bin.data(), req_bin.size(), deadline, stop_flag_);
      if (st != IoStatus::Ok) return st;
    }

    uint8_t resp_header[kFrameHeaderBytes];
    st = read_exact_with_timeout(stdout_fd_, resp_header, kFrameHeaderBytes, deadline, stop_flag_);
    if (st != IoStatus::Ok) return st;
    const uint32_t resp_json_len = decode_le32(resp_header);
    const uint64_t resp_bin_len = decode_le64(resp_header + 4);

    std::string resp_json_str(resp_json_len, '\0');
    if (resp_json_len > 0) {
      st = read_exact_with_timeout(stdout_fd_, reinterpret_cast<uint8_t *>(resp_json_str.data()),
                                   resp_json_len, deadline, stop_flag_);
      if (st != IoStatus::Ok) return st;
    }
    resp_bin->resize(static_cast<size_t>(resp_bin_len));
    if (resp_bin_len > 0) {
      st = read_exact_with_timeout(stdout_fd_, resp_bin->data(), resp_bin->size(), deadline, stop_flag_);
      if (st != IoStatus::Ok) return st;
    }

    std::string parse_err;
    *resp_json = json11::Json::parse(resp_json_str, parse_err);
    if (!parse_err.empty() || !resp_json->is_object()) {
      return IoStatus::BrokenPipe;
    }
    return IoStatus::Ok;
  }

  std::vector<CustomSeriesCurveOutcome> make_error_outcomes(const std::vector<CustomSeriesEvalTarget> &curves,
                                                            const std::string &error_msg) {
    std::vector<CustomSeriesCurveOutcome> outcomes;
    outcomes.reserve(curves.size());
    for (const CustomSeriesEvalTarget &target : curves) {
      outcomes.push_back(CustomSeriesCurveOutcome{
        .target = target,
        .ok = false,
        .error = error_msg,
      });
    }
    return outcomes;
  }

  std::vector<CustomSeriesCurveOutcome> eval_batch_with_recovery(
      const std::vector<CustomSeriesSnapshotSeries> &all_series,
      const std::vector<CustomSeriesEvalTarget> &curves) {
    if (curves.empty()) return {};

    // Deduplicate only the series needed by this sub-batch.
    std::unordered_set<std::string> needed_paths;
    for (const CustomSeriesEvalTarget &c : curves) {
      const std::set<std::string> refs = collect_custom_series_paths(c.spec, c.spec.globals_code, c.spec.function_code);
      needed_paths.insert(refs.begin(), refs.end());
    }

    json11::Json::array series_json;
    std::vector<uint8_t> bin_payload;
    size_t total_bytes = 0;
    for (const CustomSeriesSnapshotSeries &s : all_series) {
      if (needed_paths.find(s.path) == needed_paths.end()) continue;
      total_bytes += (s.times.size() + s.values.size()) * sizeof(double);
    }
    bin_payload.reserve(total_bytes);

    for (const CustomSeriesSnapshotSeries &s : all_series) {
      if (needed_paths.find(s.path) == needed_paths.end()) continue;
      const size_t t_off = bin_payload.size();
      const size_t t_bytes = s.times.size() * sizeof(double);
      bin_payload.resize(t_off + t_bytes);
      if (t_bytes > 0) std::memcpy(bin_payload.data() + t_off, s.times.data(), t_bytes);

      const size_t v_off = bin_payload.size();
      const size_t v_bytes = s.values.size() * sizeof(double);
      bin_payload.resize(v_off + v_bytes);
      if (v_bytes > 0) std::memcpy(bin_payload.data() + v_off, s.values.data(), v_bytes);

      series_json.push_back(json11::Json::object{
        {"path", s.path},
        {"t_offset", static_cast<double>(t_off)},
        {"t_count", static_cast<int>(s.times.size())},
        {"v_offset", static_cast<double>(v_off)},
        {"v_count", static_cast<int>(s.values.size())},
      });
    }

    json11::Json::array curves_json;
    for (size_t i = 0; i < curves.size(); ++i) {
      const CustomPythonSeries &spec = curves[i].spec;
      json11::Json::array add_json(spec.additional_sources.begin(), spec.additional_sources.end());
      curves_json.push_back(json11::Json::object{
        {"id", static_cast<int>(i)},
        {"linked_source", spec.linked_source},
        {"additional_sources", std::move(add_json)},
        {"globals_code", spec.globals_code},
        {"function_code", spec.function_code},
      });
    }

    const json11::Json batch_req = json11::Json::object{
      {"op", "eval_batch"},
      {"series", std::move(series_json)},
      {"curves", std::move(curves_json)},
    };

    constexpr int kMaxAttempts = 2;
    for (int attempt = 0; attempt < kMaxAttempts; ++attempt) {
      if (stop_flag_.load()) return {};
      if (!ensure_worker()) {
        return make_error_outcomes(curves, "Failed to start Python worker process");
      }

      if (worker_synced_paths_version_ != cached_paths_version_) {
        json11::Json::array paths_json(cached_paths_.begin(), cached_paths_.end());
        const json11::Json paths_req = json11::Json::object{
          {"op", "set_paths"},
          {"paths", std::move(paths_json)},
        };
        json11::Json paths_resp;
        std::vector<uint8_t> empty_in;
        std::vector<uint8_t> empty_out;
        const IoStatus pst = send_and_recv(paths_req, empty_in, &paths_resp, &empty_out);
        if (pst == IoStatus::Canceled) return {};
        if (pst == IoStatus::Timeout) {
          shutdown_worker(true);
          return make_error_outcomes(curves, "Custom series evaluation timed out");
        }
        if (pst != IoStatus::Ok || !paths_resp["ok"].bool_value()) {
          shutdown_worker(true);
          continue;
        }
        worker_synced_paths_version_ = cached_paths_version_;
      }

      json11::Json resp_json;
      std::vector<uint8_t> resp_bin;
      const IoStatus st = send_and_recv(batch_req, bin_payload, &resp_json, &resp_bin);
      if (st == IoStatus::Canceled) return {};
      if (st == IoStatus::Timeout) {
        shutdown_worker(true);
        return make_error_outcomes(curves, "Custom series evaluation timed out");
      }
      if (st != IoStatus::Ok || !resp_json["ok"].bool_value()) {
        shutdown_worker(true);
        continue;
      }

      std::vector<CustomSeriesCurveOutcome> outcomes;
      outcomes.reserve(curves.size());
      const auto &res_arr = resp_json["results"].array_items();
      std::unordered_map<int, const json11::Json *> by_id;
      for (const json11::Json &item : res_arr) {
        by_id[item["id"].int_value()] = &item;
      }

      for (size_t i = 0; i < curves.size(); ++i) {
        CustomSeriesCurveOutcome out;
        out.target = curves[i];
        auto it = by_id.find(static_cast<int>(i));
        if (it == by_id.end()) {
          out.ok = false;
          out.error = "Missing worker response for custom series";
          outcomes.push_back(std::move(out));
          continue;
        }
        const json11::Json &item = *it->second;
        if (!item["ok"].bool_value()) {
          out.ok = false;
          const std::string err_text = util::strip(item["error"].string_value());
          out.error = err_text.empty() ? "Python evaluation failed" : err_text;
          outcomes.push_back(std::move(out));
          continue;
        }

        const size_t t_off = static_cast<size_t>(item["t_offset"].number_value());
        const size_t t_cnt = static_cast<size_t>(item["t_count"].int_value());
        const size_t v_off = static_cast<size_t>(item["v_offset"].number_value());
        const size_t v_cnt = static_cast<size_t>(item["v_count"].int_value());
        const size_t t_bytes = t_cnt * sizeof(double);
        const size_t v_bytes = v_cnt * sizeof(double);
        if (t_cnt < 2 || t_cnt != v_cnt
            || t_off + t_bytes > resp_bin.size()
            || v_off + v_bytes > resp_bin.size()) {
          out.ok = false;
          out.error = "Custom series returned invalid output";
          outcomes.push_back(std::move(out));
          continue;
        }

        out.xs.resize(t_cnt);
        out.ys.resize(v_cnt);
        std::memcpy(out.xs.data(), resp_bin.data() + t_off, t_bytes);
        std::memcpy(out.ys.data(), resp_bin.data() + v_off, v_bytes);
        out.ok = true;
        outcomes.push_back(std::move(out));
      }
      return outcomes;
    }

    return make_error_outcomes(curves, "Python worker process exited unexpectedly");
  }

  void worker_loop() {
    sigset_t sigpipe_set;
    sigemptyset(&sigpipe_set);
    sigaddset(&sigpipe_set, SIGPIPE);
    pthread_sigmask(SIG_BLOCK, &sigpipe_set, nullptr);

    while (true) {
      std::optional<CustomSeriesEditorRequest> editor_req;
      std::optional<CustomSeriesRefreshRequest> refresh_req;
      {
        std::unique_lock<std::mutex> lock(mutex_);
        cv_.wait(lock, [this]() {
          return stop_requested_ || pending_editor_.has_value() || pending_refresh_.has_value();
        });
        if (stop_requested_) {
          break;
        }
        if (pending_editor_.has_value()) {
          editor_req = std::move(pending_editor_);
          pending_editor_.reset();
        } else if (pending_refresh_.has_value()) {
          refresh_req = std::move(pending_refresh_);
          pending_refresh_.reset();
        }
        busy_ = true;
      }

      if (editor_req.has_value()) {
        if (editor_req->paths.has_value()) {
          cached_paths_ = std::move(*editor_req->paths);
          ++cached_paths_version_;
        }
        CustomSeriesEvalTarget target;
        target.curve_name = editor_req->curve_name;
        target.runtime_only = true;
        target.spec = editor_req->spec;
        std::vector<CustomSeriesCurveOutcome> outcomes =
          eval_batch_with_recovery(editor_req->series, {target});

        CustomSeriesEditorResult res;
        res.request_id = editor_req->request_id;
        res.apply_to_pane = editor_req->apply_to_pane;
        res.tab_index = editor_req->tab_index;
        res.pane_index = editor_req->pane_index;
        res.curve_name = std::move(editor_req->curve_name);
        res.preview_label = std::move(editor_req->preview_label);
        res.spec = std::move(editor_req->spec);
        if (!outcomes.empty() && outcomes[0].ok) {
          res.ok = true;
          res.xs = std::move(outcomes[0].xs);
          res.ys = std::move(outcomes[0].ys);
        } else {
          res.ok = false;
          res.error = outcomes.empty() ? "Python evaluation failed" : std::move(outcomes[0].error);
        }

        std::lock_guard<std::mutex> lock(mutex_);
        if (res.request_id == current_editor_request_id_) {
          completed_editor_ = std::move(res);
        }
        busy_ = false;
        idle_cv_.notify_all();
        continue;
      }

      if (refresh_req.has_value()) {
        if (refresh_req->paths.has_value()) {
          cached_paths_ = std::move(*refresh_req->paths);
          ++cached_paths_version_;
        }

        if (!refresh_req->priority_curves.empty()) {
          std::vector<CustomSeriesCurveOutcome> priority_outcomes =
            eval_batch_with_recovery(refresh_req->series, refresh_req->priority_curves);
          if (!priority_outcomes.empty()) {
            std::lock_guard<std::mutex> lock(mutex_);
            if (refresh_req->generation == current_refresh_generation_) {
              completed_refreshes_.push_back(CustomSeriesRefreshBatchResult{
                .generation = refresh_req->generation,
                .is_priority = true,
                .outcomes = std::move(priority_outcomes),
              });
              completed_refresh_batches_.fetch_add(1);
            }
          }
        }

        bool run_background = !refresh_req->background_curves.empty();
        if (run_background) {
          std::lock_guard<std::mutex> lock(mutex_);
          if (stop_requested_ || pending_refresh_.has_value()
              || refresh_req->generation != current_refresh_generation_) {
            run_background = false;
          }
        }

        if (run_background) {
          std::vector<CustomSeriesCurveOutcome> bg_outcomes =
            eval_batch_with_recovery(refresh_req->series, refresh_req->background_curves);
          if (!bg_outcomes.empty()) {
            std::lock_guard<std::mutex> lock(mutex_);
            if (refresh_req->generation == current_refresh_generation_) {
              completed_refreshes_.push_back(CustomSeriesRefreshBatchResult{
                .generation = refresh_req->generation,
                .is_priority = false,
                .outcomes = std::move(bg_outcomes),
              });
              completed_refresh_batches_.fetch_add(1);
            }
          }
        }

        std::lock_guard<std::mutex> lock(mutex_);
        busy_ = false;
        idle_cv_.notify_all();
      }
    }

    shutdown_worker(false);
  }

  std::atomic<int> request_timeout_ms_{10000};
  std::string script_path_;

  mutable std::mutex mutex_;
  std::condition_variable cv_;
  std::condition_variable idle_cv_;
  std::thread worker_thread_;
  bool stop_requested_ = false;
  std::atomic<bool> stop_flag_{false};
  bool busy_ = false;
  uint64_t current_refresh_generation_ = 0;
  uint64_t current_editor_request_id_ = 0;
  std::optional<CustomSeriesRefreshRequest> pending_refresh_;
  std::optional<CustomSeriesEditorRequest> pending_editor_;
  std::vector<CustomSeriesRefreshBatchResult> completed_refreshes_;
  std::optional<CustomSeriesEditorResult> completed_editor_;

  // Worker-thread-only state
  pid_t pid_ = -1;
  int stdin_fd_ = -1;
  int stdout_fd_ = -1;
  std::vector<std::string> cached_paths_;
  uint64_t cached_paths_version_ = 1;
  uint64_t worker_synced_paths_version_ = 0;

  // Diagnostics
  std::atomic<int> worker_pid_{-1};
  std::atomic<uint64_t> worker_spawn_count_{0};
  std::atomic<uint64_t> completed_refresh_batches_{0};
  std::atomic<uint64_t> coalesced_refresh_count_{0};
};

AsyncCustomSeriesEvaluator::AsyncCustomSeriesEvaluator(int request_timeout_ms)
    : impl_(std::make_unique<Impl>(request_timeout_ms)) {}

AsyncCustomSeriesEvaluator::~AsyncCustomSeriesEvaluator() = default;

uint64_t AsyncCustomSeriesEvaluator::enqueueRefresh(CustomSeriesRefreshRequest request) {
  return impl_->enqueueRefresh(std::move(request));
}

uint64_t AsyncCustomSeriesEvaluator::enqueueEditorEval(CustomSeriesEditorRequest request) {
  return impl_->enqueueEditorEval(std::move(request));
}

void AsyncCustomSeriesEvaluator::invalidateRefresh() {
  impl_->invalidateRefresh();
}

void AsyncCustomSeriesEvaluator::invalidateEditor() {
  impl_->invalidateEditor();
}

uint64_t AsyncCustomSeriesEvaluator::currentRefreshGeneration() const {
  return impl_->currentRefreshGeneration();
}

bool AsyncCustomSeriesEvaluator::consumeRefreshResults(std::vector<CustomSeriesRefreshBatchResult> *out) {
  return impl_->consumeRefreshResults(out);
}

bool AsyncCustomSeriesEvaluator::consumeEditorResult(CustomSeriesEditorResult *out) {
  return impl_->consumeEditorResult(out);
}

bool AsyncCustomSeriesEvaluator::hasPendingWork() const {
  return impl_->hasPendingWork();
}

void AsyncCustomSeriesEvaluator::waitForIdle() {
  impl_->waitForIdle();
}

void AsyncCustomSeriesEvaluator::setRequestTimeoutMs(int timeout_ms) {
  impl_->setRequestTimeoutMs(timeout_ms);
}

int AsyncCustomSeriesEvaluator::workerPid() const {
  return impl_->workerPid();
}

uint64_t AsyncCustomSeriesEvaluator::workerSpawnCount() const {
  return impl_->workerSpawnCount();
}

uint64_t AsyncCustomSeriesEvaluator::completedRefreshBatches() const {
  return impl_->completedRefreshBatches();
}

uint64_t AsyncCustomSeriesEvaluator::coalescedRefreshCount() const {
  return impl_->coalescedRefreshCount();
}

void open_custom_series_editor(UiState *state, const std::string &preferred_source) {
  CustomSeriesEditorState &editor = state->custom_series;
  if (!editor.open && editor.name.empty() && editor.linked_source.empty() && editor.function_code == "return value") {
    editor.focus_name = true;
  }
  if (editor.linked_source.empty() && !preferred_source.empty()) {
    editor.linked_source = preferred_source;
  }
  editor.open = true;
  editor.request_select = true;
}

std::string preferred_custom_series_source(const Pane &pane) {
  for (const Curve &curve : pane.curves) {
    if (!curve.name.empty() && curve.name.front() == '/') {
      return curve.name;
    }
    if (curve.custom_python.has_value() && !curve.custom_python->linked_source.empty()) {
      return curve.custom_python->linked_source;
    }
  }
  return {};
}

void refresh_all_custom_curves(AppSession *session, UiState *state) {
  const bool has_route_data = session->route_data.has_time_range && !session->route_data.series.empty();
  const int active_tab = (state != nullptr && !session->layout.tabs.empty())
    ? std::clamp(state->active_tab_index, 0, static_cast<int>(session->layout.tabs.size()) - 1)
    : 0;

  CustomSeriesRefreshRequest request;
  std::unordered_set<std::string> snapshotted_paths;

  for (size_t ti = 0; ti < session->layout.tabs.size(); ++ti) {
    WorkspaceTab &tab = session->layout.tabs[ti];
    const bool is_active_tab = static_cast<int>(ti) == active_tab;
    for (size_t pi = 0; pi < tab.panes.size(); ++pi) {
      Pane &pane = tab.panes[pi];
      for (size_t ci = 0; ci < pane.curves.size(); ++ci) {
        Curve &curve = pane.curves[ci];
        if (!curve.custom_python.has_value()) {
          continue;
        }
        if (!session->layout_custom_python_trusted && !curve.runtime_only) {
          curve.xs.clear();
          curve.ys.clear();
          curve.runtime_error_message = "Custom Python execution disabled until external layout is trusted.";
          continue;
        }
        if (!has_route_data) {
          curve.runtime_error_message.clear();
          curve.xs.clear();
          curve.ys.clear();
          continue;
        }

        const CustomPythonSeries &spec = *curve.custom_python;
        const std::set<std::string> referenced_paths =
          collect_custom_series_paths(spec, spec.globals_code, spec.function_code);
        if (referenced_paths.empty()) {
          apply_curve_error(session, state, &curve,
                            "No input series referenced. Set an input timeseries or reference route paths in code.");
          continue;
        }

        std::string missing_path;
        for (const std::string &path : referenced_paths) {
          const RouteSeries *series = app_find_route_series(*session, path);
          if (series == nullptr || series->times.size() < 2 || series->times.size() != series->values.size()) {
            missing_path = path;
            break;
          }
        }
        if (!missing_path.empty()) {
          apply_curve_error(session, state, &curve, "Missing route series " + missing_path);
          continue;
        }

        for (const std::string &path : referenced_paths) {
          if (snapshotted_paths.insert(path).second) {
            const RouteSeries *series = app_find_route_series(*session, path);
            request.series.push_back(CustomSeriesSnapshotSeries{
              .path = path,
              .times = series->times,
              .values = series->values,
            });
          }
        }

        CustomSeriesEvalTarget target;
        target.tab_index = ti;
        target.pane_index = pi;
        target.curve_index = ci;
        target.curve_name = curve.name;
        target.runtime_only = curve.runtime_only;
        target.spec = spec;
        if (is_active_tab) {
          request.priority_curves.push_back(std::move(target));
        } else {
          request.background_curves.push_back(std::move(target));
        }
      }
    }
  }

  if (request.priority_curves.empty() && request.background_curves.empty()) {
    if (session->custom_series_evaluator) {
      session->custom_series_evaluator->invalidateRefresh();
    }
  } else {
    request.paths = snapshot_paths_if_changed(session);
    ensure_evaluator(session).enqueueRefresh(std::move(request));
  }
  ++session->data_generation;
}

void poll_async_custom_curves(AppSession *session, UiState *state) {
  if (!session->custom_series_evaluator) {
    return;
  }

  std::vector<CustomSeriesRefreshBatchResult> batches;
  if (session->custom_series_evaluator->consumeRefreshResults(&batches)) {
    const uint64_t expected_gen = session->custom_series_evaluator->currentRefreshGeneration();
    const bool has_route_data = session->route_data.has_time_range && !session->route_data.series.empty();
    bool any_updated = false;

    for (CustomSeriesRefreshBatchResult &batch : batches) {
      if (batch.generation != expected_gen || !has_route_data) {
        continue;
      }
      for (CustomSeriesCurveOutcome &outcome : batch.outcomes) {
        const CustomSeriesEvalTarget &t = outcome.target;
        if (t.tab_index >= session->layout.tabs.size()) continue;
        WorkspaceTab &tab = session->layout.tabs[t.tab_index];
        if (t.pane_index >= tab.panes.size()) continue;
        Pane &pane = tab.panes[t.pane_index];
        if (t.curve_index >= pane.curves.size()) continue;
        Curve &curve = pane.curves[t.curve_index];

        if (!curve.custom_python.has_value()) continue;
        if (curve.name != t.curve_name || curve.runtime_only != t.runtime_only) continue;
        if (!(*curve.custom_python == t.spec)) continue;
        if (!session->layout_custom_python_trusted && !curve.runtime_only) continue;

        if (outcome.ok) {
          curve.runtime_error_message.clear();
          curve.xs = std::move(outcome.xs);
          curve.ys = std::move(outcome.ys);
        } else {
          apply_curve_error(session, state, &curve, outcome.error);
        }
        any_updated = true;
      }
    }

    if (any_updated) {
      ++session->data_generation;
    }
  }

  CustomSeriesEditorResult editor_res;
  if (state != nullptr && session->custom_series_evaluator->consumeEditorResult(&editor_res)) {
    CustomSeriesEditorState &editor = state->custom_series;
    if (editor.evaluating && editor_res.request_id == editor.pending_request_id) {
      editor.evaluating = false;
      if (!editor_res.ok) {
        state->error_text = editor_res.error;
        state->open_error_popup = true;
        state->status_text = editor_res.apply_to_pane ? "Custom series failed" : "Custom series preview failed";
      } else if (!editor_res.apply_to_pane) {
        editor.preview_label = editor_res.preview_label;
        editor.preview_xs = std::move(editor_res.xs);
        editor.preview_ys = std::move(editor_res.ys);
        editor.preview_is_result = true;
        state->status_text = "Previewed custom series";
      } else {
        if (editor_res.tab_index >= 0
            && editor_res.tab_index < static_cast<int>(session->layout.tabs.size())) {
          WorkspaceTab &tab = session->layout.tabs[static_cast<size_t>(editor_res.tab_index)];
          if (editor_res.pane_index >= 0
              && editor_res.pane_index < static_cast<int>(tab.panes.size())) {
            const SketchLayout before_layout = session->layout;
            Pane &pane = tab.panes[static_cast<size_t>(editor_res.pane_index)];
            editor.preview_label = editor_res.curve_name;
            editor.preview_xs = editor_res.xs;
            editor.preview_ys = editor_res.ys;
            editor.preview_is_result = true;
            const bool inserted = upsert_custom_curve_in_pane(
              &tab,
              editor_res.pane_index,
              make_custom_curve(pane, editor_res.curve_name, editor_res.spec,
                                std::move(editor_res.xs), std::move(editor_res.ys)));
            ++session->data_generation;
            state->undo.push(before_layout);
            state->status_text = inserted ? "Created custom series " + editor_res.curve_name
                                          : "Updated custom series " + editor_res.curve_name;
          } else {
            state->status_text = "No active pane";
          }
        } else {
          state->status_text = "No active pane";
        }
      }
    }
  }
}

void flush_async_custom_curves(AppSession *session, UiState *state) {
  if (!session->custom_series_evaluator) {
    return;
  }
  session->custom_series_evaluator->waitForIdle();
  poll_async_custom_curves(session, state);
}

void draw_editor_source_panel(UiState *state, CustomSeriesEditorState &editor) {
  ImGui::TextWrapped("Input timeseries. Provides arguments time and value:");
  ImGui::SetNextItemWidth(-FLT_MIN);
  input_text_string("##custom_linked_source", &editor.linked_source, ImGuiInputTextFlags_ReadOnly);
  if (ImGui::BeginDragDropTarget()) {
    if (const ImGuiPayload *payload = ImGui::AcceptDragDropPayload("JOTP_BROWSER_PATH")) {
      editor.linked_source = static_cast<const char *>(payload->Data);
      editor.additional_sources.erase(
        std::remove(editor.additional_sources.begin(), editor.additional_sources.end(), editor.linked_source),
        editor.additional_sources.end());
      editor.preview_is_result = false;
    }
    ImGui::EndDragDropTarget();
  }
  if (ImGui::Button("Use Selected", ImVec2(120.0f, 0.0f)) && !state->selected_browser_path.empty()) {
    editor.linked_source = state->selected_browser_path;
    editor.additional_sources.erase(
      std::remove(editor.additional_sources.begin(), editor.additional_sources.end(), editor.linked_source),
      editor.additional_sources.end());
    editor.preview_is_result = false;
  }
  ImGui::SameLine();
  if (ImGui::Button("Clear", ImVec2(120.0f, 0.0f))) {
    editor.linked_source.clear();
    editor.preview_is_result = false;
  }

  ImGui::Spacing();
  ImGui::TextUnformatted("Additional source timeseries:");
  ImGui::SameLine();
  const CustomSeriesTemplate &tmpl = selected_custom_series_template(editor);
  if (tmpl.required_additional_sources > 0) {
    const bool ready = static_cast<int>(editor.additional_sources.size()) >= tmpl.required_additional_sources;
    ImGui::TextColored(ready ? color_rgb(58, 126, 73) : color_rgb(180, 122, 44), "%s", tmpl.requirement_text);
  }
  ImGui::SameLine();
  ImGui::BeginDisabled(editor.selected_additional_source < 0
                       || editor.selected_additional_source >= static_cast<int>(editor.additional_sources.size()));
  if (ImGui::Button("Remove Selected", ImVec2(140.0f, 0.0f))
      && editor.selected_additional_source >= 0
      && editor.selected_additional_source < static_cast<int>(editor.additional_sources.size())) {
    editor.additional_sources.erase(editor.additional_sources.begin()
      + static_cast<std::ptrdiff_t>(editor.selected_additional_source));
    editor.selected_additional_source = editor.additional_sources.empty()
      ? -1 : std::clamp(editor.selected_additional_source, 0, static_cast<int>(editor.additional_sources.size()) - 1);
    editor.preview_is_result = false;
  }
  ImGui::EndDisabled();

  if (ImGui::BeginChild("##custom_additional_sources", ImVec2(0.0f, 156.0f), ImGuiChildFlags_Borders)) {
    if (ImGui::BeginTable("##custom_additional_table", 2,
                          ImGuiTableFlags_Borders | ImGuiTableFlags_RowBg | ImGuiTableFlags_SizingStretchProp)) {
      ImGui::TableSetupColumn("id", ImGuiTableColumnFlags_WidthFixed, 42.0f);
      ImGui::TableSetupColumn("path", ImGuiTableColumnFlags_WidthStretch);
      for (size_t i = 0; i < editor.additional_sources.size(); ++i) {
        ImGui::TableNextRow();
        ImGui::TableNextColumn();
        ImGui::Text("v%zu", i + 1);
        ImGui::TableNextColumn();
        if (ImGui::Selectable(editor.additional_sources[i].c_str(),
                              editor.selected_additional_source == static_cast<int>(i),
                              ImGuiSelectableFlags_SpanAllColumns)) {
          editor.selected_additional_source = static_cast<int>(i);
        }
      }
      ImGui::EndTable();
    }
    if (ImGui::BeginDragDropTarget()) {
      if (const ImGuiPayload *payload = ImGui::AcceptDragDropPayload("JOTP_BROWSER_PATH")) {
        if (add_additional_source(&editor, static_cast<const char *>(payload->Data)))
          editor.preview_is_result = false;
      }
      ImGui::EndDragDropTarget();
    }
  }
  ImGui::EndChild();
  if (ImGui::Button("Add Selected", ImVec2(120.0f, 0.0f))) {
    for (const std::string &path : state->selected_browser_paths) {
      if (add_additional_source(&editor, path)) editor.preview_is_result = false;
    }
  }

  ImGui::Spacing();
  ImGui::SeparatorText("Function library");
  const auto &templates = custom_series_templates();
  if (ImGui::BeginChild("##custom_series_template_list", ImVec2(0.0f, 132.0f), ImGuiChildFlags_Borders)) {
    for (size_t i = 0; i < templates.size(); ++i) {
      if (ImGui::Selectable(templates[i].name, editor.selected_template == static_cast<int>(i),
                            ImGuiSelectableFlags_AllowDoubleClick)) {
        editor.selected_template = static_cast<int>(i);
        if (ImGui::IsMouseDoubleClicked(ImGuiMouseButton_Left)) {
          editor.globals_code = templates[i].globals_code;
          editor.function_code = templates[i].function_code;
          editor.preview_is_result = false;
        }
      }
    }
  }
  ImGui::EndChild();
  if (ImGui::Button("Use Selected Example")) {
    const auto &sel = selected_custom_series_template(editor);
    editor.globals_code = sel.globals_code;
    editor.function_code = sel.function_code;
    editor.preview_is_result = false;
  }
  ImGui::Spacing();
  ImGui::TextDisabled("Preview");
  ImGui::BeginChild("##custom_series_template_preview", ImVec2(0.0f, 0.0f), ImGuiChildFlags_Borders);
  ImGui::TextUnformatted(selected_custom_series_template(editor).preview_text);
  ImGui::EndChild();
}

void draw_editor_code_panel(CustomSeriesEditorState &editor, const Pane *active_pane) {
  const std::string name_status = active_pane != nullptr ? custom_series_name_status(*active_pane, editor.name) : "no active pane";
  ImGui::TextUnformatted("New name:");
  ImGui::SameLine();
  const bool name_error = name_status == "name required" || name_status == "cannot start with /";
  ImGui::TextColored(name_error ? color_rgb(200, 72, 64) : color_rgb(58, 126, 73), "%s", name_status.c_str());
  if (editor.focus_name) { ImGui::SetKeyboardFocusHere(); editor.focus_name = false; }
  ImGui::SetNextItemWidth(-FLT_MIN);
  input_text_string("##custom_series_name", &editor.name, ImGuiInputTextFlags_AutoSelectAll);

  ImGui::Spacing();
  ImGui::SeparatorText("Global variables");
  ImGui::SameLine();
  if (ImGui::SmallButton("Help")) editor.open_help = true;
  const float globals_h = std::max(96.0f, ImGui::GetContentRegionAvail().y * 0.28f);
  if (input_text_multiline_string("##custom_series_globals", &editor.globals_code,
                                  ImVec2(-FLT_MIN, globals_h), ImGuiInputTextFlags_AllowTabInput))
    editor.preview_is_result = false;

  ImGui::Spacing();
  ImGui::TextUnformatted("def calc(time, value):");
  const float func_h = std::max(180.0f, ImGui::GetContentRegionAvail().y - 16.0f);
  if (input_text_multiline_string("##custom_series_function", &editor.function_code,
                                  ImVec2(-FLT_MIN, func_h), ImGuiInputTextFlags_AllowTabInput))
    editor.preview_is_result = false;
}

void draw_custom_series_editor(AppSession *session, UiState *state) {
  CustomSeriesEditorState &editor = state->custom_series;
  if (!editor.open) return;

  WorkspaceTab *tab = app_active_tab(&session->layout, *state);
  TabUiState *tab_state = app_active_tab_state(state);
  Pane *active_pane = (tab && tab_state && tab_state->active_pane_index >= 0
                       && tab_state->active_pane_index < static_cast<int>(tab->panes.size()))
    ? &tab->panes[static_cast<size_t>(tab_state->active_pane_index)] : nullptr;
  if (editor.focus_name && active_pane && editor.name.empty())
    editor.name = next_custom_curve_name(*active_pane);

  draw_custom_series_help_popup(&editor);

  if (ImGui::BeginTabBar("##custom_series_tabs")) {
    if (ImGui::BeginTabItem("Single Function")) {
      const float footer_height = ImGui::GetFrameHeightWithSpacing() * 2.0f + 10.0f;
      if (ImGui::BeginChild("##custom_series_body",
                            ImVec2(0.0f, std::max(1.0f, ImGui::GetContentRegionAvail().y - footer_height)), ImGuiChildFlags_None)) {
        if (ImGui::BeginChild("##custom_series_preview_child",
                              ImVec2(0.0f, std::max(200.0f, ImGui::GetContentRegionAvail().y * 0.28f)), ImGuiChildFlags_Borders))
          draw_custom_series_preview(*session, &editor);
        ImGui::EndChild();
        ImGui::Spacing();

        if (ImGui::BeginTable("##custom_series_editor_table", 2,
                              ImGuiTableFlags_Resizable | ImGuiTableFlags_BordersInnerV | ImGuiTableFlags_SizingStretchProp,
                              ImVec2(0.0f, std::max(1.0f, ImGui::GetContentRegionAvail().y)))) {
          ImGui::TableSetupColumn("left", ImGuiTableColumnFlags_WidthFixed, 320.0f);
          ImGui::TableSetupColumn("right", ImGuiTableColumnFlags_WidthStretch);
          ImGui::TableNextColumn();
          if (ImGui::BeginChild("##custom_series_left", ImVec2(0.0f, 0.0f), ImGuiChildFlags_None))
            draw_editor_source_panel(state, editor);
          ImGui::EndChild();
          ImGui::TableNextColumn();
          if (ImGui::BeginChild("##custom_series_right", ImVec2(0.0f, 0.0f), ImGuiChildFlags_None))
            draw_editor_code_panel(editor, active_pane);
          ImGui::EndChild();
          ImGui::EndTable();
        }
      }
      ImGui::EndChild();

      ImGui::Spacing();
      if (ImGui::Button("New", ImVec2(120.0f, 0.0f))) {
        if (session->custom_series_evaluator) {
          session->custom_series_evaluator->invalidateEditor();
        }
        reset_custom_series_editor(&editor);
        if (!state->selected_browser_path.empty()) editor.linked_source = state->selected_browser_path;
        editor.open = true;
        editor.focus_name = true;
      }
      ImGui::SameLine();
      ImGui::BeginDisabled(editor.evaluating || !custom_series_template_ready(editor));
      if (ImGui::Button(editor.evaluating ? "Evaluating..." : "Preview Result", ImVec2(120.0f, 0.0f)))
        preview_custom_series_editor(session, state);
      ImGui::EndDisabled();
      if (ImGui::IsItemHovered(ImGuiHoveredFlags_AllowWhenDisabled) && !editor.evaluating && !custom_series_template_ready(editor)) {
        if (editor.linked_source.empty()) ImGui::SetTooltip("Choose an input timeseries first.");
        else ImGui::SetTooltip("%s", selected_custom_series_template(editor).requirement_text);
      }
      ImGui::SameLine();
      ImGui::BeginDisabled(editor.evaluating);
      if (ImGui::Button("Apply", ImVec2(120.0f, 0.0f))) apply_custom_series_editor(session, state);
      ImGui::EndDisabled();
      ImGui::SameLine();
      if (ImGui::Button("Close", ImVec2(120.0f, 0.0f))) {
        if (session->custom_series_evaluator) {
          session->custom_series_evaluator->invalidateEditor();
        }
        editor.evaluating = false;
        editor.pending_request_id = 0;
        editor.open = false;
        editor.request_select = false;
      }
      ImGui::EndTabItem();
    }
    ImGui::EndTabBar();
  }
}
