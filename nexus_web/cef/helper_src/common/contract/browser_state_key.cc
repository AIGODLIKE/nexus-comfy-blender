#include "common/contract/browser_state_key.h"

#include <cctype>
#include <sstream>

namespace nexus_web_helper {
namespace {

bool IsBrowserStateKeyChar(char value) {
  return (value >= 'A' && value <= 'Z') || (value >= 'a' && value <= 'z') ||
         (value >= '0' && value <= '9') || value == '_' || value == '.' ||
         value == '-';
}

bool IsValidBrowserStatePart(const std::string& raw_part) {
  std::size_t start = 0;
  while (start < raw_part.size() &&
         std::isspace(static_cast<unsigned char>(raw_part[start])) != 0) {
    ++start;
  }
  std::size_t end = raw_part.size();
  while (end > start &&
         std::isspace(static_cast<unsigned char>(raw_part[end - 1])) != 0) {
    --end;
  }
  if (start == end) {
    return false;
  }

  std::string safe;
  bool previous_was_unsafe = false;
  for (std::size_t index = start; index < end; ++index) {
    const char ch = raw_part[index];
    if (IsBrowserStateKeyChar(ch)) {
      safe.push_back(ch);
      previous_was_unsafe = false;
    } else if (!previous_was_unsafe) {
      safe.push_back('_');
      previous_was_unsafe = true;
    }
  }
  while (!safe.empty() && (safe.front() == '.' || safe.front() == '_')) {
    safe.erase(safe.begin());
  }
  while (!safe.empty() && (safe.back() == '.' || safe.back() == '_')) {
    safe.pop_back();
  }
  return !safe.empty();
}

}  // namespace

bool IsValidBrowserStateKey(const std::string& value) {
  if (value.empty() || value.front() == '/' || value.back() == '/') {
    return false;
  }
  std::istringstream stream(value);
  std::string raw_part;
  while (std::getline(stream, raw_part, '/')) {
    if (!IsValidBrowserStatePart(raw_part)) {
      return false;
    }
  }
  return true;
}

}  // namespace nexus_web_helper
