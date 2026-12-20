#ifndef NEXUS_WEB_HELPER_COMMON_CONTRACT_PAGE_DATA_H_
#define NEXUS_WEB_HELPER_COMMON_CONTRACT_PAGE_DATA_H_

#include <cstdint>
#include <istream>
#include <string>
#include <vector>
#include "common/contract/webui_limits.h"

namespace nexus_web_helper {
inline constexpr char kPageDataMessageName[] = "NexusWebUIPageData";
inline constexpr char kPageDataProgressName[] = "NexusWebUIPageDataProgress";
struct PageDataMessage { std::string route; std::string payload; };
struct PageDataEnvelope {
  std::uint64_t helper_epoch = 0;
  std::uint64_t creation_sequence = 0;
  std::uint64_t page_generation = 0;
  std::string document_id;
  std::string context_token;
  std::uint64_t delivery_end = 0;
  std::int64_t deadline = 0;
  std::vector<PageDataMessage> messages;
};
bool ValidPageDataMessage(const PageDataMessage& message);
bool ParsePageData(std::istream& stream, PageDataEnvelope* envelope);
}  // namespace nexus_web_helper
#endif
