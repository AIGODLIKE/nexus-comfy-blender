#include "common/surface/webui_context.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cctype>
#include <sstream>
#include <utility>

#include "common/contract/event_payload.h"
#include "common/runtime/resource_manifest.h"
#include "common/surface/framework_local_url.h"
#include "include/cef_parser.h"

namespace nexus_web_helper {
namespace {

constexpr char kSurfaceIdKey[] = "nexus_surface_id";
constexpr char kSessionIdKey[] = "nexus_session_id";
constexpr char kSourceUrlKey[] = "nexus_source_url";
constexpr char kRuntimeProtocolKey[] = "nexus_runtime_protocol";

std::atomic<std::uint64_t> g_context_sequence{0};

}  // namespace

bool WebUIBrowserMetadata::valid() const {
  return !surface_id.empty() && !session_id.empty() && !source_url.empty() &&
         runtime_protocol > 0;
}

CefRefPtr<CefDictionaryValue> CreateWebUIBrowserExtraInfo(
    const WebUIBrowserMetadata& metadata) {
  if (!metadata.valid()) {
    return nullptr;
  }
  CefRefPtr<CefDictionaryValue> extra_info = CefDictionaryValue::Create();
  extra_info->SetString(kSurfaceIdKey, metadata.surface_id);
  extra_info->SetString(kSessionIdKey, metadata.session_id);
  extra_info->SetString(kSourceUrlKey, metadata.source_url);
  extra_info->SetInt(kRuntimeProtocolKey, metadata.runtime_protocol);
  if (metadata.preload && IsLocalWebUIFrameUrl(metadata.source_url)) {
    extra_info->SetString("nexus_preload", EncodePreloadResources(*metadata.preload));
  }
  return extra_info;
}

bool ReadWebUIBrowserExtraInfo(CefRefPtr<CefDictionaryValue> extra_info,
                               WebUIBrowserMetadata* metadata) {
  if (!extra_info || !metadata) {
    return false;
  }
  WebUIBrowserMetadata candidate;
  candidate.surface_id = extra_info->GetString(kSurfaceIdKey).ToString();
  candidate.session_id = extra_info->GetString(kSessionIdKey).ToString();
  candidate.source_url = extra_info->GetString(kSourceUrlKey).ToString();
  candidate.runtime_protocol = extra_info->GetInt(kRuntimeProtocolKey);
  if (IsLocalWebUIFrameUrl(candidate.source_url)) {
    const auto payload = extra_info->GetString("nexus_preload").ToString();
    if (payload.size() > kMaxPreloadControlBytes) return false;
    std::uint64_t epoch = 0;
    std::istringstream(payload) >> epoch;
    candidate.preload = ParsePreloadResources(payload, epoch, nexus_web_resource_scheme::Sha256Hex);
    if (!candidate.preload) return false;
  }
  if (!candidate.valid()) {
    return false;
  }
  *metadata = std::move(candidate);
  return true;
}

WebUIContextIdentity NewWebUIContextIdentity(int browser_id,
                                             const std::string& frame_id) {
  const std::uint64_t sequence =
      g_context_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
  const auto tick = std::chrono::steady_clock::now().time_since_epoch().count();
  std::ostringstream suffix;
  // CEF frame identifiers render as 64-bit integers (20 characters at most);
  // the frame id slice is capped well above that only to guarantee the token
  // can never exceed kMaxWebUIContextTokenBytes. The trailing tick/sequence
  // pair keeps the token unique even if a longer frame id were ever truncated.
  suffix << browser_id << "_" << frame_id.substr(0, 32) << "_" << tick << "_"
         << sequence;
  return WebUIContextIdentity{"doc_" + suffix.str(), "ctx_" + suffix.str()};
}

WebUIContextMessageKind ClassifyWebUIContextMessage(const std::string& name) {
  if (name == kNexusWebUIContextCreatedMessageName)
    return WebUIContextMessageKind::kCreated;
  if (name == kNexusWebUIContextReleasedMessageName)
    return WebUIContextMessageKind::kReleased;
  if (name == kNexusWebUIContextInitializedMessageName)
    return WebUIContextMessageKind::kInitialized;
  if (name == kNexusWebUIContextDeferredMessageName)
    return WebUIContextMessageKind::kDeferred;
  if (name == kNexusWebUIContextFailedMessageName)
    return WebUIContextMessageKind::kFailed;
  return WebUIContextMessageKind::kUnknown;
}

bool ParseWebUITextFocusProcessEvent(CefRefPtr<CefListValue> args,
                                     WebUITextFocusProcessEvent* event) {
  if (!args || !event || args->GetSize() < 4 ||
      args->GetType(0) != VTYPE_BOOL || args->GetType(1) != VTYPE_BOOL ||
      args->GetType(2) != VTYPE_STRING || args->GetType(3) != VTYPE_STRING) {
    return false;
  }
  WebUITextFocusProcessEvent candidate;
  candidate.focused = args->GetBool(0);
  candidate.editable = args->GetBool(1);
  candidate.element_tag = args->GetString(2).ToString();
  candidate.context_token = args->GetString(3).ToString();
  *event = std::move(candidate);
  return true;
}

bool ParseWebUIContextProcessEvent(CefRefPtr<CefListValue> args,
                                   WebUIContextProcessEvent* event) {
  if (!args || !event || args->GetSize() != 7 ||
      args->GetType(0) != VTYPE_STRING ||
      args->GetType(1) != VTYPE_STRING ||
      args->GetType(2) != VTYPE_STRING ||
      args->GetType(3) != VTYPE_STRING ||
      args->GetType(4) != VTYPE_INT ||
      args->GetType(5) != VTYPE_STRING || args->GetType(6) != VTYPE_STRING) {
    return false;
  }
  WebUIContextProcessEvent candidate;
  candidate.session_id = args->GetString(0).ToString();
  candidate.identity.document_id = args->GetString(1).ToString();
  candidate.identity.context_token = args->GetString(2).ToString();
  candidate.url = args->GetString(3).ToString();
  candidate.runtime_protocol = args->GetInt(4);
  candidate.frame_id = args->GetString(5).ToString();
  candidate.failure = args->GetString(6).ToString();
  if (candidate.session_id.empty() ||
      candidate.identity.document_id.empty() ||
      candidate.identity.context_token.empty() || candidate.url.empty() ||
      candidate.frame_id.empty() || candidate.failure.size() > 96 ||
      candidate.failure.find_first_not_of("abcdefghijklmnopqrstuvwxyz_;") != std::string::npos ||
      candidate.runtime_protocol <= 0) {
    return false;
  }
  *event = std::move(candidate);
  return true;
}

bool IsTrustedLocalWebUIDocument(const std::string& source_url,
                                 const std::string& context_url) {
  return IsSameFrameworkLocalDocument(source_url, context_url);
}

bool IsLocalWebUIFrameUrl(const std::string& url) {
  return IsFrameworkLocalUrl(url);
}

std::string WebUIContextLifecycleJson(
    const WebUIBrowserMetadata& metadata,
    const WebUIContextIdentity& identity,
    const std::string& url,
    int browser_id,
    const std::string& frame_id,
    bool trusted, std::uint64_t page_generation) {
  std::ostringstream out;
  out << "{\"browserId\":" << browser_id << ",\"contextToken\":\""
      << JsonEscape(identity.context_token) << "\",\"documentId\":\""
      << JsonEscape(identity.document_id) << "\",\"frameId\":\""
      << JsonEscape(frame_id) << "\",\"runtimeProtocol\":" << metadata.runtime_protocol
      << ",\"pageGeneration\":" << page_generation
      << ",\"sessionId\":\"" << JsonEscape(metadata.session_id)
      << "\",\"trusted\":" << (trusted ? "true" : "false")
      << ",\"url\":\"" << JsonEscape(url) << "\"}";
  return out.str();
}

}  // namespace nexus_web_helper
