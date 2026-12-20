#include "contract/event_protocol.h"

#include <chrono>
#include <sstream>

#include "common/surface/framework_local_url.h"

double SteadyNowMs() {
  return std::chrono::duration<double, std::milli>(
             std::chrono::steady_clock::now().time_since_epoch())
      .count();
}

double WallNowMs() {
  return std::chrono::duration<double, std::milli>(
             std::chrono::system_clock::now().time_since_epoch())
      .count();
}

std::string SanitizedUrl(const std::string& url) {
  if (url.rfind("data:", 0) == 0) {
    return "data:<redacted>";
  }
  const size_t marker = url.find_first_of("?#");
  std::string sanitized =
      marker == std::string::npos ? url : url.substr(0, marker);
  if (sanitized.size() > 512) {
    sanitized.resize(512);
    sanitized += "...";
  }
  return sanitized;
}

std::string SourceKindForSurfaceUrl(const std::string& url) {
  if ((url.rfind("http://", 0) == 0 || url.rfind("https://", 0) == 0) &&
      !nexus_web_helper::IsFrameworkLocalUrl(url)) {
    return "remote_url";
  }
  return "local_plugin";
}

std::string ObjectDetail(
    std::initializer_list<std::pair<std::string, std::string>> values) {
  std::ostringstream out;
  out << "{";
  bool first = true;
  for (const auto& item : values) {
    if (!first) {
      out << ",";
    }
    first = false;
    out << "\"" << JsonEscape(item.first) << "\":\"" << JsonEscape(item.second)
        << "\"";
  }
  out << "}";
  return out.str();
}
