#include "tools/dbc/dbc.h"

#include <algorithm>
#include <cmath>
#include <fstream>
#include <limits>
#include <regex>
#include <sstream>
#include <stdexcept>
#include <tuple>

namespace tools::dbc {

namespace {

std::string trim(const std::string &value) {
  const auto first = value.find_first_not_of(" \t\r\n");
  if (first == std::string::npos) return {};
  return value.substr(first, value.find_last_not_of(" \t\r\n") - first + 1);
}

bool startsWith(const std::string &value, const char *prefix) {
  return value.rfind(prefix, 0) == 0;
}

std::string unescapeDbcString(std::string text) {
  for (size_t pos = 0; (pos = text.find("\\\"", pos)) != std::string::npos; ++pos) {
    text.replace(pos, 2, "\"");
  }
  return trim(text);
}

bool commentComplete(const std::string &line) {
  bool escaped = false;
  for (size_t i = 0; i < line.size(); ++i) {
    if (line[i] == '\\' && !escaped) {
      escaped = true;
      continue;
    }
    if (line[i] == '"' && !escaped) {
      size_t next = line.find_first_not_of(" \t\r\n", i + 1);
      if (next != std::string::npos && line[next] == ';') return true;
    }
    escaped = false;
  }
  return false;
}

[[noreturn]] void parseError(const std::string &filename, int line_number, const std::string &message, const std::string &line) {
  std::ostringstream out;
  out << "[" << filename << ":" << line_number << "] " << message << ": " << line;
  throw std::runtime_error(out.str());
}

uint32_t parseUint32Base10(const std::string &token, const std::string &filename, int line_number,
                           const std::string &message, const std::string &line) {
  if (token.empty() || token.front() == '-' || token.front() == '+') {
    parseError(filename, line_number, message, line);
  }
  size_t idx = 0;
  unsigned long value = 0;
  try {
    value = std::stoul(token, &idx, 10);
  } catch (const std::exception &) {
    parseError(filename, line_number, message, line);
  }
  if (idx != token.size() || value > std::numeric_limits<uint32_t>::max()) {
    parseError(filename, line_number, message, line);
  }
  return static_cast<uint32_t>(value);
}

int parseIntBase10(const std::string &token, const std::string &filename, int line_number,
                   const std::string &message, const std::string &line) {
  if (token.empty()) {
    parseError(filename, line_number, message, line);
  }
  size_t idx = 0;
  int value = 0;
  try {
    value = std::stoi(token, &idx, 10);
  } catch (const std::exception &) {
    parseError(filename, line_number, message, line);
  }
  if (idx != token.size()) {
    parseError(filename, line_number, message, line);
  }
  return value;
}

}  // namespace

void updateMsbLsb(Signal *signal) {
  if (signal->is_little_endian) {
    signal->lsb = signal->start_bit;
    signal->msb = signal->start_bit + signal->size - 1;
  } else {
    signal->lsb = flipBitPos(flipBitPos(signal->start_bit) + signal->size - 1);
    signal->msb = signal->start_bit;
  }
}

double rawSignalValue(const Signal &signal, const uint8_t *data, size_t data_size) {
  const int msb_byte = signal.msb / 8;
  if (msb_byte < 0 || msb_byte >= static_cast<int>(data_size) || signal.size <= 0) return 0.0;

  const int lsb_byte = signal.lsb / 8;
  uint64_t val = 0;
  if (msb_byte == lsb_byte) {
    val = (data[msb_byte] >> (signal.lsb & 7)) & ((1ULL << signal.size) - 1);
  } else {
    int bits = signal.size;
    int i = msb_byte;
    const int step = signal.is_little_endian ? -1 : 1;
    while (i >= 0 && i < static_cast<int>(data_size) && bits > 0) {
      const int msb = (i == msb_byte) ? signal.msb & 7 : 7;
      const int lsb = (i == lsb_byte) ? signal.lsb & 7 : 0;
      const int nbits = msb - lsb + 1;
      val = (val << nbits) | ((data[i] >> lsb) & ((1ULL << nbits) - 1));
      bits -= nbits;
      i += step;
    }
  }

  if (signal.is_signed && signal.size < 64 && (val & (1ULL << (signal.size - 1)))) {
    val |= ~((1ULL << signal.size) - 1);
  }

  return static_cast<int64_t>(val) * signal.factor + signal.offset;
}

std::optional<double> signalValue(const Signal &signal, const Message &message, const uint8_t *data, size_t data_size) {
  if (signal.multiplexor_index >= 0) {
    const Signal &multiplexor = message.signals[static_cast<size_t>(signal.multiplexor_index)];
    const double mux_value = rawSignalValue(multiplexor, data, data_size);
    if (std::llround(mux_value) != signal.multiplex_value) return std::nullopt;
  }
  return rawSignalValue(signal, data, data_size);
}

Database::Database(const std::filesystem::path &path) {
  std::ifstream file(path, std::ios::binary);
  if (!file) {
    throw std::runtime_error("Failed to open DBC " + path.string());
  }
  const std::string content((std::istreambuf_iterator<char>(file)), std::istreambuf_iterator<char>());
  parse(content, path.string());
}

Database Database::fromContent(const std::string &content, const std::string &filename) {
  Database db;
  db.parse(content, filename);
  return db;
}

const Message *Database::message(uint32_t address) const {
  auto it = messages_.find(address);
  return it == messages_.end() ? nullptr : &it->second;
}

std::vector<std::string> Database::enumNames(const Signal &signal) const {
  if (signal.val_desc.empty()) return {};
  int max_index = -1;
  for (const auto &[value, _] : signal.val_desc) {
    const double rounded = std::round(value);
    if (std::abs(value - rounded) > 1e-6 || rounded < 0.0 || rounded > 512.0) return {};
    max_index = std::max(max_index, static_cast<int>(rounded));
  }
  if (max_index < 0) return {};
  std::vector<std::string> names(static_cast<size_t>(max_index + 1));
  for (const auto &[value, text] : signal.val_desc) {
    names[static_cast<size_t>(std::llround(value))] = text;
  }
  return names;
}

void Database::parse(const std::string &content, const std::string &filename) {
  filename_ = filename;
  header_.clear();
  messages_.clear();

  std::istringstream stream(content);
  std::string raw_line;
  Message *current_message = nullptr;
  int line_number = 0;
  bool seen_first = false;

  while (std::getline(stream, raw_line)) {
    ++line_number;
    const int statement_line = line_number;
    const size_t first_nonspace = raw_line.find_first_not_of(" \t\r");
    std::string line = first_nonspace == std::string::npos ? std::string() : raw_line.substr(first_nonspace);
    if ((startsWith(line, "CM_ BO_") || startsWith(line, "CM_ SG_")) && !commentComplete(line)) {
      std::string continuation;
      while (std::getline(stream, continuation)) {
        ++line_number;
        line += "\n" + continuation;
        if (commentComplete(line)) break;
      }
    }
    line = trim(line);

    bool seen = true;
    if (startsWith(line, "BO_ ")) {
      parseBo(line, statement_line, &current_message);
    } else if (startsWith(line, "SG_ ")) {
      if (current_message == nullptr) {
        parseError(filename_, statement_line, "Signal without current message", line);
      }
      parseSg(line, statement_line, current_message);
    } else if (startsWith(line, "VAL_ ")) {
      parseVal(line, statement_line);
    } else if (startsWith(line, "CM_ BO_")) {
      parseCmBo(line, statement_line);
    } else if (startsWith(line, "CM_ SG_")) {
      parseCmSg(line, statement_line);
    } else {
      seen = false;
    }

    if (seen) {
      seen_first = true;
    } else if (!seen_first) {
      header_ += raw_line + "\n";
    }
  }
  finalize();
}

void Database::parseBo(const std::string &line, int line_number, Message **current_message) {
  static const std::regex pattern(R"(^BO_\s+(\w+)\s+(\w+)\s*:\s*(\w+)\s+(\w+)\s*$)");
  std::smatch match;
  if (!std::regex_match(line, match, pattern)) {
    parseError(filename_, line_number, "Invalid BO_ line format", line);
  }
  const uint32_t address = parseUint32Base10(match[1].str(), filename_, line_number, "Invalid BO_ message address", line);
  if (messages_.find(address) != messages_.end()) {
    parseError(filename_, line_number, "Duplicate message address", line);
  }
  const uint32_t size = parseUint32Base10(match[3].str(), filename_, line_number, "Invalid BO_ message size", line);
  if (size > MAX_MESSAGE_SIZE) {
    parseError(filename_, line_number, "BO_ message size exceeds maximum (" + std::to_string(MAX_MESSAGE_SIZE) + ")", line);
  }
  Message &message = messages_[address];
  message.address = address;
  message.name = match[2].str();
  message.size = size;
  message.transmitter = match[4].str();
  message.signals.clear();
  message.multiplexor_index = -1;
  *current_message = &message;
}

void Database::parseSg(const std::string &line, int line_number, Message *current_message) {
  static const std::regex pattern(
      R"dbc(^SG_\s+(\w+)(?:\s+(\w+))?\s*:\s*(\d+)\|(\d+)@(\d+)([+-])\s+\(([0-9.+\-eE]+),([0-9.+\-eE]+)\)\s+\[([0-9.+\-eE]+)\|([0-9.+\-eE]+)\]\s+"(.*)"\s+(.*)$)dbc");

  std::smatch match;
  if (!std::regex_match(line, match, pattern)) {
    parseError(filename_, line_number, "Invalid SG_ line format", line);
  }

  Signal signal;
  signal.name = match[1].str();
  if (std::any_of(current_message->signals.begin(), current_message->signals.end(), [&](const Signal &existing) {
        return existing.name == signal.name;
      })) {
    parseError(filename_, line_number, "Duplicate signal name", line);
  }

  const std::string indicator = match[2].str();
  if (!indicator.empty()) {
    if (indicator == "M") {
      if (std::any_of(current_message->signals.begin(), current_message->signals.end(), [](const Signal &existing) {
            return existing.type == Signal::Type::Multiplexor;
          })) {
        parseError(filename_, line_number, "Multiple multiplexor", line);
      }
      signal.type = Signal::Type::Multiplexor;
    } else if (indicator.front() == 'm' || indicator.front() == 'M') {
      signal.type = Signal::Type::Multiplexed;
      signal.multiplex_value = indicator.size() > 1
                                   ? parseIntBase10(indicator.substr(1), filename_, line_number, "Invalid multiplex indicator", line)
                                   : 0;
    } else {
      parseError(filename_, line_number, "Invalid multiplex indicator", line);
    }
  }

  signal.start_bit = parseIntBase10(match[3].str(), filename_, line_number, "Invalid SG_ start bit", line);
  signal.size = parseIntBase10(match[4].str(), filename_, line_number, "Invalid SG_ size", line);
  signal.is_little_endian = match[5].str() == "1";
  signal.is_signed = match[6].str() == "-";
  signal.factor = std::stod(match[7].str());
  signal.offset = std::stod(match[8].str());
  signal.min = std::stod(match[9].str());
  signal.max = std::stod(match[10].str());
  signal.unit = match[11].str();
  signal.receiver_name = trim(match[12].str());
  updateMsbLsb(&signal);
  current_message->signals.push_back(std::move(signal));
}

void Database::parseVal(const std::string &line, int line_number) {
  static const std::regex prefix(R"(^VAL_\s+(\w+)\s+(\w+)\s+(.*?)\s*;?\s*$)");
  std::smatch match;
  if (!std::regex_match(line, match, prefix)) {
    parseError(filename_, line_number, "Invalid VAL_ line format", line);
  }

  const uint32_t address = parseUint32Base10(match[1].str(), filename_, line_number, "Invalid VAL_ message address", line);
  auto msg_it = messages_.find(address);
  if (msg_it == messages_.end()) {
    return;
  }
  auto sig_it = std::find_if(msg_it->second.signals.begin(), msg_it->second.signals.end(), [&](const Signal &signal) {
    return signal.name == match[2].str();
  });
  if (sig_it == msg_it->second.signals.end()) {
    return;
  }

  static const std::regex entry_pattern(R"(([+-]?\d+(?:\.\d+)?)\s+\"((?:[^\"\\]|\\.)*)\")");
  const std::string defs = match[3].str();
  for (std::sregex_iterator it(defs.begin(), defs.end(), entry_pattern), end; it != end; ++it) {
    sig_it->val_desc.emplace_back(std::stod((*it)[1].str()), unescapeDbcString((*it)[2].str()));
  }
}

void Database::parseCmBo(const std::string &line, int line_number) {
  if (!commentComplete(line)) {
    parseError(filename_, line_number, "Invalid message comment format", line);
  }
  std::istringstream prefix(line.substr(7));
  std::string address_token;
  prefix >> address_token;
  const size_t first_quote = line.find('"');
  const size_t last_quote = line.rfind('"');
  if (address_token.empty() || first_quote == std::string::npos || last_quote <= first_quote) {
    parseError(filename_, line_number, "Invalid message comment format", line);
  }
  const uint32_t address = parseUint32Base10(address_token, filename_, line_number, "Invalid message comment address", line);
  auto it = messages_.find(address);
  if (it != messages_.end()) {
    it->second.comment = unescapeDbcString(line.substr(first_quote + 1, last_quote - first_quote - 1));
  }
}

void Database::parseCmSg(const std::string &line, int line_number) {
  if (!commentComplete(line)) {
    parseError(filename_, line_number, "Invalid signal comment format", line);
  }
  std::istringstream prefix(line.substr(7));
  std::string address_token;
  std::string signal_name;
  prefix >> address_token >> signal_name;
  const size_t first_quote = line.find('"');
  const size_t last_quote = line.rfind('"');
  if (address_token.empty() || signal_name.empty() || first_quote == std::string::npos || last_quote <= first_quote) {
    parseError(filename_, line_number, "Invalid signal comment format", line);
  }
  const uint32_t address = parseUint32Base10(address_token, filename_, line_number, "Invalid signal comment address", line);
  auto msg_it = messages_.find(address);
  if (msg_it == messages_.end()) return;

  auto sig_it = std::find_if(msg_it->second.signals.begin(), msg_it->second.signals.end(), [&](const Signal &signal) {
    return signal.name == signal_name;
  });
  if (sig_it != msg_it->second.signals.end()) {
    sig_it->comment = unescapeDbcString(line.substr(first_quote + 1, last_quote - first_quote - 1));
  }
}

void Database::finalize() {
  for (auto &[_, message] : messages_) {
    std::sort(message.signals.begin(), message.signals.end(), [](const Signal &left, const Signal &right) {
      return std::tie(right.type, left.multiplex_value, left.start_bit, left.name)
           < std::tie(left.type, right.multiplex_value, right.start_bit, right.name);
    });
    message.multiplexor_index = -1;
    for (size_t i = 0; i < message.signals.size(); ++i) {
      if (message.signals[i].type == Signal::Type::Multiplexor) {
        message.multiplexor_index = static_cast<int>(i);
        break;
      }
    }
    for (Signal &signal : message.signals) {
      signal.multiplexor_index = signal.type == Signal::Type::Multiplexed ? message.multiplexor_index : -1;
      if (signal.type == Signal::Type::Multiplexed && signal.multiplexor_index < 0) {
        signal.type = Signal::Type::Normal;
        signal.multiplex_value = 0;
      }
    }
  }
}

}  // namespace tools::dbc
