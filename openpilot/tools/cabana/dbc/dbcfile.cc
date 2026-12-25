#include "tools/cabana/dbc/dbcfile.h"

#include <algorithm>
#include <cassert>
#include <filesystem>
#include <fstream>
#include <stdexcept>

namespace {

std::string escapeQuotes(std::string value) {
  for (size_t pos = 0; (pos = value.find('"', pos)) != std::string::npos; pos += 2) {
    value.replace(pos, 1, "\\\"");
  }
  return value;
}

}  // namespace

DBCFile::DBCFile(const std::string &dbc_file_name) {
  std::ifstream file(dbc_file_name, std::ios::binary);
  if (!file) throw std::runtime_error("Failed to open file.");
  filename = dbc_file_name;
  name_ = std::filesystem::path(dbc_file_name).stem().string();
  parse(std::string(std::istreambuf_iterator<char>(file), std::istreambuf_iterator<char>()));
}

DBCFile::DBCFile(const std::string &name, const std::string &content) : name_(name) {
  parse(content);
}

bool DBCFile::save() {
  assert(!filename.empty());
  return writeContents(filename);
}

bool DBCFile::saveAs(const std::string &new_filename) {
  filename = new_filename;
  return save();
}

bool DBCFile::writeContents(const std::string &fn) {
  std::ofstream file(fn, std::ios::binary | std::ios::trunc);
  if (!file) return false;
  file << generateDBC();
  return file.good();
}

void DBCFile::updateMsg(const MessageId &id, const std::string &name, uint32_t size,
                        const std::string &node, const std::string &comment) {
  auto &m = msgs[id.address];
  m.address = id.address;
  m.name = name;
  m.size = std::min<uint32_t>(size, CAN_MAX_DATA_BYTES);
  m.transmitter = node.empty() ? DEFAULT_NODE_NAME : node;
  m.comment = comment;
}

cabana::Msg *DBCFile::msg(uint32_t address) {
  auto it = msgs.find(address);
  return it != msgs.end() ? &it->second : nullptr;
}

cabana::Msg *DBCFile::msg(const std::string &name) {
  auto it = std::find_if(msgs.begin(), msgs.end(), [&name](auto &m) { return m.second.name == name; });
  return it != msgs.end() ? &it->second : nullptr;
}

cabana::Signal *DBCFile::signal(uint32_t address, const std::string &name) {
  auto m = msg(address);
  return m ? m->sig(name) : nullptr;
}

void DBCFile::parse(const std::string &content) {
  msgs.clear();
  header.clear();
  const tools::dbc::Database db = tools::dbc::Database::fromContent(content, filename.empty() ? "<dbc>" : filename);
  header = db.header();
  for (const auto &[address, parsed_msg] : db.messages()) {
    auto &message = msgs[address];
    message.address = parsed_msg.address;
    message.name = parsed_msg.name;
    message.size = parsed_msg.size;
    message.comment = parsed_msg.comment;
    message.transmitter = parsed_msg.transmitter;
    for (const auto &parsed_sig : parsed_msg.signals) {
      message.sigs.push_back(new cabana::Signal(parsed_sig));
    }
    message.update();
  }
}

std::string DBCFile::generateDBC() {
  std::string dbc_string, comment, val_desc;
  for (const auto &[address, m] : msgs) {
    const std::string &transmitter = m.transmitter.empty() ? DEFAULT_NODE_NAME : m.transmitter;
    dbc_string += "BO_ " + std::to_string(address) + " " + m.name + ": " + std::to_string(m.size) + " " + transmitter + "\n";
    if (!m.comment.empty()) {
      comment += "CM_ BO_ " + std::to_string(address) + " \"" + escapeQuotes(m.comment) + "\";\n";
    }
    for (auto sig : m.getSignals()) {
      std::string mux;
      if (sig->type == cabana::Signal::Type::Multiplexor) mux = "M ";
      else if (sig->type == cabana::Signal::Type::Multiplexed) mux = "m" + std::to_string(sig->multiplex_value) + " ";
      const std::string &receiver = sig->receiver_name.empty() ? DEFAULT_NODE_NAME : sig->receiver_name;
      dbc_string += " SG_ " + sig->name + " " + mux + ": " + std::to_string(sig->start_bit) + "|" + std::to_string(sig->size) + "@" +
                    (sig->is_little_endian ? "1" : "0") + (sig->is_signed ? "-" : "+") +
                    " (" + doubleToString(sig->factor) + "," + doubleToString(sig->offset) + ")" +
                    " [" + doubleToString(sig->min) + "|" + doubleToString(sig->max) + "] \"" + sig->unit + "\" " + receiver + "\n";
      if (!sig->comment.empty()) {
        comment += "CM_ SG_ " + std::to_string(address) + " " + sig->name + " \"" + escapeQuotes(sig->comment) + "\";\n";
      }
      if (!sig->val_desc.empty()) {
        std::string text;
        for (const auto &[value, description] : sig->val_desc) {
          if (!text.empty()) text += " ";
          text += doubleToString(value) + " \"" + escapeQuotes(description) + "\"";
        }
        val_desc += "VAL_ " + std::to_string(address) + " " + sig->name + " " + text + ";\n";
      }
    }
    dbc_string += "\n";
  }
  return header + dbc_string + comment + val_desc;
}
