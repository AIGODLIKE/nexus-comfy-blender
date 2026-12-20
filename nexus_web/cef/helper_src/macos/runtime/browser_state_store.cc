#include "runtime/browser_state_store.h"

#include <errno.h>
#include <sys/stat.h>

#include <sstream>
#include <utility>
#include <vector>

#include "common/runtime/resource_manifest.h"
#include "runtime/resource_scheme_fs.h"

namespace {

constexpr size_t kBrowserStateDigestHexLength = 32;

bool EnsureDirectoryRecursive(const std::string& path) {
  if (path.empty()) {
    return false;
  }
  std::string current;
  if (path[0] == '/') {
    current = "/";
  }
  std::istringstream stream(path);
  std::string part;
  while (std::getline(stream, part, '/')) {
    if (part.empty()) {
      continue;
    }
    if (!current.empty() && current.back() != '/') {
      current.push_back('/');
    }
    current += part;
    if (::mkdir(current.c_str(), 0700) != 0 && errno != EEXIST) {
      return false;
    }
  }
  return true;
}

std::string JoinPath(const std::string& root,
                     const std::vector<std::string>& parts) {
  std::string path = root;
  for (const std::string& part : parts) {
    if (!path.empty() && path.back() != '/') {
      path.push_back('/');
    }
    path += part;
  }
  return path;
}

std::string BrowserStateCachePath(const std::string& cef_root_dir,
                                  const std::string& browser_state_key) {
  if (cef_root_dir.empty()) {
    return std::string();
  }
  const std::string profile_digest =
      nexus_web_resource_scheme::Sha256Hex(browser_state_key);
  if (profile_digest.empty()) {
    return std::string();
  }
  return JoinPath(
      cef_root_dir,
      {"bs-" + profile_digest.substr(0, kBrowserStateDigestHexLength)});
}

}  // namespace

BrowserStateStoreConfig CreateBrowserStateStoreConfig(
    std::string cef_root_dir,
    std::string resource_cache_dir,
    ResourceRequestResolver* resource_resolver,
    std::shared_ptr<nexus_web_resource_scheme::LocalOriginRegistry>
        local_origin_registry) {
  BrowserStateStoreConfig config;
  config.resource_store = nexus_web_resource_scheme::CreateResourceStore(
      std::move(resource_cache_dir));
  config.resource_resolver = resource_resolver;
  config.local_origin_registry = std::move(local_origin_registry);
  config.local_page_opener =
      nexus_web_resource_scheme::CreateRootConfinedFileOpener();
  config.cache_path =
      [cef_root_dir = std::move(cef_root_dir)](
          const std::string& browser_state_key) {
        return CefString(
            BrowserStateCachePath(cef_root_dir, browser_state_key));
      };
  config.ensure_directory = [](const CefString& cache_path) {
    return EnsureDirectoryRecursive(cache_path.ToString());
  };
  return config;
}
