#include "common/surface/framework_local_url.h"

#include <algorithm>
#include <cctype>
#include <string>

namespace nexus_web_helper {
namespace {

constexpr char kLocalOriginPrefix[] = "local-";
constexpr char kLocalOriginSuffix[] = ".localhost";
constexpr char kFileScheme[] = "file";
constexpr char kLocalPageScheme[] = "http";
constexpr char kSchemeSeparator[] = "://";
constexpr std::size_t kLocalOriginHexSegmentLength = 32;

std::string LowerAscii(std::string value) {
  std::transform(value.begin(), value.end(), value.begin(), [](char ch) {
    return static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
  });
  return value;
}

bool IsLowerHexDigit(char ch) {
  return (ch >= '0' && ch <= '9') || (ch >= 'a' && ch <= 'f');
}

bool IsHexSegment(const std::string& value) {
  if (value.size() != kLocalOriginHexSegmentLength) {
    return false;
  }
  for (char ch : value) {
    if (!IsLowerHexDigit(ch)) {
      return false;
    }
  }
  return true;
}

// Splits "scheme://authority/rest" into its parts. |rest| excludes the leading
// slash and stops at the first query or fragment marker. Returns false for
// URLs without a scheme separator. The authority may be empty (file:///path).
bool SplitUrlParts(const std::string& url,
                   std::string* scheme,
                   std::string* authority,
                   std::string* path) {
  const std::size_t separator = url.find(kSchemeSeparator);
  if (separator == std::string::npos) {
    return false;
  }
  *scheme = url.substr(0, separator);
  const std::size_t rest_begin = separator + 3;
  if (rest_begin >= url.size()) {
    return false;
  }
  const std::size_t path_marker = url.find_first_of("/?#", rest_begin);
  if (path_marker == std::string::npos || url[path_marker] != '/') {
    return false;
  }
  *authority = url.substr(rest_begin, path_marker - rest_begin);
  const std::size_t suffix_marker = url.find_first_of("?#", path_marker);
  *path = url.substr(
      path_marker, suffix_marker == std::string::npos
                       ? std::string::npos
                       : suffix_marker - path_marker);
  return !path->empty() && path->front() == '/';
}

}  // namespace

bool IsFrameworkLocalOriginHost(const std::string& host) {
  // The origin host is strictly lowercase ASCII by construction (Python emits
  // lowercase only); uppercase variants are rejected to stay consistent with
  // the Python-side validation.
  const std::size_t prefix_length = sizeof(kLocalOriginPrefix) - 1;
  const std::size_t suffix_length = sizeof(kLocalOriginSuffix) - 1;
  const std::size_t expected_size =
      prefix_length + kLocalOriginHexSegmentLength + 1 +
      kLocalOriginHexSegmentLength + suffix_length;
  if (host.size() != expected_size ||
      host.compare(0, prefix_length, kLocalOriginPrefix) != 0 ||
      host.compare(host.size() - suffix_length, suffix_length,
                   kLocalOriginSuffix) != 0) {
    return false;
  }
  const std::string segments =
      host.substr(prefix_length, host.size() - prefix_length - suffix_length);
  if (segments.size() != kLocalOriginHexSegmentLength * 2 + 1 ||
      segments[kLocalOriginHexSegmentLength] != '.') {
    return false;
  }
  return IsHexSegment(segments.substr(0, kLocalOriginHexSegmentLength)) &&
         IsHexSegment(segments.substr(kLocalOriginHexSegmentLength + 1));
}

bool IsFrameworkLocalOrigin(const std::string& origin) {
  const std::string prefix = std::string(kLocalPageScheme) + kSchemeSeparator;
  if (origin.size() <= prefix.size() ||
      origin.compare(0, prefix.size(), prefix) != 0) {
    return false;
  }
  std::string host = origin.substr(prefix.size());
  if (!host.empty() && host.back() == '/') {
    host.pop_back();
  }
  return IsFrameworkLocalOriginHost(host);
}

bool ParseFrameworkLocalDocumentUrl(const std::string& url,
                                    FrameworkLocalDocumentKey* key) {
  if (key == nullptr) {
    return false;
  }
  std::string scheme;
  std::string authority;
  std::string path;
  if (!SplitUrlParts(url, &scheme, &authority, &path)) {
    return false;
  }
  if (LowerAscii(scheme) == kFileScheme) {
    key->scheme = kFileScheme;
    key->host = LowerAscii(authority);
    key->path = path;
    return true;
  }
  if (scheme == kLocalPageScheme && IsFrameworkLocalOriginHost(authority)) {
    key->scheme = kLocalPageScheme;
    key->host = authority;
    key->path = path;
    return true;
  }
  return false;
}

bool IsFrameworkLocalUrl(const std::string& url) {
  FrameworkLocalDocumentKey key;
  return ParseFrameworkLocalDocumentUrl(url, &key);
}

bool IsSameFrameworkLocalDocument(const std::string& left,
                                  const std::string& right) {
  FrameworkLocalDocumentKey left_key;
  FrameworkLocalDocumentKey right_key;
  return ParseFrameworkLocalDocumentUrl(left, &left_key) &&
         ParseFrameworkLocalDocumentUrl(right, &right_key) &&
         left_key.scheme == right_key.scheme &&
         left_key.host == right_key.host && left_key.path == right_key.path;
}

bool ParseLocalPageUrl(const std::string& url,
                       std::string* host,
                       std::string* path) {
  if (host == nullptr || path == nullptr) {
    return false;
  }
  std::string scheme;
  std::string authority;
  std::string parsed_path;
  if (!SplitUrlParts(url, &scheme, &authority, &parsed_path)) {
    return false;
  }
  if (scheme != kLocalPageScheme || !IsFrameworkLocalOriginHost(authority)) {
    return false;
  }
  *host = authority;
  *path = parsed_path;
  return true;
}

}  // namespace nexus_web_helper
