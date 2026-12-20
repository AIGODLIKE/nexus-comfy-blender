#ifndef NEXUS_WEB_HELPER_COMMON_CONTRACT_CONTROL_BUFFER_H_
#define NEXUS_WEB_HELPER_COMMON_CONTRACT_CONTROL_BUFFER_H_

#include <chrono>
#include <string>
#include <vector>

namespace nexus_web_helper {

// One reader owns this buffer. Windows serializes append/drain with its mutex.
class ControlLineBuffer {
 public:
  using Clock = std::chrono::steady_clock;
  static constexpr size_t kMaxBytes = 1024 * 1024;
  static constexpr size_t kMaxLines = 4096;
  bool Append(const char* data, size_t size, Clock::time_point now);
  std::vector<std::string> Drain(Clock::time_point now);
  bool failed() const { return failed_; }
  size_t buffered_bytes() const { return bytes_; }
  size_t partial_bytes() const { return partial_.size(); }
  size_t line_count() const { return lines_.size(); }

 private:
  bool CheckDeadline(Clock::time_point now);
  bool Fail();
  std::string partial_;
  std::vector<std::string> lines_;
  size_t bytes_ = 0;
  Clock::time_point partial_started_{};
  bool failed_ = false;
};

}  // namespace nexus_web_helper
#endif
