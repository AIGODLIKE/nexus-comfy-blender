#ifndef NEXUS_WEB_HELPER_COMMON_CONTRACT_PAGE_MESSAGE_H_
#define NEXUS_WEB_HELPER_COMMON_CONTRACT_PAGE_MESSAGE_H_
#include <string>
#include "common/contract/webui_limits.h"

namespace nexus_web_helper {
enum class LatencyPhase { kNone, kBegin, kRenew, kEnd };
struct PageUpstreamMessage {
  std::string context_token;
  std::string kind;
  std::string encoded_payload;
  std::string coalesce_key;
  LatencyPhase latency = LatencyPhase::kNone;
};
bool ParseLatencyPhase(const std::string& name, LatencyPhase* phase);
const char* LatencyPhaseName(LatencyPhase phase);
bool ValidPageUpstreamMessage(const PageUpstreamMessage& message);
}  // namespace nexus_web_helper
#endif
