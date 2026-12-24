#include <cmath>
#include <cstdint>
#include <filesystem>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

#include "common/tests/native_test.h"
#include "tools/dbc/dbc.h"

namespace {

namespace dbc = tools::dbc;

void expectParseError(const std::string &content, const std::string &filename, int expected_line, const std::string &expected_substr) {
  bool threw = false;
  try {
    (void)dbc::Database::fromContent(content, filename);
  } catch (const std::runtime_error &err) {
    threw = true;
    const std::string msg = err.what();
    const std::string prefix = "[" + filename + ":" + std::to_string(expected_line) + "]";
    REQUIRE(msg.find(prefix) != std::string::npos);
    REQUIRE(msg.find(expected_substr) != std::string::npos);
  }
  REQUIRE(threw);
}

void test_flip_bit_and_msb_lsb() {
  REQUIRE(dbc::flipBitPos(0) == 7);
  REQUIRE(dbc::flipBitPos(7) == 0);
  REQUIRE(dbc::flipBitPos(8) == 15);
  REQUIRE(dbc::flipBitPos(15) == 8);

  // Little-endian signal
  dbc::Signal le;
  le.start_bit = 4;
  le.size = 12;
  le.is_little_endian = true;
  dbc::updateMsbLsb(&le);
  REQUIRE(le.lsb == 4);
  REQUIRE(le.msb == 15);

  // Big-endian signal starting at bit 7, length 12 -> occupies byte 0 (bits 7..0) and byte 1 (bits 7..4 => bit 12)
  dbc::Signal be;
  be.start_bit = 7;
  be.size = 12;
  be.is_little_endian = false;
  dbc::updateMsbLsb(&be);
  REQUIRE(be.msb == 7);
  REQUIRE(be.lsb == 12);
}

void test_can_bit_extraction_and_sign_extension() {
  // Single-byte unsigned & signed
  const uint8_t single[] = {0b11010110};
  dbc::Signal u4;
  u4.start_bit = 1;
  u4.size = 4;
  u4.is_little_endian = true;
  u4.is_signed = false;
  dbc::updateMsbLsb(&u4);
  // bits 4..1 of 0b11010110 -> 0b1011 = 11
  REQUIRE(dbc::rawSignalValue(u4, single, sizeof(single)) == 11.0);

  dbc::Signal s4 = u4;
  s4.is_signed = true;
  // 0b1011 as 4-bit signed two's complement is -5
  REQUIRE(dbc::rawSignalValue(s4, single, sizeof(single)) == -5.0);

  // Multi-byte little-endian signed with factor & offset
  // Bytes: 0xF0, 0xFF -> 16-bit LE = 0xFFF0 = -16
  const uint8_t le_bytes[] = {0xF0, 0xFF, 0x00, 0x00};
  dbc::Signal le16;
  le16.start_bit = 0;
  le16.size = 16;
  le16.is_little_endian = true;
  le16.is_signed = true;
  le16.factor = 0.5;
  le16.offset = 10.0;
  dbc::updateMsbLsb(&le16);
  REQUIRE(std::abs(dbc::rawSignalValue(le16, le_bytes, sizeof(le_bytes)) - 2.0) < 1e-9);

  // Multi-byte big-endian unsigned and signed
  // Bytes: 0x12, 0x34 -> 12-bit BE starting at bit 7: 0x123 = 291
  const uint8_t be_bytes[] = {0x12, 0x34};
  dbc::Signal be12;
  be12.start_bit = 7;
  be12.size = 12;
  be12.is_little_endian = false;
  be12.is_signed = false;
  dbc::updateMsbLsb(&be12);
  REQUIRE(dbc::rawSignalValue(be12, be_bytes, sizeof(be_bytes)) == 291.0);

  // Negative 12-bit BE: 0xFF, 0xE0 -> 0xFFE = -2
  const uint8_t be_neg[] = {0xFF, 0xE0};
  be12.is_signed = true;
  REQUIRE(dbc::rawSignalValue(be12, be_neg, sizeof(be_neg)) == -2.0);

  // Out-of-bounds data returns 0.0 safely
  REQUIRE(dbc::rawSignalValue(be12, be_neg, 0) == 0.0);
  dbc::Signal oob;
  oob.start_bit = 56;
  oob.size = 8;
  oob.is_little_endian = true;
  dbc::updateMsbLsb(&oob);
  REQUIRE(dbc::rawSignalValue(oob, be_neg, sizeof(be_neg)) == 0.0);
}

void test_multiplexing_and_case_insensitive_indicators() {
  const std::string content = R"(
BO_ 200 MUX_MSG: 8 ECU
 SG_ MUX_SEL M : 0|4@1+ (1,0) [0|15] "" XXX
 SG_ SIG_LOWER m2 : 8|8@1+ (1,0) [0|255] "" XXX
 SG_ SIG_UPPER M4 : 8|8@1+ (1,0) [0|255] "" XXX
 SG_ SIG_BARE m : 8|8@1+ (1,0) [0|255] "" XXX
 SG_ SIG_NORMAL : 16|8@1+ (1,0) [0|255] "" XXX

BO_ 201 ORPHAN_MUX: 8 ECU
 SG_ ORPHAN m3 : 0|8@1+ (1,0) [0|255] "" XXX
)";
  const dbc::Database db = dbc::Database::fromContent(content, "mux.dbc");
  const dbc::Message *msg = db.message(200);
  REQUIRE(msg != nullptr);
  REQUIRE(msg->multiplexor_index >= 0);

