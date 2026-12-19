#pragma once

#include <atomic>
#include <functional>
#include <string>
#include <vector>

namespace PyProcess {

// Called with each line of the child's stderr (newline-terminated).
using StderrLineCallback = std::function<void(const char *line)>;

// Called with each line of the child's stdout (without trailing CR/LF).
using StdoutLineCallback = std::function<void(const std::string &line)>;

// Run a Python module (`python3 -m <module> <args...>`) and capture stdout.
// Stderr lines are passed to stderr_line_cb if set, otherwise through to the parent's stderr.
// If trim is true (default), trailing newlines are removed from the returned stdout content.
// Returns empty string on failure. If abort is signaled, kills the child process.
std::string runModule(const std::string &module, const std::vector<std::string> &args,
                      std::atomic<bool> *abort = nullptr, bool trim = true,
                      const StderrLineCallback &stderr_line_cb = nullptr);

// Run a Python module with stdin_data fed to its stdin, streaming each completed stdout line
// to stdout_line_cb as it arrives. Returns true if the child exited with status 0 and was not aborted.
bool runModuleStream(const std::string &module, const std::vector<std::string> &args,
                     const std::string &stdin_data,
                     const StdoutLineCallback &stdout_line_cb,
                     std::atomic<bool> *abort = nullptr,
                     const StderrLineCallback &stderr_line_cb = nullptr);

}  // namespace PyProcess
