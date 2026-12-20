#include "common/runtime/preload_resources.h"

#include <algorithm>
#include <charconv>
#include <set>
#include <sstream>
#include <string_view>
#include <utility>

#include "common/contract/base64.h"
#include "common/contract/standard_output_encoding.h"

namespace nexus_web_helper {
namespace {

bool IsDigest(const std::string& value) {
  return value.size() == 64 &&
         value.find_first_not_of("0123456789abcdef") == std::string::npos;
}

template <typename T>
bool ReadNumber(std::istringstream& input, T* value) {
  std::string token;
  if (!(input >> token) || token.empty() || token.size() > 20 ||
      token.find_first_not_of("0123456789") != std::string::npos) return false;
  const auto result = std::from_chars(token.data(), token.data() + token.size(), *value);
  return result.ec == std::errc() && result.ptr == token.data() + token.size();
}

bool IsRelease(const std::string& value) {
  if (value.empty() || value.size() > 64) return false;
  std::istringstream input(value);
  std::string part;
  int count = 0;
  while (std::getline(input, part, '.')) {
    if (part.empty() || part.find_first_not_of("0123456789") != std::string::npos ||
        (part.size() > 1 && part[0] == '0')) return false;
    ++count;
  }
  return count == 3 && value.back() != '.';
}

bool IsUtf8(const std::string& value) {
  size_t index = 0;
  while (index < value.size()) {
    const unsigned char first = value[index++];
    if (first < 0x80) continue;
    unsigned count = 0;
    std::uint32_t code = 0;
    if (first >= 0xc2 && first <= 0xdf) { count = 1; code = first & 0x1f; }
    else if (first >= 0xe0 && first <= 0xef) { count = 2; code = first & 0x0f; }
    else if (first >= 0xf0 && first <= 0xf4) { count = 3; code = first & 0x07; }
    else return false;
    if (index + count > value.size()) return false;
    for (unsigned offset = 0; offset < count; ++offset) {
      const unsigned char next = value[index++];
      if ((next & 0xc0) != 0x80) return false;
      code = (code << 6) | (next & 0x3f);
    }
    if ((count == 2 && code < 0x800) || (count == 3 && code < 0x10000) ||
        code > 0x10ffff || (code >= 0xd800 && code <= 0xdfff)) return false;
  }
  return true;
}

bool IsResourcePath(const std::string& path, const std::string& format) {
  if (format == "local-page-mime") return path == "runtime/preload_resources/local_page_mime.txt";
  if (format != "javascript") return false;
  constexpr std::string_view prefix = "runtime/preload_resources/";
  if (path.compare(0, prefix.size(), prefix) != 0 || path.size() <= prefix.size() + 3 ||
      path.compare(path.size() - 3, 3, ".js") != 0 || !IsUtf8(path)) return false;
  const std::string name = path.substr(prefix.size());
  return name.find_first_of("/\\:\0", 0, 4) == std::string::npos;
}

bool ReadResource(std::istringstream& input, size_t order, size_t* total,
                  size_t* metadata, PreloadDigest digest, PreloadResource* item) {
  size_t actual_order = 0, length = 0;
  std::string path64, body64;
  if (!ReadNumber(input, &actual_order) || !(input >> path64 >> item->format) ||
      !ReadNumber(input, &length) || !(input >> item->sha256) ||
      actual_order != order || length == 0 ||
      length > kMaxPreloadResourceBytes || *total + length > kMaxPreloadTotalBytes ||
      !IsDigest(item->sha256)) return false;
  *metadata += path64.size() + item->format.size() + item->sha256.size() + 32;
  if (*metadata > 16 * 1024 || !(input >> body64) ||
      body64.size() != 4 * ((length + 2) / 3)) return false;
  item->path = DecodeBase64String(path64);
  if (!IsResourcePath(item->path, item->format)) return false;
  item->content = DecodeBase64String(body64);
  const auto& content = item->content;
  if (content.size() != length || !IsUtf8(content) || content.back() != '\n' ||
      (length > 1 && content[length - 2] == '\n') ||
      content.find_first_of("\0\r", 0, 2) != std::string::npos ||
      digest(content) != item->sha256) return false;
  *total += length;
  return true;
}

bool ReadHeader(std::istringstream& input, std::uint64_t epoch, PreloadResources* candidate,
                size_t* expected_total, size_t* count) {
  size_t format = 0;
  if (!ReadNumber(input, &candidate->epoch) || !ReadNumber(input, &format) ||
      !(input >> candidate->release) || !ReadNumber(input, &candidate->generation) ||
      !(input >> candidate->fingerprint) || !ReadNumber(input, expected_total) || !ReadNumber(input, count) ||
      candidate->epoch != epoch || format != kPreloadFormatVersion || !IsRelease(candidate->release) ||
      candidate->generation <= 2 || !IsDigest(candidate->fingerprint) || *count == 0 ||
      *count > kMaxPreloadEntries || *expected_total > kMaxPreloadTotalBytes) return false;
  return true;
}

}  // namespace

std::string EncodePreloadResources(const PreloadResources& resources) {
  size_t total = 0;
  for (const auto& item : resources.resources) total += item.content.size();
  std::ostringstream out;
  out << resources.epoch << ' ' << kPreloadFormatVersion << ' ' << resources.release << ' ' << resources.generation
      << ' ' << resources.fingerprint << ' ' << total << ' ' << resources.resources.size();
  for (size_t order = 0; order < resources.resources.size(); ++order) {
    const auto& item = resources.resources[order];
    out << ' ' << order << ' ' << EncodeBase64String(item.path) << ' ' << item.format << ' '
        << item.content.size() << ' ' << item.sha256 << ' ' << EncodeBase64String(item.content);
  }
  return out.str();
}

std::shared_ptr<const PreloadResources> ParsePreloadResources(
    const std::string& payload, std::uint64_t epoch, PreloadDigest digest) {
  if (payload.empty() || payload.size() > kMaxPreloadControlBytes || epoch == 0 || !digest)
    return nullptr;
  std::istringstream input(payload);
  auto candidate = std::make_shared<PreloadResources>();
  size_t expected_total = 0, count = 0;
  if (!ReadHeader(input, epoch, candidate.get(), &expected_total, &count)) return nullptr;
  size_t total = 0, metadata = 256;
  std::set<std::string> paths;
  for (size_t order = 0; order < count; ++order) {
    PreloadResource item;
    if (!ReadResource(input, order, &total, &metadata, digest, &item) ||
        !paths.insert(item.path).second) return nullptr;
    if (item.format == "local-page-mime") {
      candidate->local_page_mime = nexus_web_resource_scheme::ParseLocalPageMimeRules(item.content);
      if (!candidate->local_page_mime) return nullptr;
    }
    candidate->resources.push_back(std::move(item));
  }
  std::string trailing;
  if (total != expected_total || input >> trailing || !candidate->local_page_mime || count < 2) return nullptr;
  return candidate;
}

bool PreloadResourceStore::Prepare(const std::string& payload,
                                  std::uint64_t epoch, PreloadDigest digest) {
  auto candidate = ParsePreloadResources(payload, epoch, digest);
  if (!candidate) return false;
  if (!resources_) {
    resources_ = std::move(candidate);
    return true;
  }
  if (candidate->epoch != resources_->epoch || candidate->release != resources_->release ||
      candidate->generation != resources_->generation || !Matches(candidate->fingerprint) ||
      candidate->resources.size() != resources_->resources.size()) return false;
  for (size_t index = 0; index < candidate->resources.size(); ++index) {
    const auto& a = candidate->resources[index];
    const auto& b = resources_->resources[index];
    if (a.path != b.path || a.format != b.format || a.sha256 != b.sha256 || a.content != b.content) return false;
  }
  return true;
}

bool PreloadResourceStore::Matches(const std::string& fingerprint) const {
  return resources_ && resources_->fingerprint == fingerprint;
}

}  // namespace nexus_web_helper
