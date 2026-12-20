#include "common/contract/control_buffer.h"

#include <utility>

namespace nexus_web_helper {

bool ControlLineBuffer::Fail() {
  failed_ = true;
  lines_.clear();
  partial_.clear();
  bytes_ = 0;
  return false;
}

bool ControlLineBuffer::CheckDeadline(Clock::time_point now) {
  if (failed_) return false;
  if (!partial_.empty() && now - partial_started_ >= std::chrono::seconds(3)) return Fail();
  return true;
}

bool ControlLineBuffer::Append(const char* data, size_t size, Clock::time_point now) {
  if (!CheckDeadline(now)) return false;
  if (size > kMaxBytes - bytes_) return Fail();
  if (partial_.empty()) partial_started_ = now;
  partial_.append(data, size);
  bytes_ += size;
  size_t newline = 0;
  while ((newline = partial_.find('\n')) != std::string::npos) {
    if (lines_.size() >= kMaxLines) return Fail();
    std::string line = partial_.substr(0, newline);
    if (!line.empty() && line.back() == '\r') line.pop_back();
    partial_.erase(0, newline + 1);
    lines_.push_back(std::move(line));
    partial_started_ = now;
  }
  return true;
}

std::vector<std::string> ControlLineBuffer::Drain(Clock::time_point now) {
  CheckDeadline(now);
  std::vector<std::string> result;
  result.swap(lines_);
  bytes_ = partial_.size();
  return result;
}

}  // namespace nexus_web_helper
