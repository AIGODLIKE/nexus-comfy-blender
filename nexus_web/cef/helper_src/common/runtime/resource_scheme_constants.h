#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_SCHEME_CONSTANTS_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_SCHEME_CONSTANTS_H_

#include <cstdint>

namespace nexus_web_resource_scheme {

inline constexpr char kSchemeName[] = "nexus-web";
inline constexpr char kResourceHost[] = "resource";
inline constexpr char kUploadHost[] = "upload";
inline constexpr int kShortDigestLength = 12;
inline constexpr std::int64_t kMaxUploadBytes = 64LL * 1024LL * 1024LL;

}  // namespace nexus_web_resource_scheme

#endif  // NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_SCHEME_CONSTANTS_H_
