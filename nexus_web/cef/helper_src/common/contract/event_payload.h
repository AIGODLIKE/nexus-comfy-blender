#ifndef NEXUS_WEB_HELPER_COMMON_CONTRACT_EVENT_PAYLOAD_H_
#define NEXUS_WEB_HELPER_COMMON_CONTRACT_EVENT_PAYLOAD_H_

#include <cstddef>
#include <cstdint>
#include <string>

inline constexpr char kNexusWebUIMessageName[] = "NexusWebUIMessage";
inline constexpr char kNexusWebUIContextCreatedMessageName[] =
    "NexusWebUIContextCreated";
inline constexpr char kNexusWebUIContextReleasedMessageName[] =
    "NexusWebUIContextReleased";
inline constexpr char kNexusWebUIContextInitializedMessageName[] =
    "NexusWebUIContextInitialized";
inline constexpr char kNexusWebUIContextDeferredMessageName[] =
    "NexusWebUIContextDeferred";
inline constexpr char kNexusWebUIContextFailedMessageName[] =
    "NexusWebUIContextFailed";
inline constexpr char kNexusWebTextFocusMessageName[] = "NexusWebTextFocus";
// Leave room for the helper-owned context identity wrapper in the 64 KiB
// upstream event slot.
inline constexpr std::size_t kMaxWebUIMessagePayloadBytes = 63 * 1024;
inline constexpr std::size_t kMaxWebUIEventPayloadBytes = 64 * 1024;
inline constexpr std::uint64_t kMaxWebUIEventLogBytes = 1024 * 1024;
inline constexpr std::uint64_t kRetainedWebUIEventLogBytes = 512 * 1024;

std::string JsonEscape(const std::string& value);
std::string BrowserStateJson(const std::string& url,
                             const std::string& title,
                             bool can_go_back,
                             bool can_go_forward,
                             bool loading);
std::string TextFocusJson(bool focused,
                          bool editable,
                          const std::string& element_tag);
// Lifecycle records are base64(JSON). Native text-focus records bind the
// context token around a base64 body; page records additionally carry an
// opaque key, independent of the framework business envelope.
std::string ContextBoundWebUIMessageJson(
    const std::string& context_token,
    const std::string& encoded_payload);
std::string PageUpstreamMessageJson(const std::string& context_token,
                                    const std::string& key,
                                    const std::string& encoded_payload,
                                    std::int64_t deadline);
std::string ResourceRejectJson(const std::string& reason,
                               int count,
                               const std::string& token_short_digest);

#endif  // NEXUS_WEB_HELPER_COMMON_CONTRACT_EVENT_PAYLOAD_H_
