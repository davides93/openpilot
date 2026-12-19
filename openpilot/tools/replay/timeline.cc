#include "tools/replay/timeline.h"

#include <algorithm>
#include <array>
#include <fstream>
#include <map>
#include <unistd.h>
#include <vector>

#include "common/util.h"
#include "openpilot/cereal/gen/cpp/log.capnp.h"
#include "tools/replay/py_tools.h"

namespace {

std::string classifyQLogOp(const std::string &file) {
  if (file.find("https://") == 0 || file.find("http://") == 0) {
    return "download";
  }
  if (util::ends_with(file, ".bz2") || util::ends_with(file, ".zst")) {
    return "decompress";
  }
  char header[4] = {};
  std::ifstream stream(file, std::ios::binary);
  stream.read(header, sizeof(header));
  const std::string magic(header, stream.gcount());
  if (util::starts_with(magic, "BZh") || magic == "\x28\xB5\x2F\xFD") {
    return "decompress";
  }
  return {};
}

}  // namespace

Timeline::~Timeline() {
  should_exit_.store(true);
  if (thread_.joinable()) {
    thread_.join();
  }
}

void Timeline::initialize(const Route &route, uint64_t route_start_ts, bool local_cache,
                          std::function<void(std::shared_ptr<LogReader>)> callback) {
  thread_ = std::thread(&Timeline::buildTimeline, this, route, route_start_ts, local_cache, callback);
}

std::optional<uint64_t> Timeline::find(double cur_ts, FindFlag flag) const {
  for (const auto &entry : *getEntries()) {
    if (entry.type == TimelineType::Engaged) {
      if (flag == FindFlag::nextEngagement && entry.start_time > cur_ts) {
        return entry.start_time;
      } else if (flag == FindFlag::nextDisEngagement && entry.end_time > cur_ts) {
        return entry.end_time;
      }
    } else if (entry.start_time > cur_ts) {
      if ((flag == FindFlag::nextUserBookmark && entry.type == TimelineType::UserBookmark) ||
          (flag == FindFlag::nextInfo && entry.type == TimelineType::AlertInfo) ||
          (flag == FindFlag::nextWarning && entry.type == TimelineType::AlertWarning) ||
          (flag == FindFlag::nextCritical && entry.type == TimelineType::AlertCritical)) {
        return entry.start_time;
      }
    }
  }
  return std::nullopt;
}

std::optional<Timeline::Entry> Timeline::findAlertAtTime(double target_time) const {
  for (const auto &entry : *getEntries()) {
    if (entry.start_time > target_time) break;
    if (entry.end_time >= target_time && entry.type >= TimelineType::AlertInfo) {
      return entry;
    }
  }
  return std::nullopt;
}

