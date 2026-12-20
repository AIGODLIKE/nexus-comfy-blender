#include "common/contract/page_message.h"
#include "common/contract/event_payload.h"

namespace nexus_web_helper {
const char* LatencyPhaseName(LatencyPhase phase) {
  switch (phase) {
    case LatencyPhase::kNone: return "none";
    case LatencyPhase::kBegin: return "begin";
    case LatencyPhase::kRenew: return "renew";
    case LatencyPhase::kEnd: return "end";
  }
  return "";
}
bool ParseLatencyPhase(const std::string& name, LatencyPhase* phase) {
  if (name == "none") *phase = LatencyPhase::kNone;
  else if (name == "begin") *phase = LatencyPhase::kBegin;
  else if (name == "renew") *phase = LatencyPhase::kRenew;
  else if (name == "end") *phase = LatencyPhase::kEnd;
  else return false;
  return true;
}
bool ValidPageUpstreamMessage(const PageUpstreamMessage& message) {
  if (message.latency != LatencyPhase::kNone && message.latency != LatencyPhase::kBegin &&
      message.latency != LatencyPhase::kRenew && message.latency != LatencyPhase::kEnd) return false;
  if (message.kind != "ordered" && message.kind != "latest") return false;
  if (message.coalesce_key.size() > kPageMessageKeyBytes ||
      message.coalesce_key.find('\0') != std::string::npos ||
      message.context_token.empty() || message.context_token.size() > 128 ||
      message.encoded_payload.size() > kMaxWebUIMessagePayloadBytes) return false;
  if (message.kind == "latest" && message.coalesce_key.empty()) return false;
  if (message.latency != LatencyPhase::kNone && message.coalesce_key.empty()) return false;
  if (message.latency == LatencyPhase::kRenew && message.kind != "latest") return false;
  if ((message.latency == LatencyPhase::kBegin || message.latency == LatencyPhase::kEnd) &&
      message.kind != "ordered") return false;
  return !message.encoded_payload.empty() || message.latency == LatencyPhase::kEnd;
}
}  // namespace nexus_web_helper
