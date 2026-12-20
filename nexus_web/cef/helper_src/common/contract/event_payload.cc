#include "common/contract/event_payload.h"

#include <iomanip>
#include <sstream>

std::string JsonEscape(const std::string& value) {
  std::ostringstream escaped;
  for (const char ch : value) {
    switch (ch) {
      case '\\':
        escaped << "\\\\";
        break;
      case '"':
        escaped << "\\\"";
        break;
      case '\b':
        escaped << "\\b";
        break;
      case '\f':
        escaped << "\\f";
        break;
      case '\n':
        escaped << "\\n";
        break;
      case '\r':
        escaped << "\\r";
        break;
      case '\t':
        escaped << "\\t";
        break;
      default:
        if (static_cast<unsigned char>(ch) < 0x20) {
          escaped << "\\u" << std::hex << std::setw(4) << std::setfill('0')
                  << static_cast<int>(static_cast<unsigned char>(ch))
                  << std::dec << std::setfill(' ');
        } else {
          escaped << ch;
        }
        break;
    }
  }
  return escaped.str();
}

std::string BrowserStateJson(const std::string& url,
                             const std::string& title,
                             bool can_go_back,
                             bool can_go_forward,
                             bool loading) {
  std::ostringstream out;
  out << "{\"canGoBack\":" << (can_go_back ? "true" : "false")
      << ",\"canGoForward\":" << (can_go_forward ? "true" : "false")
      << ",\"loading\":" << (loading ? "true" : "false")
      << ",\"title\":\"" << JsonEscape(title) << "\",\"url\":\""
      << JsonEscape(url) << "\"}";
  return out.str();
}

std::string TextFocusJson(bool focused,
                          bool editable,
                          const std::string& element_tag) {
  std::ostringstream out;
  out << "{\"editable\":" << (editable ? "true" : "false")
      << ",\"element_tag\":\"" << JsonEscape(element_tag)
      << "\",\"focused\":" << (focused ? "true" : "false") << "}";
  return out.str();
}

std::string ContextBoundWebUIMessageJson(
    const std::string& context_token,
    const std::string& encoded_payload) {
  std::ostringstream out;
  out << "{\"contextToken\":\"" << JsonEscape(context_token)
      << "\",\"payload\":\"" << JsonEscape(encoded_payload) << "\"}";
  return out.str();
}

std::string PageUpstreamMessageJson(const std::string& context_token,
                                    const std::string& key,
                                    const std::string& encoded_payload,
                                    std::int64_t deadline) {
  std::ostringstream out;
  out << "{\"contextToken\":\"" << JsonEscape(context_token)
      << "\",\"key\":\"" << JsonEscape(key)
      << "\",\"payload\":\"" << JsonEscape(encoded_payload) << "\",\"deadline\":" << deadline << "}";
  return out.str();
}

std::string ResourceRejectJson(const std::string& reason,
                               int count,
                               const std::string& token_short_digest) {
  std::ostringstream out;
  out << "{\"reason\":\"" << JsonEscape(reason) << "\",\"count\":"
      << count;
  if (!token_short_digest.empty()) {
    out << ",\"tokenShortDigest\":\"" << JsonEscape(token_short_digest)
        << "\"";
  }
  out << "}";
  return out.str();
}