  auto findSig = [&](const std::string &name) -> const dbc::Signal & {
    for (const auto &sig : msg->signals) {
      if (sig.name == name) return sig;
    }
    throw std::runtime_error("signal not found: " + name);
  };

  const dbc::Signal &mux_sel = findSig("MUX_SEL");
  const dbc::Signal &sig_lower = findSig("SIG_LOWER");
  const dbc::Signal &sig_upper = findSig("SIG_UPPER");
  const dbc::Signal &sig_bare = findSig("SIG_BARE");
  const dbc::Signal &sig_normal = findSig("SIG_NORMAL");

  REQUIRE(mux_sel.type == dbc::Signal::Type::Multiplexor);
  REQUIRE(sig_lower.type == dbc::Signal::Type::Multiplexed);
  REQUIRE(sig_lower.multiplex_value == 2);
  REQUIRE(sig_upper.type == dbc::Signal::Type::Multiplexed);
  REQUIRE(sig_upper.multiplex_value == 4);
  REQUIRE(sig_bare.type == dbc::Signal::Type::Multiplexed);
  REQUIRE(sig_bare.multiplex_value == 0);
  REQUIRE(sig_normal.type == dbc::Signal::Type::Normal);

  const uint8_t frame_m2[] = {0x02, 0x2A, 0x07};
  REQUIRE(dbc::signalValue(mux_sel, *msg, frame_m2, sizeof(frame_m2)) == 2.0);
  REQUIRE(dbc::signalValue(sig_lower, *msg, frame_m2, sizeof(frame_m2)) == 42.0);
  REQUIRE(!dbc::signalValue(sig_upper, *msg, frame_m2, sizeof(frame_m2)).has_value());
  REQUIRE(!dbc::signalValue(sig_bare, *msg, frame_m2, sizeof(frame_m2)).has_value());
  REQUIRE(dbc::signalValue(sig_normal, *msg, frame_m2, sizeof(frame_m2)) == 7.0);

  const uint8_t frame_m4[] = {0x04, 0x63, 0x09};
  REQUIRE(!dbc::signalValue(sig_lower, *msg, frame_m4, sizeof(frame_m4)).has_value());
  REQUIRE(dbc::signalValue(sig_upper, *msg, frame_m4, sizeof(frame_m4)) == 99.0);

