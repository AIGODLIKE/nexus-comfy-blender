#include "common/runtime/local_page_protocol.h"

#include <algorithm>
#include <limits>
#include <sstream>

namespace nexus_web_resource_scheme {
namespace {

constexpr const char* kLocalPageIsolationContentSecurityPolicy =
    "default-src 'none'; style-src 'self' http: https: 'unsafe-inline'; "
    "frame-src 'none'; object-src 'none'; base-uri 'none'; "
    "form-action 'none'; worker-src 'self' blob:; ";

constexpr const char* kLocalPageNetworkContentSecurityPolicy =
    "script-src 'self' http: https: 'wasm-unsafe-eval'; "
    "img-src 'self' data: blob: nexus-web://resource nexus-web://upload "
    "http: https:; "
    "font-src 'self' data: blob: nexus-web://resource nexus-web://upload "
    "http: https:; "
    "media-src 'self' data: blob: nexus-web://resource nexus-web://upload "
    "http: https:; "
    "connect-src 'self' data: blob: nexus-web://resource nexus-web://upload "
    "http: https: ws: wss:; ";

int HexValue(char value) {
  if (value >= '0' && value <= '9') {
    return value - '0';
  }
  if (value >= 'a' && value <= 'f') {
    return value - 'a' + 10;
  }
  if (value >= 'A' && value <= 'F') {
    return value - 'A' + 10;
  }
  return -1;
}

bool ParseDecimal(const std::string& value, std::int64_t* parsed) {
  if (value.empty() || parsed == nullptr) {
    return false;
  }
  std::int64_t result = 0;
  for (char value_char : value) {
    if (value_char < '0' || value_char > '9') {
      return false;
    }
    const int digit = value_char - '0';
    if (result > (std::numeric_limits<std::int64_t>::max() - digit) / 10) {
      return false;
    }
    result = result * 10 + digit;
  }
  *parsed = result;
  return true;
}

}  // namespace

std::string LocalPageContentSecurityPolicy() {
  return std::string(kLocalPageIsolationContentSecurityPolicy) +
         kLocalPageNetworkContentSecurityPolicy;
}

bool DecodeAndValidateLocalPagePath(const std::string& encoded,
                                    std::string* relative) {
  if (relative == nullptr || encoded.empty() || encoded[0] != '/') {
    return false;
  }
  std::string decoded;
  decoded.reserve(encoded.size());
  for (std::size_t index = 0; index < encoded.size(); ++index) {
    char value = encoded[index];
    if (value == '%') {
      if (index + 2 >= encoded.size()) {
        return false;
      }
      const int high = HexValue(encoded[index + 1]);
      const int low = HexValue(encoded[index + 2]);
      if (high < 0 || low < 0) {
        return false;
      }
      value = static_cast<char>((high << 4) | low);
      index += 2;
      if (value == '/' || value == '\\') {
        return false;
      }
    }
    if (value == '\0' || value == '\\') {
      return false;
    }
    decoded.push_back(value);
  }
  if (decoded.empty() || decoded[0] != '/') {
    return false;
  }
  const std::string without_leading = decoded.substr(1);
  if (without_leading.empty() || without_leading.back() == '/') {
    return false;
  }
  std::istringstream stream(without_leading);
  std::string segment;
  while (std::getline(stream, segment, '/')) {
    if (segment.empty() || segment == "." || segment == "..") {
      return false;
    }
  }
  *relative = without_leading;
  return true;
}

bool ParseSingleByteRange(const std::string& header,
                          std::int64_t size,
                          std::int64_t* start,
                          std::int64_t* end) {
  if (size <= 0 || start == nullptr || end == nullptr ||
      header.compare(0, 6, "bytes=") != 0) {
    return false;
  }
  const std::string value = header.substr(6);
  if (value.find(',') != std::string::npos) {
    return false;
  }
  const std::string::size_type dash = value.find('-');
  if (dash == std::string::npos) {
    return false;
  }
  const std::string first = value.substr(0, dash);
  const std::string second = value.substr(dash + 1);
  if (first.empty()) {
    std::int64_t suffix_length = 0;
    if (!ParseDecimal(second, &suffix_length) || suffix_length <= 0) {
      return false;
    }
    *start = suffix_length >= size ? 0 : size - suffix_length;
    *end = size - 1;
    return true;
  }
  std::int64_t parsed_start = 0;
  if (!ParseDecimal(first, &parsed_start) || parsed_start >= size) {
    return false;
  }
  std::int64_t parsed_end = size - 1;
  if (!second.empty()) {
    if (!ParseDecimal(second, &parsed_end) || parsed_end < parsed_start) {
      return false;
    }
    parsed_end = std::min(parsed_end, size - 1);
  }
  *start = parsed_start;
  *end = parsed_end;
  return true;
}

namespace {

std::string TrimRangeWhitespace(const std::string& text) {
  const auto begin = text.find_first_not_of(" \t");
  if (begin == std::string::npos) return {};
  return text.substr(begin, text.find_last_not_of(" \t") - begin + 1);
}

// Saturation preserves the distinction between huge valid numbers and invalid
// syntax without overflowing offsets or narrowing the requested range.
bool ParseMediaPosition(const std::string& text, std::int64_t* result) {
  if (text.empty()) return false;
  *result = 0;
  for (const char ch : text) {
    if (ch < '0' || ch > '9') return false;
    const auto limit = std::numeric_limits<std::int64_t>::max();
    *result = *result > (limit - (ch - '0')) / 10
                  ? limit : *result * 10 + (ch - '0');
  }
  return true;
}

bool MediaEndPrecedesStart(const std::string& first, const std::string& last) {
  const auto start = std::min(first.find_first_not_of('0'), first.size());
  const auto end = std::min(last.find_first_not_of('0'), last.size());
  const auto first_digits = first.size() - start;
  const auto last_digits = last.size() - end;
  if (first_digits != last_digits) return first_digits > last_digits;
  return first.compare(start, first_digits, last, end, last_digits) > 0;
}

bool ParseMediaSegment(const std::string& text, std::int64_t size,
                       MediaByteRange* range) {
  const auto dash = text.find('-');
  if (dash == std::string::npos) return false;
  const auto first = text.substr(0, dash);
  const auto last = text.substr(dash + 1);
  std::int64_t start = 0;
  std::int64_t end = 0;
  if (first.empty()) {
    if (!ParseMediaPosition(last, &end)) return false;
    range->start = end >= size ? 0 : size - end;
    range->length = std::min(end, size);
  } else {
    if (!ParseMediaPosition(first, &start) ||
        (!last.empty() && !ParseMediaPosition(last, &end)) ||
        (!last.empty() && MediaEndPrecedesStart(first, last))) return false;
    range->start = start;
    range->length = start >= size ? 0 :
        (last.empty() ? size : std::min(end, size - 1) + 1) - start;
  }
  return true;
}

}  // namespace

MediaByteRange SelectMediaByteRange(const std::string& range,
                                   bool repeated_range,
                                   bool has_if_range,
                                   std::int64_t size,
                                   bool has_range) {
  MediaByteRange selected{200, 0, size};
  if (has_if_range) return selected;
  if (repeated_range) return {416, 0, 0};
  if (range.empty() && !has_range) return selected;
  const auto header = TrimRangeWhitespace(range);
  const auto equals = header.find('=');
  if (equals == std::string::npos || equals == 0) return {416, 0, 0};
  auto unit = header.substr(0, equals);
  for (char& ch : unit) {
    if (ch >= 'A' && ch <= 'Z') ch += 'a' - 'A';
    if (!((ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9') ||
          std::string("!#$%&'*+-.^_`|~").find(ch) != std::string::npos))
      return {416, 0, 0};
  }
  const auto ranges = TrimRangeWhitespace(header.substr(equals + 1));
  if (ranges.empty()) return {416, 0, 0};
  if (unit != "bytes") return selected;
  std::istringstream parts(ranges);
  std::string part;
  int count = 0;
  while (std::getline(parts, part, ',')) {
    if (!ParseMediaSegment(TrimRangeWhitespace(part), size, &selected))
      return {416, 0, 0};
    ++count;
  }
  if (count == 0 || header.back() == ',') return {416, 0, 0};
  if (count > 1) return {200, 0, size};
  selected.status = selected.length > 0 ? 206 : 416;
  return selected;
}

}  // namespace nexus_web_resource_scheme