void Timeline::buildTimeline(const Route &route, uint64_t route_start_ts, bool local_cache,
                             std::function<void(std::shared_ptr<LogReader>)> callback) {
  std::optional<size_t> current_engaged_idx, current_alert_idx;

  std::vector<int> expected_segments;
  std::vector<PyTools::BatchFetchRequest> batch_requests;
  std::map<int, std::string> local_uncompressed;

  for (const auto &segment : route.segments()) {
    if (should_exit_) return;
    if (segment.second.qlog.empty()) continue;

    expected_segments.push_back(segment.first);
    std::string op = classifyQLogOp(segment.second.qlog);
    if (!op.empty()) {
      batch_requests.push_back(PyTools::BatchFetchRequest{
          segment.first,
          std::move(op),
          segment.second.qlog,
          local_cache,
      });
    } else {
      local_uncompressed.emplace(segment.first, segment.second.qlog);
    }
  }

  std::map<int, std::shared_ptr<LogReader>> pending_logs;
  size_t next_commit_idx = 0;

  auto commitSegment = [&](const std::shared_ptr<LogReader> &log) {
    for (const Event &e : log->events) {
      double seconds = (e.mono_time - route_start_ts) / 1e9;
      if (e.which == cereal::Event::Which::SELFDRIVE_STATE) {
        capnp::FlatArrayMessageReader reader(e.data);
        auto cs = reader.getRoot<cereal::Event>().getSelfdriveState();
        updateEngagementStatus(cs, current_engaged_idx, seconds);
        updateAlertStatus(cs, current_alert_idx, seconds);
      } else if (e.which == cereal::Event::Which::USER_BOOKMARK) {
        staging_entries_.emplace_back(Entry{seconds, seconds, TimelineType::UserBookmark});
      }
    }

    // Sort and finalize the timeline entries
    auto entries = std::make_shared<std::vector<Entry>>(staging_entries_);
    std::sort(entries->begin(), entries->end(), [](auto &a, auto &b) { return a.start_time < b.start_time; });
    std::atomic_store(&timeline_entries_, std::move(entries));

    callback(log);  // Notify the callback once the log is processed
  };

  auto drainPending = [&]() {
    while (next_commit_idx < expected_segments.size() && !should_exit_) {
      int seg_num = expected_segments[next_commit_idx];
      auto it = pending_logs.find(seg_num);
      if (it == pending_logs.end()) break;

      auto log = std::move(it->second);
      pending_logs.erase(it);
      ++next_commit_idx;

      if (log && !log->events.empty()) {
        commitSegment(log);
      }
    }
  };

  for (const auto &[seg_num, path] : local_uncompressed) {
    if (should_exit_) return;
    std::string data = util::read_file(path);
    auto log = std::make_shared<LogReader>();
    if (!data.empty() && log->loadBytes(std::move(data), &should_exit_) && !log->events.empty()) {
      pending_logs[seg_num] = std::move(log);
    } else {
      pending_logs[seg_num] = nullptr;
    }
    drainPending();
  }

  if (!batch_requests.empty() && !should_exit_) {
    PyTools::batchFetch(
        batch_requests,
        [&](const PyTools::BatchFetchResult &res) {
          if (should_exit_) {
            if (res.is_temp && !res.local_path.empty()) {
              unlink(res.local_path.c_str());
            }
            return;
          }

          if (!res.error.empty() || res.local_path.empty()) {
            if (res.is_temp && !res.local_path.empty()) {
              unlink(res.local_path.c_str());
            }
            pending_logs[res.seg_num] = nullptr;
            drainPending();
            return;
          }

          std::string data = util::read_file(res.local_path);
          if (res.is_temp) {
            unlink(res.local_path.c_str());
          }
          if (should_exit_) return;

          auto log = std::make_shared<LogReader>();
          if (!data.empty() && log->loadBytes(std::move(data), &should_exit_) && !log->events.empty()) {
            pending_logs[res.seg_num] = std::move(log);
          } else {
            pending_logs[res.seg_num] = nullptr;
          }
          drainPending();
        },
        &should_exit_);
  }

  if (!should_exit_) {
    for (size_t i = next_commit_idx; i < expected_segments.size(); ++i) {
      int seg_num = expected_segments[i];
      if (pending_logs.find(seg_num) == pending_logs.end()) {
        pending_logs[seg_num] = nullptr;
      }
    }
    drainPending();
  }
}

void Timeline::updateEngagementStatus(const cereal::SelfdriveState::Reader &cs, std::optional<size_t> &idx, double seconds) {
  if (idx) staging_entries_[*idx].end_time = seconds;
  if (cs.getEnabled()) {
    if (!idx) {
      idx = staging_entries_.size();
      staging_entries_.emplace_back(Entry{seconds, seconds, TimelineType::Engaged});
    }
  } else {
    idx.reset();
  }
}

void Timeline::updateAlertStatus(const cereal::SelfdriveState::Reader &cs, std::optional<size_t> &idx, double seconds) {
  static auto alert_types = std::array{TimelineType::AlertInfo, TimelineType::AlertWarning, TimelineType::AlertCritical};

  Entry *entry = idx ? &staging_entries_[*idx] : nullptr;
  if (entry) entry->end_time = seconds;
  if (cs.getAlertSize() != cereal::SelfdriveState::AlertSize::NONE) {
    auto type = alert_types[(int)cs.getAlertStatus()];
    std::string text1 = cs.getAlertText1().cStr();
    std::string text2 = cs.getAlertText2().cStr();
    if (!entry || entry->type != type || entry->text1 != text1 || entry->text2 != text2) {
      idx = staging_entries_.size();
      staging_entries_.emplace_back(Entry{seconds, seconds, type, text1, text2});  // Start a new entry
    }
  } else {
    idx.reset();
  }
}
