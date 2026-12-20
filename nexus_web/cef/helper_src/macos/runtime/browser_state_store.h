#ifndef CEF_TESTS_NEXUS_CEF_PROBE_RUNTIME_BROWSER_STATE_STORE_H_
#define CEF_TESTS_NEXUS_CEF_PROBE_RUNTIME_BROWSER_STATE_STORE_H_

#include <memory>
#include <string>

#include "common/runtime/browser_state_store.h"
#include "common/runtime/local_origin_registry.h"

BrowserStateStoreConfig CreateBrowserStateStoreConfig(
    std::string cef_root_dir,
    std::string resource_cache_dir,
    ResourceRequestResolver* resource_resolver,
    std::shared_ptr<nexus_web_resource_scheme::LocalOriginRegistry>
        local_origin_registry);

#endif  // CEF_TESTS_NEXUS_CEF_PROBE_RUNTIME_BROWSER_STATE_STORE_H_