  const uint8_t frame_m0[] = {0x00, 0x11, 0x01};
  REQUIRE(dbc::signalValue(sig_bare, *msg, frame_m0, sizeof(frame_m0)) == 17.0);

  // Orphaned multiplexed signal without a multiplexor falls back to Normal
  const dbc::Message *orphan_msg = db.message(201);
  REQUIRE(orphan_msg != nullptr);
  REQUIRE(orphan_msg->signals.size() == 1);
  REQUIRE(orphan_msg->signals[0].type == dbc::Signal::Type::Normal);
  REQUIRE(orphan_msg->signals[0].multiplex_value == 0);
}

void test_comments_val_and_base10() {
  // Leading-zero address "0100" must parse as base-10 100 (NOT octal 64), size "08" as 8
  const std::string content = R"(VERSION "1.0"

BO_ 0100 BASE10_MSG: 08 ECU
 SG_ STATE : 0|8@1+ (1,0) [0|255] "" XXX

VAL_ 0100 STATE 0 "OFF" 1 "ON \"ACTIVE\"" 2 "FAULT";

CM_ BO_ 0100 "line1 with escaped \"; still inside
line2 with \"quotes\"
";
CM_ SG_ 0100 STATE "signal line1 \";
signal line2";
)";
  const dbc::Database db = dbc::Database::fromContent(content, "comments.dbc");
  REQUIRE(db.header() == "VERSION \"1.0\"\n\n");
  REQUIRE(db.message(64) == nullptr);
  const dbc::Message *msg = db.message(100);
  REQUIRE(msg != nullptr);
  REQUIRE(msg->size == 8);
  REQUIRE(msg->comment == "line1 with escaped \"; still inside\nline2 with \"quotes\"");
  REQUIRE(msg->signals.size() == 1);
  REQUIRE(msg->signals[0].comment == "signal line1 \";\nsignal line2");

  REQUIRE(msg->signals[0].val_desc.size() == 3);
  REQUIRE(msg->signals[0].val_desc[0] == std::pair<double, std::string>(0.0, "OFF"));
  REQUIRE(msg->signals[0].val_desc[1] == std::pair<double, std::string>(1.0, "ON \"ACTIVE\""));
  REQUIRE(msg->signals[0].val_desc[2] == std::pair<double, std::string>(2.0, "FAULT"));

  const std::vector<std::string> enums = db.enumNames(msg->signals[0]);
  REQUIRE(enums.size() == 3);
  REQUIRE(enums[0] == "OFF");
  REQUIRE(enums[1] == "ON \"ACTIVE\"");
  REQUIRE(enums[2] == "FAULT");
}

void test_parse_errors_report_filename_and_line() {
  expectParseError("\nBO_ bad_line\n", "bad_bo.dbc", 2, "Invalid BO_ line format");
  expectParseError("BO_ 100 M1: 8 ECU\nBO_ 100 M2: 8 ECU\n", "dup_bo.dbc", 2, "Duplicate message address");
  expectParseError("SG_ ORPHAN : 0|8@1+ (1,0) [0|255] \"\" XXX\n", "no_msg.dbc", 1, "Signal without current message");
  expectParseError("BO_ 100 M1: 8 ECU\n SG_ BAD\n", "bad_sg.dbc", 2, "Invalid SG_ line format");
  expectParseError("BO_ 100 M1: 8 ECU\n SG_ S1 X5 : 0|8@1+ (1,0) [0|255] \"\" XXX\n", "bad_mux.dbc", 2, "Invalid multiplex indicator");
  expectParseError("BO_ 100 M1: 8 ECU\n SG_ S1 M : 0|4@1+ (1,0) [0|15] \"\" XXX\n SG_ S2 M : 4|4@1+ (1,0) [0|15] \"\" XXX\n",
                   "multi_mux.dbc", 3, "Multiple multiplexor");
  expectParseError("BO_ 100 M1: 8 ECU\n SG_ S1 : 0|4@1+ (1,0) [0|15] \"\" XXX\n SG_ S1 : 4|4@1+ (1,0) [0|15] \"\" XXX\n",
                   "dup_sig.dbc", 3, "Duplicate signal name");
  expectParseError("BO_ 100 M1: 8 ECU\nVAL_ bad\n", "bad_val.dbc", 2, "Invalid VAL_ line format");
  expectParseError("BO_ 100 M1: 8 ECU\nCM_ BO_ 100 unterminated\n", "bad_cm_bo.dbc", 2, "Invalid message comment format");
  expectParseError("BO_ 100 M1: 8 ECU\nCM_ SG_ 100 S1 unterminated\n", "bad_cm_sg.dbc", 2, "Invalid signal comment format");
}

