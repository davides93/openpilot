#include "tools/replay/py_process.h"

#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstring>
#include <fcntl.h>
#include <poll.h>
#include <spawn.h>
#ifdef __APPLE__
#include <crt_externs.h>
#endif
#include <sys/wait.h>
#include <thread>
#include <unistd.h>
#include <vector>

#include "tools/replay/util.h"

namespace PyProcess {

namespace {

int openPipe(int (&fds)[2]) {
#ifdef __linux__
  return pipe2(fds, O_CLOEXEC);
#else
  if (pipe(fds) != 0) return -1;
  if (fcntl(fds[0], F_SETFD, FD_CLOEXEC) == 0 && fcntl(fds[1], F_SETFD, FD_CLOEXEC) == 0) return 0;
  close(fds[0]);
  close(fds[1]);
  return -1;
#endif
}

}  // namespace

bool spawnModule(const std::string &module, const std::vector<std::string> &args, bool with_stdin, SpawnedProcess &proc) {
  std::vector<const char *> argv;
  argv.push_back("python3");
  argv.push_back("-m");
  argv.push_back(module.c_str());
  for (const auto &a : args) {
    argv.push_back(a.c_str());
  }
  argv.push_back(nullptr);

  int stdin_pipe[2] = {-1, -1};
  int stdout_pipe[2] = {-1, -1};
  int stderr_pipe[2] = {-1, -1};

  if (with_stdin && openPipe(stdin_pipe) != 0) {
    rWarning("py_process: pipe() failed");
    return false;
  }
  if (openPipe(stdout_pipe) != 0) {
    rWarning("py_process: pipe() failed");
    if (with_stdin) {
      close(stdin_pipe[0]);
      close(stdin_pipe[1]);
    }
    return false;
  }
  if (openPipe(stderr_pipe) != 0) {
    rWarning("py_process: pipe() failed");
    if (with_stdin) {
      close(stdin_pipe[0]);
      close(stdin_pipe[1]);
    }
    close(stdout_pipe[0]);
    close(stdout_pipe[1]);
    return false;
  }

  // Avoid copying the large replay address space and running atfork handlers on
  // every spawn: both can stall rendering even from a worker thread.
  std::vector<std::string> environment;
#ifdef __APPLE__
  char **parent_environment = *_NSGetEnviron();
#else
  char **parent_environment = environ;
#endif
  for (char **entry = parent_environment; *entry; ++entry) {
    if (strncmp(*entry, "OPENPILOT_PREFIX=", 17) != 0) environment.emplace_back(*entry);
  }
  std::vector<char *> envp;
  for (auto &entry : environment) envp.push_back(entry.data());
  envp.push_back(nullptr);

  posix_spawn_file_actions_t actions;
  posix_spawnattr_t attributes;
  int error = posix_spawn_file_actions_init(&actions);
  const bool actions_initialized = error == 0;
  if (!error) error = posix_spawnattr_init(&attributes);
  const bool attributes_initialized = error == 0;
  if (with_stdin) {
    if (!error) error = posix_spawn_file_actions_adddup2(&actions, stdin_pipe[0], STDIN_FILENO);
  } else {
    if (!error) error = posix_spawn_file_actions_addopen(&actions, STDIN_FILENO, "/dev/null", O_RDONLY, 0);
  }
  if (!error) error = posix_spawn_file_actions_adddup2(&actions, stdout_pipe[1], STDOUT_FILENO);
  if (!error) error = posix_spawn_file_actions_adddup2(&actions, stderr_pipe[1], STDERR_FILENO);
  if (with_stdin) {
    for (int fd : {stdin_pipe[0], stdin_pipe[1]}) {
      if (!error) error = posix_spawn_file_actions_addclose(&actions, fd);
    }
  }
  for (int fd : {stdout_pipe[0], stdout_pipe[1], stderr_pipe[0], stderr_pipe[1]}) {
    if (!error) error = posix_spawn_file_actions_addclose(&actions, fd);
  }
#ifdef POSIX_SPAWN_SETSID
  if (!error) error = posix_spawnattr_setflags(&attributes, POSIX_SPAWN_SETSID);
#else
  if (!error) error = posix_spawnattr_setpgroup(&attributes, 0);
  if (!error) error = posix_spawnattr_setflags(&attributes, POSIX_SPAWN_SETPGROUP);
#endif
  pid_t pid = -1;
  if (!error) error = posix_spawnp(&pid, "python3", &actions, &attributes, const_cast<char *const *>(argv.data()), envp.data());
  if (attributes_initialized) posix_spawnattr_destroy(&attributes);
  if (actions_initialized) posix_spawn_file_actions_destroy(&actions);
  if (error) {
    rWarning("py_process: posix_spawnp() failed: %s", strerror(error));
    if (with_stdin) {
      close(stdin_pipe[0]);
      close(stdin_pipe[1]);
    }
    close(stdout_pipe[0]);
    close(stdout_pipe[1]);
    close(stderr_pipe[0]);
    close(stderr_pipe[1]);
    return false;
  }

  // Parent process
  if (with_stdin) {
    close(stdin_pipe[0]);
    proc.stdin_fd = stdin_pipe[1];
  }
  close(stdout_pipe[1]);
  close(stderr_pipe[1]);
  proc.pid = pid;
  proc.stdout_fd = stdout_pipe[0];
  proc.stderr_fd = stderr_pipe[0];
  return true;
}

namespace {

std::thread startStderrReader(int fd, const StderrLineCallback &stderr_line_cb) {
  return std::thread([fd, cb = stderr_line_cb]() {
    FILE *f = fdopen(fd, "r");
    if (!f) {
      close(fd);
      return;
    }
    char *line = nullptr;
    size_t cap = 0;
    while (getline(&line, &cap, f) > 0) {
      if (cb) {
        cb(line);
      } else {
        fputs(line, stderr);
      }
    }
    free(line);
    fclose(f);
  });
}

ssize_t writeIgnoringSigpipe(int fd, const char *buf, size_t len) {
  sigset_t sigpipe_set, old_set;
  sigemptyset(&sigpipe_set);
  sigaddset(&sigpipe_set, SIGPIPE);
  const bool masked = pthread_sigmask(SIG_BLOCK, &sigpipe_set, &old_set) == 0;
  const bool was_blocked = masked && sigismember(&old_set, SIGPIPE) == 1;

  ssize_t n = write(fd, buf, len);
  const int saved_errno = errno;

  if (masked && !was_blocked) {
    if (n < 0 && saved_errno == EPIPE) {
      sigset_t pending;
      if (sigpending(&pending) == 0 && sigismember(&pending, SIGPIPE) == 1) {
#ifdef __APPLE__
        int sig = 0;
        sigwait(&sigpipe_set, &sig);
#else
        struct timespec ts = {0, 0};
        sigtimedwait(&sigpipe_set, nullptr, &ts);
#endif
      }
    }
    pthread_sigmask(SIG_SETMASK, &old_set, nullptr);
  }
  errno = saved_errno;
  return n;
}

bool checkExitStatus(const std::string &module, int status, bool aborted) {
  const bool expected_sigterm = aborted && WIFSIGNALED(status) && (WTERMSIG(status) == SIGTERM || WTERMSIG(status) == SIGKILL);
  const bool expected_abort_exit = aborted && WIFEXITED(status) && WEXITSTATUS(status) == 128 + SIGTERM;
  const bool failed = aborted ||
                      (WIFEXITED(status) && WEXITSTATUS(status) != 0) ||
                      WIFSIGNALED(status);
  if (failed) {
    if (expected_sigterm || expected_abort_exit) {
      // Caller signaled abort; expected shutdown path.
    } else if (WIFEXITED(status) && WEXITSTATUS(status) != 0) {
      rWarning("py_process: %s exited with code %d", module.c_str(), WEXITSTATUS(status));
    } else if (WIFSIGNALED(status)) {
      rWarning("py_process: %s killed by signal %d", module.c_str(), WTERMSIG(status));
    }
    return false;
  }
  return true;
}

}  // namespace

bool writeAllIgnoringSigpipe(int fd, const char *buf, size_t len) {
  size_t written = 0;
  while (written < len) {
    ssize_t n = writeIgnoringSigpipe(fd, buf + written, len - written);
    if (n > 0) {
      written += static_cast<size_t>(n);
    } else if (n < 0 && errno == EINTR) {
      continue;
    } else {
      return false;
    }
  }
  return true;
}

int reapProcess(pid_t pid, bool terminate, int timeout_ms) {
  if (pid <= 0) return 0;
  int status = 0;
  if (terminate) {
    kill(pid, SIGTERM);
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
    while (std::chrono::steady_clock::now() < deadline) {
      pid_t r = waitpid(pid, &status, WNOHANG);
      if (r == pid) return status;
      if (r < 0) {
        if (errno == EINTR) continue;
        return status;
      }
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    kill(pid, SIGKILL);
  }
  while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {
  }
  return status;
}

std::string runModule(const std::string &module, const std::vector<std::string> &args,
                      std::atomic<bool> *abort, bool trim, const StderrLineCallback &stderr_line_cb) {
  SpawnedProcess proc;
  if (!spawnModule(module, args, false, proc)) {
    return {};
  }

  // stderr is read in a thread so it can be inspected while the loop below waits on stdout
  std::thread stderr_thread = startStderrReader(proc.stderr_fd, stderr_line_cb);

  std::string stdout_data;
  char buf[4096];
  bool stdout_open = true;

  while (stdout_open) {
    if (abort && *abort) {
      kill(proc.pid, SIGTERM);
      break;
    }

    struct pollfd pfd = {proc.stdout_fd, POLLIN, 0};
    int ret = poll(&pfd, 1, 100);
    if (ret < 0) {
      if (errno == EINTR) continue;
      break;
    }

    if (ret > 0 && (pfd.revents & (POLLIN | POLLHUP | POLLERR))) {
      ssize_t n = read(proc.stdout_fd, buf, sizeof(buf));
      if (n <= 0) {
        stdout_open = false;
      } else {
        stdout_data.append(buf, n);
      }
    }
  }

  // Drain remaining pipe data to prevent child from blocking on write
  while (true) {
    ssize_t n = read(proc.stdout_fd, buf, sizeof(buf));
    if (n <= 0) break;
    stdout_data.append(buf, n);
  }
  close(proc.stdout_fd);
  stderr_thread.join();

  int status = 0;
  waitpid(proc.pid, &status, 0);

  const bool aborted = abort && *abort;
  if (!checkExitStatus(module, status, aborted)) {
    return {};
  }

  // Trim trailing newline
  if (trim) {
    while (!stdout_data.empty() && (stdout_data.back() == '\n' || stdout_data.back() == '\r')) {
      stdout_data.pop_back();
    }
  }

  return stdout_data;
}

bool runModuleStream(const std::string &module, const std::vector<std::string> &args,
                     const std::string &stdin_data,
                     const StdoutLineCallback &stdout_line_cb,
                     std::atomic<bool> *abort,
                     const StderrLineCallback &stderr_line_cb) {
  SpawnedProcess proc;
  if (!spawnModule(module, args, true, proc)) {
    return false;
  }

  if (stdin_data.empty()) {
    close(proc.stdin_fd);
    proc.stdin_fd = -1;
  } else {
    int flags = fcntl(proc.stdin_fd, F_GETFL, 0);
    if (flags >= 0) {
      fcntl(proc.stdin_fd, F_SETFL, flags | O_NONBLOCK);
    }
  }

  std::thread stderr_thread = startStderrReader(proc.stderr_fd, stderr_line_cb);

  size_t stdin_offset = 0;
  std::string line_buf;
  char buf[4096];
  bool stdout_open = true;
  bool aborted = false;

  auto emitLine = [&](std::string &line) {
    if (!line.empty() && line.back() == '\r') {
      line.pop_back();
    }
    if (stdout_line_cb) {
      stdout_line_cb(line);
    }
  };

  while (stdout_open) {
    if (abort && *abort) {
      aborted = true;
      if (proc.stdin_fd >= 0) {
        close(proc.stdin_fd);
        proc.stdin_fd = -1;
      }
      kill(proc.pid, SIGTERM);
      break;
    }

    struct pollfd pfds[2];
    nfds_t nfds = 0;
    pfds[nfds++] = {proc.stdout_fd, POLLIN, 0};
    int stdin_idx = -1;
    if (proc.stdin_fd >= 0) {
      stdin_idx = static_cast<int>(nfds);
      pfds[nfds++] = {proc.stdin_fd, POLLOUT, 0};
    }

    int ret = poll(pfds, nfds, 50);
    if (ret < 0) {
      if (errno == EINTR) continue;
      break;
    }
    if (ret == 0) continue;

    if (stdin_idx >= 0 && pfds[stdin_idx].revents != 0) {
      if (pfds[stdin_idx].revents & (POLLERR | POLLHUP | POLLNVAL)) {
        close(proc.stdin_fd);
        proc.stdin_fd = -1;
      } else if (pfds[stdin_idx].revents & POLLOUT) {
        ssize_t n = writeIgnoringSigpipe(proc.stdin_fd, stdin_data.data() + stdin_offset, stdin_data.size() - stdin_offset);
        if (n > 0) {
          stdin_offset += static_cast<size_t>(n);
          if (stdin_offset >= stdin_data.size()) {
            close(proc.stdin_fd);
            proc.stdin_fd = -1;
          }
        } else if (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) {
          close(proc.stdin_fd);
          proc.stdin_fd = -1;
        }
      }
    }

    if (pfds[0].revents & (POLLIN | POLLHUP | POLLERR)) {
      ssize_t n = read(proc.stdout_fd, buf, sizeof(buf));
      if (n > 0) {
        line_buf.append(buf, static_cast<size_t>(n));
        size_t start = 0;
        while (true) {
          size_t nl = line_buf.find('\n', start);
          if (nl == std::string::npos) break;
          std::string line = line_buf.substr(start, nl - start);
          start = nl + 1;
          emitLine(line);
          if (abort && *abort) {
            aborted = true;
            break;
          }
        }
        if (start > 0) {
          line_buf.erase(0, start);
        }
        if (aborted) {
          if (proc.stdin_fd >= 0) {
            close(proc.stdin_fd);
            proc.stdin_fd = -1;
          }
          kill(proc.pid, SIGTERM);
          break;
        }
      } else if (n == 0 || (n < 0 && errno != EINTR && errno != EAGAIN)) {
        stdout_open = false;
      }
    }
  }

  if (proc.stdin_fd >= 0) {
    close(proc.stdin_fd);
    proc.stdin_fd = -1;
  }

  int status = 0;
  if (aborted || (abort && *abort)) {
    aborted = true;
    close(proc.stdout_fd);
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(500);
    bool reaped = false;
    while (std::chrono::steady_clock::now() < deadline) {
      pid_t r = waitpid(proc.pid, &status, WNOHANG);
      if (r == proc.pid || r < 0) {
        reaped = true;
        break;
      }
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    if (!reaped) {
      kill(proc.pid, SIGKILL);
      waitpid(proc.pid, &status, 0);
    }
  } else {
    if (!line_buf.empty()) {
      emitLine(line_buf);
    }
    close(proc.stdout_fd);
    waitpid(proc.pid, &status, 0);
  }

  stderr_thread.join();
  return checkExitStatus(module, status, aborted);
}

}  // namespace PyProcess
