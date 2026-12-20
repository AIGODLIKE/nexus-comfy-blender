#ifndef NEXUS_WEB_HELPER_COMMON_SURFACE_WEBUI_CONTEXT_H_
#define NEXUS_WEB_HELPER_COMMON_SURFACE_WEBUI_CONTEXT_H_

#include <cstddef>
#include <cstdint>
#include <string>

#include "common/contract/protocol_versions.h"
#include "common/contract/page_message.h"
#include "common/runtime/preload_resources.h"
#include "include/cef_values.h"

namespace nexus_web_helper {

// Maximum legal context token length in bytes. NewWebUIContextIdentity builds
// tokens as "ctx_<browser_id>_<frame_id>_<tick>_<sequence>"; every component
// is an integer rendering in practice (a 64-bit frame id is at most 20
// characters), so a real token stays under ~80 bytes. 128 bytes leaves
// comfortable headroom above that worst case and keeps the context-bound
// message wrapper inside kMaxWebUIEventPayloadBytes even with a maximum-size
// payload.
inline constexpr std::size_t kMaxWebUIContextTokenBytes = 128;

struct WebUIBrowserMetadata {
  std::string surface_id;
  std::string session_id;
  std::string source_url;
  int runtime_protocol = 0;
  std::shared_ptr<const PreloadResources> preload = nullptr;

  bool valid() const;
};

struct WebUIContextIdentity {
  std::string document_id;
  std::string context_token;

  bool Matches(const std::string& document, const std::string& token) const {
    return document_id == document && context_token == token;
  }
};

enum class WebUIContextMessageKind {
  kUnknown,
  kCreated,
  kReleased,
  kInitialized,
  kDeferred,
  kFailed,
};

struct WebUITextFocusProcessEvent {
  bool focused = false;
  bool editable = false;
  std::string element_tag;
  std::string context_token;
};

struct WebUIContextProcessEvent {
  std::string session_id;
  WebUIContextIdentity identity;
  std::string url;
  int runtime_protocol = 0;
  std::string frame_id;
  std::string failure;

  bool Matches(const std::string& session, const std::string& frame) const {
    return session_id == session && frame_id == frame &&
           runtime_protocol == kNexusWebUIBinaryProtocol;
  }
};

CefRefPtr<CefDictionaryValue> CreateWebUIBrowserExtraInfo(
    const WebUIBrowserMetadata& metadata);
bool ReadWebUIBrowserExtraInfo(CefRefPtr<CefDictionaryValue> extra_info,
                               WebUIBrowserMetadata* metadata);
WebUIContextIdentity NewWebUIContextIdentity(int browser_id,
                                             const std::string& frame_id);
WebUIContextMessageKind ClassifyWebUIContextMessage(const std::string& name);
bool ParseWebUITextFocusProcessEvent(CefRefPtr<CefListValue> args,
                                     WebUITextFocusProcessEvent* event);
bool ParseWebUIContextProcessEvent(CefRefPtr<CefListValue> args,
                                   WebUIContextProcessEvent* event);
bool IsTrustedLocalWebUIDocument(const std::string& source_url,
                                 const std::string& context_url);
bool IsLocalWebUIFrameUrl(const std::string& url);
std::string WebUIContextLifecycleJson(
    const WebUIBrowserMetadata& metadata,
    const WebUIContextIdentity& identity,
    const std::string& url,
    int browser_id,
    const std::string& frame_id,
    bool trusted,
    std::uint64_t page_generation);

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_HELPER_COMMON_SURFACE_WEBUI_CONTEXT_H_
