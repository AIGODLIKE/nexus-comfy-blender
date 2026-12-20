#include "common/runtime/local_page_mime.h"

#include <algorithm>
#include <atomic>
#include <charconv>
#include <sstream>
#include <utility>
#include <vector>

namespace nexus_web_resource_scheme {
namespace {

constexpr size_t kMaxMimeDataBytes = 32 * 1024;
constexpr size_t kMaxMimeMappings = 256;
constexpr size_t kMaxUtf8Rules = 32;

bool IsAlnum(char ch) {
  return (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') ||
         (ch >= '0' && ch <= '9');
}

std::string LowerAscii(std::string value) {
  for (char& ch : value) {
    if (ch >= 'A' && ch <= 'Z') ch = static_cast<char>(ch + 'a' - 'A');
  }
  return value;
}

bool IsMimePart(const std::string& value) {
  if (value.empty() || !IsAlnum(value.front())) return false;
  return std::all_of(value.begin(), value.end(), [](char ch) {
    return IsAlnum(ch) || std::string("!#$&^_.+-").find(ch) != std::string::npos;
  });
}

bool IsMime(const std::string& value, bool family = false) {
  const auto slash = value.find('/');
  if (value.size() > 127 || slash == std::string::npos ||
      !IsMimePart(value.substr(0, slash))) return false;
  const auto subtype = value.substr(slash + 1);
  return (family && subtype == "*") || IsMimePart(subtype);
}

std::vector<std::string> Record(std::istringstream& input) {
  std::string line;
  if (!std::getline(input, line)) return {};
  std::istringstream fields(line);
  std::vector<std::string> result;
  std::string field;
  while (std::getline(fields, field, ' ')) result.push_back(field);
  if (!line.empty() && line.back() == ' ') result.emplace_back();
  return result;
}

bool ReadMime(std::istringstream& input, const std::string& name, std::string* value) {
  const auto fields = Record(input);
  if (fields.size() != 2 || fields[0] != name || !IsMime(fields[1])) return false;
  *value = LowerAscii(fields[1]);
  return true;
}

bool ReadUtf8(std::istringstream& input, std::set<std::string>* rules) {
  const auto fields = Record(input);
  if (fields.size() < 2 || fields.size() > kMaxUtf8Rules + 1 || fields[0] != "utf8") return false;
  for (size_t index = 1; index < fields.size(); ++index) {
    if (!IsMime(fields[index], true) || !rules->insert(LowerAscii(fields[index])).second) return false;
  }
  return true;
}

bool ReadMappings(std::istringstream& input, LocalPageMimeRules* rules) {
  const auto fields = Record(input);
  if (fields.size() != 2 || fields[0] != "mappings" || fields[1].empty() ||
      fields[1].size() > 3 || fields[1][0] == '0') return false;
  size_t count = 0;
  const auto& number = fields[1];
  const auto parsed = std::from_chars(number.data(), number.data() + number.size(), count);
  if (parsed.ec != std::errc() || parsed.ptr != number.data() + number.size() ||
      count == 0 || count > kMaxMimeMappings) return false;
  for (size_t index = 0; index < count; ++index) {
    const auto item = Record(input);
    if (item.size() != 2 || item[0].empty() || item[0].size() > 32 ||
        !std::all_of(item[0].begin(), item[0].end(), IsAlnum) || !IsMime(item[1]) ||
        !rules->mappings.emplace(LowerAscii(item[0]), LowerAscii(item[1])).second) return false;
  }
  return input.peek() == std::char_traits<char>::eof();
}

std::string ExtensionOf(const std::string& path) {
  const auto separator = path.find_last_of('/');
  const auto dot = path.find_last_of('.');
  if (dot == std::string::npos || (separator != std::string::npos && dot < separator)) return {};
  return LowerAscii(path.substr(dot + 1));
}

}  // namespace

std::shared_ptr<const LocalPageMimeRules> ParseLocalPageMimeRules(const std::string& content) {
  if (content.empty() || content.size() > kMaxMimeDataBytes || content.back() != '\n') return nullptr;
  std::istringstream input(content);
  std::string header;
  std::getline(input, header);
  auto rules = std::make_shared<LocalPageMimeRules>();
  if (header != "local-page-mime 1" || !ReadMime(input, "fallback", &rules->fallback) ||
      !ReadMime(input, "extensionless-main", &rules->extensionless_main) ||
      !ReadUtf8(input, &rules->utf8) || !ReadMappings(input, rules.get())) return nullptr;
  return rules;
}

std::string MimeForPath(const LocalPageMimeRules& rules, const std::string& path,
                        bool main_document) {
  const auto extension = ExtensionOf(path);
  if (extension.empty() && main_document) return rules.extensionless_main;
  const auto found = rules.mappings.find(extension);
  return found == rules.mappings.end() ? rules.fallback : found->second;
}

bool MimeUsesUtf8Charset(const LocalPageMimeRules& rules, const std::string& mime) {
  const auto value = LowerAscii(mime);
  return rules.utf8.count(value) || rules.utf8.count(value.substr(0, value.find('/') + 1) + "*");
}

bool LocalPageMimeSnapshot::Publish(std::shared_ptr<const LocalPageMimeRules> rules) {
  if (!rules) return false;
  std::shared_ptr<const LocalPageMimeRules> expected;
  return std::atomic_compare_exchange_strong(&rules_, &expected, rules) || expected == rules;
}

std::shared_ptr<const LocalPageMimeRules> LocalPageMimeSnapshot::Read() const {
  return std::atomic_load(&rules_);
}

}  // namespace nexus_web_resource_scheme
