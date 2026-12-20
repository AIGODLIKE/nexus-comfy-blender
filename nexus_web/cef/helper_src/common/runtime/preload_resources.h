#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_PRELOAD_RESOURCES_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_PRELOAD_RESOURCES_H_

#include <cstdint>
#include <memory>
#include <string>
#include <vector>
#include "common/runtime/local_page_mime.h"

namespace nexus_web_helper {

inline constexpr size_t kMaxPreloadControlBytes = 768 * 1024;
inline constexpr size_t kMaxPreloadTotalBytes = 512 * 1024;
inline constexpr size_t kMaxPreloadResourceBytes = 256 * 1024;
inline constexpr size_t kMaxPreloadEntries = 32;
inline constexpr size_t kPreloadFormatVersion = 3;

struct PreloadResource {
  std::string path;
  std::string sha256;
  std::string content;
  std::string format = "javascript";
};

struct PreloadResources {
  std::uint64_t epoch = 0;
  std::string release;
  std::uint64_t generation = 0;
  std::string fingerprint;
  std::vector<PreloadResource> resources;
  std::shared_ptr<const nexus_web_resource_scheme::LocalPageMimeRules> local_page_mime;
};

using PreloadDigest = std::string (*)(const std::string&);
std::string EncodePreloadResources(const PreloadResources& resources);

// Parses only a complete bounded command; never publishes partial content.
std::shared_ptr<const PreloadResources> ParsePreloadResources(
    const std::string& payload, std::uint64_t epoch, PreloadDigest digest);

class PreloadResourceStore {
 public:
  bool Prepare(const std::string& payload, std::uint64_t epoch,
               PreloadDigest digest);
  bool Matches(const std::string& fingerprint) const;
  std::shared_ptr<const PreloadResources> resources() const { return resources_; }

 private:
  std::shared_ptr<const PreloadResources> resources_;
};

}  // namespace nexus_web_helper
#endif
