#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_BROWSER_STATE_STORE_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_BROWSER_STATE_STORE_H_

#include <functional>
#include <map>
#include <memory>
#include <string>

#include "common/runtime/local_origin_registry.h"
#include "common/runtime/local_page_handler.h"
#include "common/runtime/resource_scheme.h"
#include "include/cef_request_context.h"

struct BrowserStateStoreConfig {
  using CachePath = std::function<CefString(const std::string&)>;
  using EnsureDirectory = std::function<bool(const CefString&)>;

  std::shared_ptr<const nexus_web_resource_scheme::ResourceStore>
      resource_store;
  ResourceRequestResolver* resource_resolver = nullptr;
  CachePath cache_path;
  EnsureDirectory ensure_directory;
  // Shared virtual-localhost bindings and the root-confined file opener used
  // to serve local pages.
  std::shared_ptr<nexus_web_resource_scheme::LocalOriginRegistry>
      local_origin_registry;
  nexus_web_resource_scheme::RootConfinedFileOpener local_page_opener;
};

class BrowserStateStore {
 public:
  explicit BrowserStateStore(BrowserStateStoreConfig config);
  bool PublishLocalPageMime(std::shared_ptr<const nexus_web_resource_scheme::LocalPageMimeRules> rules);

  CefRefPtr<CefRequestContext> RequestContextForBrowserState(
      const std::string& browser_state_key);
  void ReleaseBrowserState(const std::string& browser_state_key);

 private:
  std::shared_ptr<const nexus_web_resource_scheme::ResourceStore>
      resource_store_;
  ResourceRequestResolver* resource_resolver_ = nullptr;
  BrowserStateStoreConfig::CachePath cache_path_;
  BrowserStateStoreConfig::EnsureDirectory ensure_directory_;
  std::shared_ptr<nexus_web_resource_scheme::LocalOriginRegistry>
      local_origin_registry_;
  nexus_web_resource_scheme::RootConfinedFileOpener local_page_opener_;
  const std::shared_ptr<nexus_web_resource_scheme::LocalPageMimeSnapshot> local_page_mime_ =
      std::make_shared<nexus_web_resource_scheme::LocalPageMimeSnapshot>();
  std::map<std::string, CefRefPtr<CefRequestContext>> request_contexts_;
  std::map<std::string, int> request_context_ref_counts_;
};

#endif  // NEXUS_WEB_HELPER_COMMON_RUNTIME_BROWSER_STATE_STORE_H_
