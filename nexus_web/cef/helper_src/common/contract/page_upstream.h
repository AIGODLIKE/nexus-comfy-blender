#ifndef NEXUS_WEB_HELPER_COMMON_CONTRACT_PAGE_UPSTREAM_H_
#define NEXUS_WEB_HELPER_COMMON_CONTRACT_PAGE_UPSTREAM_H_
#include <array>
#include <cstdint>
#include <deque>
#include <vector>
#include "common/contract/page_message.h"

namespace nexus_web_helper {
inline constexpr std::size_t kUpstreamBatchItems = 16;
inline constexpr std::size_t kUpstreamBatchBytes = 64 * 1024;
inline constexpr std::size_t kUpstreamPageBase = 2;
inline constexpr std::size_t kUpstreamPageMax = 8;
inline constexpr std::size_t kUpstreamProcessItems = 64;
inline constexpr std::size_t kUpstreamMaxPages = 12;
inline constexpr std::int64_t kUpstreamDeadlineMs = 5000;
inline constexpr char kUpstreamProgressName[] = "NexusUpstreamProgress";
inline constexpr char kUpstreamRetiredName[] = "NexusUpstreamRetired";

struct UpstreamPosition {
  std::uint64_t items = 0;
  std::uint64_t bytes = 0;
  bool operator==(const UpstreamPosition& other) const {
    return items == other.items && bytes == other.bytes;
  }
};
struct PageUpstreamBatch {
  std::string context_token;
  std::string kind;
  UpstreamPosition end;
  std::vector<PageUpstreamMessage> messages;
  std::int64_t deadline = 0;
};
bool ValidUpstreamBatch(const PageUpstreamBatch& batch);
std::size_t UpstreamBatchBytes(const PageUpstreamBatch& batch);
std::size_t UpstreamRoute(const std::string& kind);

// A credit is charged before SendProcessMessage, including CEF's pre-frame
// buffer. Only a validated cumulative receipt releases submitted records.
class PageUpstreamCredits {
 public:
  bool Submit(PageUpstreamBatch* batch, std::int64_t now);
  bool Progress(const std::array<UpstreamPosition, 2>& consumed, std::size_t capacity);
  bool Expired(std::int64_t now) const;
  std::size_t available() const { return capacity_ - pending_items_; }
  std::size_t available_bytes() const { return capacity_ * kUpstreamBatchBytes - pending_bytes_; }
  std::size_t capacity() const { return capacity_; }
  std::size_t pending_items() const { return pending_items_; }
  const std::array<UpstreamPosition, 2>& submitted() const { return submitted_; }
 private:
  struct Flight { UpstreamPosition end; std::size_t items; std::size_t bytes; std::int64_t at; };
  std::size_t capacity_ = 0;
  std::size_t pending_items_ = 0;
  std::size_t pending_bytes_ = 0;
  std::array<UpstreamPosition, 2> submitted_{};
  std::array<UpstreamPosition, 2> consumed_{};
  std::array<std::deque<Flight>, 2> flights_;
};
}  // namespace nexus_web_helper
#endif
