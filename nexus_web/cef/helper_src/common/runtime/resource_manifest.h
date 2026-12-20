#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_MANIFEST_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_MANIFEST_H_

#include <cstddef>
#include <cstdint>
#include <string>

#include "include/cef_request.h"

namespace nexus_web_resource_scheme {

inline constexpr int kTokenLength = 43;
inline constexpr std::size_t kMaxManifestBytes = 64 * 1024;

struct ParsedResourceUrl {
  std::string host;
  std::string token;
};

struct Manifest {
  std::string token_digest;
  std::string data_file_name;
  std::string direction;
  std::string state;
  std::string resource_id;
  std::string mime;
  std::string session_id;
  std::string document_id;
  std::string surface_id;
  std::string browser_state_key;
  std::int64_t byte_length = 0;
  double expires_at_unix = 0.0;
};

std::string Sha256Hex(const std::string& value);
bool ParseResourceUrl(const std::string& url, ParsedResourceUrl* parsed);
bool ParseResourceHost(const std::string& url, std::string* host);
bool ParseManifest(const std::string& text,
                   const std::string& expected_digest,
                   Manifest* manifest);
bool ParseUploadManifest(const std::string& text,
                         const std::string& expected_digest,
                         Manifest* manifest);
bool ReadSinglePostBytes(CefRefPtr<CefRequest> request,
                         std::int64_t expected,
                         std::string* body,
                         std::string* reason);

}  // namespace nexus_web_resource_scheme

#endif  // NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_MANIFEST_H_
