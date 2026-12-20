#include "runtime/control_server.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <unistd.h>

#include <utility>

ControlServer::ControlServer(std::string fifo_path)
    : fifo_path_(std::move(fifo_path)) {}

ControlServer::~ControlServer() {
  Close();
}

bool ControlServer::EnsureOpen() {
  if (fd_.IsValid()) {
    return true;
  }
  if (fifo_path_.empty()) {
    return false;
  }
  // Keep a local write end open as part of this O_RDWR descriptor. Otherwise
  // a host writer closing during teardown produces FIFO EOF/HUP and an
  // event-driven watcher can spin while the channel is otherwise idle.
  nexus_web_helper::ScopedFileDescriptor candidate(
      ::open(fifo_path_.c_str(), O_RDWR | O_NONBLOCK | O_CLOEXEC));
  if (!candidate.IsValid()) {
    return false;
  }
  const int descriptor_flags = fcntl(candidate.get(), F_GETFD, 0);
  if (descriptor_flags < 0 ||
      fcntl(candidate.get(), F_SETFD, descriptor_flags | FD_CLOEXEC) < 0) {
    return false;
  }
  const int verified_descriptor_flags = fcntl(candidate.get(), F_GETFD, 0);
  if (verified_descriptor_flags < 0 ||
      (verified_descriptor_flags & FD_CLOEXEC) == 0) {
    return false;
  }
  fd_ = std::move(candidate);
  return true;
}

bool ControlServer::WaitForInput(int timeout_ms) const {
  if (!fd_.IsValid()) {
    return false;
  }
  pollfd descriptor = {};
  descriptor.fd = fd_.get();
  descriptor.events = POLLIN;
  int result = 0;
  do {
    result = ::poll(&descriptor, 1, timeout_ms);
  } while (result < 0 && errno == EINTR);
  return result > 0 && (descriptor.revents & POLLIN) != 0;
}

void ControlServer::Close() {
  fd_.Reset();
  buffer_ = nexus_web_helper::ControlLineBuffer();
}

ControlServer::PollResult ControlServer::PollLines() {
  PollResult result;
  if (!EnsureOpen()) {
    result.needs_reopen = true;
    return result;
  }

  char buffer[4096];
  size_t read_bytes = 0;
  while (read_bytes < 64 * 1024) {
    const ssize_t read_count = ::read(fd_.get(), buffer, sizeof(buffer));
    if (read_count > 0) {
      read_bytes += static_cast<size_t>(read_count);
      if (!buffer_.Append(buffer, static_cast<size_t>(read_count),
                          nexus_web_helper::ControlLineBuffer::Clock::now())) break;
      continue;
    }
    if (read_count == 0) {
      break;
    }
    if (errno == EINTR) {
      continue;
    }
    if (errno == EAGAIN || errno == EWOULDBLOCK) {
      break;
    }
    result.failed = true;
    break;
  }

  result.lines = buffer_.Drain(nexus_web_helper::ControlLineBuffer::Clock::now());
  result.failed = result.failed || buffer_.failed();
  return result;
}
