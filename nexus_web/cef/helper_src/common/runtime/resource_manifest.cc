#include "common/runtime/resource_manifest.h"

#include <chrono>
#include <cmath>
#include <cstdint>
#include <limits>
#include <sstream>
#include <string>

#include "include/cef_parser.h"
#include "include/cef_values.h"
#include "common/contract/webui_limits.h"
#include "common/runtime/resource_scheme_constants.h"

namespace nexus_web_resource_scheme {
namespace {

bool IsTokenChar(char ch) {
  return (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') ||
         (ch >= '0' && ch <= '9') || ch == '_' || ch == '-';
}

bool IsValidToken(const std::string& token) {
  if (token.size() != kTokenLength) {
    return false;
  }
  for (char ch : token) {
    if (!IsTokenChar(ch)) {
      return false;
    }
  }
  return true;
}

bool IsValidDataFileName(const std::string& value) {
  constexpr std::size_t kExpectedLength = 4 + 32 + 4;
  if (value.size() != kExpectedLength || value.rfind("res_", 0) != 0 ||
      value.substr(value.size() - 4) != ".bin") {
    return false;
  }
  for (std::size_t index = 4; index < value.size() - 4; ++index) {
    const char ch = value[index];
    if (!((ch >= '0' && ch <= '9') || (ch >= 'a' && ch <= 'f'))) {
      return false;
    }
  }
  return true;
}

std::string HeaderString(CefRefPtr<CefDictionaryValue> dict,
                         const std::string& key) {
  if (!dict || !dict->HasKey(key) || dict->GetType(key) != VTYPE_STRING) {
    return std::string();
  }
  return dict->GetString(key).ToString();
}

double HeaderDouble(CefRefPtr<CefDictionaryValue> dict,
                    const std::string& key) {
  if (!dict || !dict->HasKey(key)) {
    return 0.0;
  }
  if (dict->GetType(key) == VTYPE_DOUBLE) {
    const double value = dict->GetDouble(key);
    return std::isfinite(value) ? value : 0.0;
  }
  if (dict->GetType(key) == VTYPE_INT) {
    return static_cast<double>(dict->GetInt(key));
  }
  return 0.0;
}

std::int64_t HeaderInt64(CefRefPtr<CefDictionaryValue> dict,
                         const std::string& key) {
  if (!dict || !dict->HasKey(key)) {
    return -1;
  }
  if (dict->GetType(key) == VTYPE_INT) {
    return dict->GetInt(key);
  }
  if (dict->GetType(key) == VTYPE_DOUBLE) {
    const double value = dict->GetDouble(key);
    const double minimum =
        static_cast<double>(std::numeric_limits<std::int64_t>::min());
    const double maximum =
        static_cast<double>(std::numeric_limits<std::int64_t>::max());
    if (!std::isfinite(value) || value < minimum || value >= maximum ||
        std::trunc(value) != value) {
      return -1;
    }
    return static_cast<std::int64_t>(value);
  }
  return -1;
}

bool IsSafeMime(const std::string& mime) {
  if (mime.empty() || mime.size() > nexus_web_helper::kWebUIMimeMaxLength) {
    return false;
  }
  return mime.find('\r') == std::string::npos &&
         mime.find('\n') == std::string::npos &&
         mime.find('/') != std::string::npos;
}

double WallTimeSeconds() {
  return std::chrono::duration<double>(
             std::chrono::system_clock::now().time_since_epoch())
      .count();
}

}  // namespace

bool ParseResourceUrl(const std::string& url, ParsedResourceUrl* parsed) {
  CefURLParts parts;
  if (!CefParseURL(url, parts)) {
    return false;
  }
  if (CefString(&parts.scheme).ToString() != kSchemeName) {
    return false;
  }
  parsed->host = CefString(&parts.host).ToString();
  if (!CefString(&parts.query).ToString().empty() ||
      !CefString(&parts.fragment).ToString().empty()) {
    return false;
  }
  const std::string path = CefString(&parts.path).ToString();
  if (path.size() != static_cast<std::size_t>(kTokenLength + 1) ||
      path.empty() || path[0] != '/') {
    return false;
  }
  parsed->token = path.substr(1);
  return IsValidToken(parsed->token);
}

bool ParseResourceHost(const std::string& url, std::string* host) {
  CefURLParts parts;
  if (!CefParseURL(url, parts)) {
    return false;
  }
  if (CefString(&parts.scheme).ToString() != kSchemeName) {
    return false;
  }
  *host = CefString(&parts.host).ToString();
  return true;
}

bool ParseManifest(const std::string& text,
                   const std::string& expected_digest,
                   Manifest* manifest) {
  CefRefPtr<CefValue> value = CefParseJSON(text, JSON_PARSER_RFC);
  if (!value || value->GetType() != VTYPE_DICTIONARY) {
    return false;
  }
  CefRefPtr<CefDictionaryValue> dict = value->GetDictionary();
  if (!dict || dict->GetInt("version") != 1) {
    return false;
  }
  if (!HeaderString(dict, "direction").empty()) {
    return false;
  }
  manifest->token_digest = HeaderString(dict, "tokenSha256");
  manifest->data_file_name = HeaderString(dict, "dataFileName");
  manifest->mime = HeaderString(dict, "mime");
  manifest->byte_length = HeaderInt64(dict, "byteLength");
  manifest->expires_at_unix = HeaderDouble(dict, "expiresAtUnix");
  if (manifest->token_digest != expected_digest ||
      !IsValidDataFileName(manifest->data_file_name) ||
      !IsSafeMime(manifest->mime) || manifest->byte_length < 0 ||
      manifest->expires_at_unix <= WallTimeSeconds()) {
    return false;
  }
  CefRefPtr<CefDictionaryValue> binding = dict->GetDictionary("binding");
  manifest->session_id = HeaderString(binding, "sessionId");
  manifest->document_id = HeaderString(binding, "documentId");
  manifest->surface_id = HeaderString(binding, "surfaceId");
  manifest->browser_state_key = HeaderString(binding, "browserStateKey");
  return !manifest->session_id.empty() && !manifest->document_id.empty() &&
         !manifest->surface_id.empty() && !manifest->browser_state_key.empty();
}

bool ParseUploadManifest(const std::string& text,
                         const std::string& expected_digest,
                         Manifest* manifest) {
  CefRefPtr<CefValue> value = CefParseJSON(text, JSON_PARSER_RFC);
  if (!value || value->GetType() != VTYPE_DICTIONARY) {
    return false;
  }
  CefRefPtr<CefDictionaryValue> dict = value->GetDictionary();
  if (!dict || dict->GetInt("version") != 1) {
    return false;
  }
  manifest->direction = HeaderString(dict, "direction");
  manifest->state = HeaderString(dict, "state");
  manifest->token_digest = HeaderString(dict, "tokenSha256");
  manifest->data_file_name = HeaderString(dict, "dataFileName");
  manifest->resource_id = HeaderString(dict, "resourceId");
  manifest->mime = HeaderString(dict, "mime");
  manifest->byte_length = HeaderInt64(dict, "byteLength");
  manifest->expires_at_unix = HeaderDouble(dict, "expiresAtUnix");
  if (manifest->direction != "upload" || manifest->state != "pending" ||
      manifest->token_digest != expected_digest ||
      manifest->resource_id.empty() ||
      !IsValidDataFileName(manifest->data_file_name) ||
      !IsSafeMime(manifest->mime) || manifest->byte_length <= 0 ||
      manifest->byte_length > kMaxUploadBytes ||
      manifest->expires_at_unix <= WallTimeSeconds()) {
    return false;
  }
  CefRefPtr<CefDictionaryValue> binding = dict->GetDictionary("binding");
  manifest->session_id = HeaderString(binding, "sessionId");
  manifest->document_id = HeaderString(binding, "documentId");
  manifest->surface_id = HeaderString(binding, "surfaceId");
  manifest->browser_state_key = HeaderString(binding, "browserStateKey");
  return !manifest->session_id.empty() && !manifest->document_id.empty() &&
         !manifest->surface_id.empty() && !manifest->browser_state_key.empty();
}

bool ReadSinglePostBytes(CefRefPtr<CefRequest> request,
                         std::int64_t expected,
                         std::string* body,
                         std::string* reason) {
  if (expected <= 0 || expected > kMaxUploadBytes) {
    *reason = "upload_oversize";
    return false;
  }
  CefRefPtr<CefPostData> post_data = request ? request->GetPostData() : nullptr;
  if (!post_data || post_data->HasExcludedElements() ||
      post_data->GetElementCount() != 1) {
    *reason = "upload_body_invalid";
    return false;
  }
  CefPostData::ElementVector elements;
  post_data->GetElements(elements);
  if (elements.size() != 1 || !elements[0] ||
      elements[0]->GetType() != PDE_TYPE_BYTES) {
    *reason = "upload_body_invalid";
    return false;
  }
  const std::size_t actual = elements[0]->GetBytesCount();
  if (actual != static_cast<std::size_t>(expected) ||
      actual > static_cast<std::size_t>(kMaxUploadBytes)) {
    *reason = "upload_size_mismatch";
    return false;
  }
  body->assign(actual, '\0');
  const std::size_t copied = elements[0]->GetBytes(actual, &(*body)[0]);
  if (copied != actual) {
    body->clear();
    *reason = "upload_body_invalid";
    return false;
  }
  return true;
}

}  // namespace nexus_web_resource_scheme