void test_message_size_bounds() {
  // Boundary sizes 0 (e.g. VECTOR__INDEPENDENT_SIG_MSG) and MAX_MESSAGE_SIZE (64) must parse cleanly.
  const std::string valid = R"(
BO_ 3221225472 VECTOR__INDEPENDENT_SIG_MSG: 0 Vector__XXX
BO_ 100 CANFD_MAX: 64 ECU
 SG_ PAYLOAD : 0|8@1+ (1,0) [0|255] "" XXX
)";
  const dbc::Database db = dbc::Database::fromContent(valid, "bounds.dbc");
  const dbc::Message *zero_msg = db.message(3221225472U);
  REQUIRE(zero_msg != nullptr);
  REQUIRE(zero_msg->size == 0);
  const dbc::Message *max_msg = db.message(100);
  REQUIRE(max_msg != nullptr);
  REQUIRE(max_msg->size == dbc::MAX_MESSAGE_SIZE);

  // Sizes exceeding MAX_MESSAGE_SIZE must fail with a parse error.
  expectParseError("BO_ 1 OVERSIZED_65: 65 XXX\n", "size_65.dbc", 1, "BO_ message size exceeds maximum");
  expectParseError("BO_ 1 TEST_MSG: 10000000 XXX\n", "size_10m.dbc", 1, "BO_ message size exceeds maximum");
  expectParseError("BO_ 1 MAX_U32: 4294967295 XXX\n", "size_u32max.dbc", 1, "BO_ message size exceeds maximum");

  // Values above UINT32_MAX must fail instead of wrapping to 0 on 64-bit platforms.
  expectParseError("BO_ 1 WRAP_U32: 4294967296 XXX\n", "size_wrap.dbc", 1, "Invalid BO_ message size");
  expectParseError("BO_ 4294967296 WRAP_ADDR: 8 XXX\n", "addr_wrap.dbc", 1, "Invalid BO_ message address");
}

void test_parse_all_opendbc_files() {
  std::vector<std::string> errors;
  int count = 0;
  for (const auto &entry : std::filesystem::directory_iterator(OPENDBC_FILE_PATH)) {
    if (!entry.is_regular_file() || entry.path().extension() != ".dbc") continue;
    ++count;
    try {
      const dbc::Database db(entry.path());
      (void)db;
    } catch (const std::exception &e) {
      errors.push_back(e.what());
    }
  }
  REQUIRE(count > 0);
  if (!errors.empty()) {
    for (const auto &err : errors) std::cerr << err << '\n';
  }
  REQUIRE(errors.empty());
}

void test_dbc_suite() {
  test_flip_bit_and_msb_lsb();
  test_can_bit_extraction_and_sign_extension();
  test_multiplexing_and_case_insensitive_indicators();
  test_comments_val_and_base10();
  test_parse_errors_report_filename_and_line();
  test_message_size_bounds();
  test_parse_all_opendbc_files();
}

}  // namespace

int main() {
  return run_native_test(test_dbc_suite);
}
