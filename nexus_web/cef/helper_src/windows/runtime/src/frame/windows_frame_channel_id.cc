#ifndef NOMINMAX
#define NOMINMAX
#endif

#include "frame/windows_frame_channel_id.h"

#include <sstream>

#include "nexus_web_bridge_contract.h"
#include "win/utf8.h"

namespace {

constexpr std::size_t kFrameChannelPartMaxLength = 95;

}  // namespace

bool ParseWindowsFrameChannel(const std::string& channel_id,
                              std::string* slot_suffix,
                              std::string* epoch) {
  static const std::string kPrefix =
      NEXUS_WEB_WINDOWS_SHARED_FRAME_CHANNEL_PREFIX;
  if (channel_id.compare(0, kPrefix.size(), kPrefix) != 0) {
    return false;
  }
  const std::string rest = channel_id.substr(kPrefix.size());
  const std::size_t colon = rest.find(':');
  if (colon == std::string::npos) {
    return false;
  }
  *slot_suffix = rest.substr(0, colon);
  *epoch = rest.substr(colon + 1);
  return !slot_suffix->empty() && !epoch->empty() &&
         slot_suffix->size() <= kFrameChannelPartMaxLength &&
         epoch->size() <= kFrameChannelPartMaxLength;
}

std::string SanitizeFrameObjectPart(const std::string& value) {
  std::string safe;
  safe.reserve(value.size());
  for (const char c : value) {
    const bool keep = (c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') ||
                      (c >= 'a' && c <= 'z') || c == '_';
    safe.push_back(keep ? c : '_');
  }
  const size_t begin = safe.find_first_not_of('_');
  const size_t end = safe.find_last_not_of('_');
  if (begin == std::string::npos) {
    return NEXUS_WEB_WINDOWS_FRAME_SLOT_FALLBACK;
  }
  return safe.substr(begin, end - begin + 1);
}

std::wstring BuildFrameObjectName(const char* kind,
                                  const std::string& slot_suffix,
                                  const std::string& epoch) {
  std::ostringstream stream;
  stream << "Local\\NexusWebUIFrame" << kind << "_"
         << SanitizeFrameObjectPart(slot_suffix) << "_"
         << SanitizeFrameObjectPart(epoch);
  return WideFromUtf8(stream.str());
}
