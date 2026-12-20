#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_LOCAL_PAGE_PROTOCOL_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_LOCAL_PAGE_PROTOCOL_H_

#include <cstdint>
#include <string>

namespace nexus_web_resource_scheme {

// Strictly decodes one URL path exactly once. Invalid percent escapes,
// percent-encoded separators, absolute/empty segments, dot segments, NUL, and
// backslashes are rejected before filesystem access.
bool DecodeAndValidateLocalPagePath(const std::string& encoded,
                                    std::string* relative);

// Parses one RFC 7233 byte range, including open-ended and suffix forms.
// Multi-range, malformed, empty-file, and unsatisfiable requests are rejected.
bool ParseSingleByteRange(const std::string& header,
                          std::int64_t size,
                          std::int64_t* start,
                          std::int64_t* end);

struct MediaByteRange {
  int status = 200;
  std::int64_t start = 0;
  std::int64_t length = 0;
};

// Media-only response policy. An unmatched If-Range takes precedence over
// malformed ranges. This endpoint has no representation validators.
MediaByteRange SelectMediaByteRange(const std::string& range,
                                   bool repeated_range,
                                   bool has_if_range,
                                   std::int64_t size,
                                   bool has_range = false);

// Returns the fixed main-document CSP used by local-page responses.
std::string LocalPageContentSecurityPolicy();

}  // namespace nexus_web_resource_scheme

#endif  // NEXUS_WEB_HELPER_COMMON_RUNTIME_LOCAL_PAGE_PROTOCOL_H_
