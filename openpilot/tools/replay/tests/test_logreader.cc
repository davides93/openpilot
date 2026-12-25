#include <cstdint>
#include <cstring>
#include <string>
#include <vector>

#include "common/tests/native_test.h"
#include "openpilot/cereal/gen/cpp/log.capnp.h"
#include "openpilot/cereal/messaging/messaging.h"
#include "tools/replay/logreader.h"

namespace {

std::string serializeLegacyControlsState(uint64_t mono_time, bool valid,
                                         const std::string &alert_text1,
                                         const std::string &alert_text2) {
  MessageBuilder msg;
  auto evt = msg.initEvent(valid);
  evt.setLogMonoTime(mono_time);
  auto cs = evt.initControlsState();
  auto dep = cs.initDeprecated();
  dep.setActive(true);
  dep.setAlertSize(cereal::SelfdriveState::AlertSize::MID);
  dep.setAlertSound2(cereal::SelfdriveState::AudibleAlert::PROMPT);
  dep.setAlertStatus(cereal::SelfdriveState::AlertStatus::USER_PROMPT);
  dep.setAlertText1(alert_text1);
  dep.setAlertText2(alert_text2);
  dep.setAlertType("steerRequired");
  dep.setEnabled(true);
  dep.setEngageable(true);
  dep.setPersonality(cereal::LongitudinalPersonality::AGGRESSIVE);
  dep.setState(cereal::SelfdriveState::OpenpilotState::ENABLED);

  auto bytes = msg.toBytes();
  return std::string(reinterpret_cast<const char *>(bytes.begin()), bytes.size());
}

std::string serializeSelfdriveState(uint64_t mono_time, bool enabled) {
  MessageBuilder msg;
  auto evt = msg.initEvent(true);
  evt.setLogMonoTime(mono_time);
  auto ss = evt.initSelfdriveState();
  ss.setEnabled(enabled);

  auto bytes = msg.toBytes();
  return std::string(reinterpret_cast<const char *>(bytes.begin()), bytes.size());
}

void test_migrate_old_events_word_count_and_fields() {
  const uint64_t ts = 1234567890ULL;
  const std::string text1 = "Steering Required";
  const std::string text2 = "Hold Wheel";

  std::string raw = serializeLegacyControlsState(ts, true, text1, text2);

  LogReader log;
  REQUIRE(log.load(raw.data(), raw.size()));
  REQUIRE(log.events.size() == 2);

  const Event *migrated = nullptr;
  for (const auto &e : log.events) {
    if (e.which == cereal::Event::Which::SELFDRIVE_STATE) {
      migrated = &e;
      break;
    }
  }
  REQUIRE(migrated != nullptr);
  REQUIRE(migrated->mono_time == ts);

  // Verify the capnp message and that e.data.asBytes().size() matches the exact
  // serialized Cap'n Proto byte length rather than 8x that length.
  capnp::FlatArrayMessageReader reader(migrated->data);
  const size_t expected_words = static_cast<size_t>(reader.getEnd() - migrated->data.begin());
  const size_t expected_bytes = expected_words * sizeof(capnp::word);

  auto bytes = migrated->data.asBytes();
  REQUIRE(migrated->data.size() == expected_words);
  REQUIRE(bytes.size() == expected_bytes);
  REQUIRE(bytes.size() % sizeof(capnp::word) == 0);

  // Read the full byte slice to exercise the exact memory range published by Replay::publishMessage.
  std::vector<uint8_t> copy(bytes.size());
  std::memcpy(copy.data(), bytes.begin(), bytes.size());
  REQUIRE(copy.size() == expected_bytes);

  auto evt = reader.getRoot<cereal::Event>();
  REQUIRE(evt.getValid());
  REQUIRE(evt.getLogMonoTime() == ts);
  auto ss = evt.getSelfdriveState();
  REQUIRE(ss.getActive());
  REQUIRE(ss.getAlertSize() == cereal::SelfdriveState::AlertSize::MID);
  REQUIRE(ss.getAlertSound() == cereal::SelfdriveState::AudibleAlert::PROMPT);
  REQUIRE(ss.getAlertStatus() == cereal::SelfdriveState::AlertStatus::USER_PROMPT);
  REQUIRE(std::string(ss.getAlertText1().cStr()) == text1);
  REQUIRE(std::string(ss.getAlertText2().cStr()) == text2);
  REQUIRE(std::string(ss.getAlertType().cStr()) == "steerRequired");
  REQUIRE(ss.getEnabled());
  REQUIRE(ss.getEngageable());
  REQUIRE(ss.getPersonality() == cereal::LongitudinalPersonality::AGGRESSIVE);
  REQUIRE(ss.getState() == cereal::SelfdriveState::OpenpilotState::ENABLED);
}

void test_migrate_old_events_large_payload_bounds() {
  // Use a large alert text (~200 KB) so an 8x OOB read (~1.6 MB) would exceed
  // MonotonicBuffer's 1 MB chunk and deterministically fault under AddressSanitizer.
  const std::string large_text(200 * 1024, 'A');
  std::string raw = serializeLegacyControlsState(2000000000ULL, true, large_text, "B");

  LogReader log;
  REQUIRE(log.load(raw.data(), raw.size()));
  REQUIRE(log.events.size() == 2);

  const Event *migrated = nullptr;
  for (const auto &e : log.events) {
    if (e.which == cereal::Event::Which::SELFDRIVE_STATE) {
      migrated = &e;
      break;
    }
  }
  REQUIRE(migrated != nullptr);

  capnp::FlatArrayMessageReader reader(migrated->data);
  const size_t expected_words = static_cast<size_t>(reader.getEnd() - migrated->data.begin());
  const size_t expected_bytes = expected_words * sizeof(capnp::word);

  auto bytes = migrated->data.asBytes();
  REQUIRE(bytes.size() == expected_bytes);

  // Touch every byte in the slice to verify no out-of-bounds read occurs under ASan.
  volatile uint8_t checksum = 0;
  for (size_t i = 0; i < bytes.size(); ++i) {
    checksum ^= bytes[i];
  }
  (void)checksum;

  auto ss = reader.getRoot<cereal::Event>().getSelfdriveState();
  REQUIRE(std::string(ss.getAlertText1().cStr()) == large_text);
}

void test_modern_log_skips_migration() {
  std::string raw;
  raw += serializeLegacyControlsState(1000ULL, true, "Old", "Alert");
  raw += serializeSelfdriveState(2000ULL, false);

  LogReader log;
  REQUIRE(log.load(raw.data(), raw.size()));
  REQUIRE(log.events.size() == 2);

  int selfdrive_count = 0;
  for (const auto &e : log.events) {
    if (e.which == cereal::Event::Which::SELFDRIVE_STATE) {
      ++selfdrive_count;
      REQUIRE(e.mono_time == 2000ULL);
    }
  }
  REQUIRE(selfdrive_count == 1);
}

void run_all_tests() {
  test_migrate_old_events_word_count_and_fields();
  test_migrate_old_events_large_payload_bounds();
  test_modern_log_skips_migration();
}

}  // namespace

int main() {
  return run_native_test(run_all_tests);
}
