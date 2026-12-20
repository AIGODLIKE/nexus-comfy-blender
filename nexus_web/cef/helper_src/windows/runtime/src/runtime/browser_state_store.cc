#include "runtime/browser_state_store.h"

#include <utility>
#include <vector>

#include "runtime/resource_scheme_fs.h"
#include "win/hmac.h"
#include "win/path.h"

namespace {

const std::vector<std::uint8_t> kBrowserStatePathKey = {
    'n', 'e', 'x', 'u', 's', '-', 'w', 'e', 'b', '-',
    'b', 'r', 'o', 'w', 's', 'e', 'r', '-', 's', 't', 'a', 't', 'e'};
// Leave headroom for Chromium profile descendants that still use MAX_PATH.
constexpr size_t kBrowserStateDigestHexLength = 32;

std::wstring BrowserStateCachePath(const std::wstring& cef_root_dir,
                                   const std::string& browser_state_key) {
  if (cef_root_dir.empty()) {
    return std::wstring();
  }
  const std::string profile_digest =
      HmacSha256Hex(kBrowserStatePathKey, browser_state_key);
  if (profile_digest.empty()) {
    return std::wstring();
  }
  return JoinWidePath(
      cef_root_dir,
      {"bs-" + profile_digest.substr(0, kBrowserStateDigestHexLength)});
}

}  // namespace

BrowserStateStoreConfig CreateBrowserStateStoreConfig(
    std::wstring cef_root_dir,
    std::wstring resource_cache_dir,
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
    return EnsureDirectoryTree(cache_path.ToWString());
  };
  return config;
}
