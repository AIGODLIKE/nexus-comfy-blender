#ifndef NEXUS_WEB_UI_RUNTIME_BROWSER_STATE_STORE_H_
#define NEXUS_WEB_UI_RUNTIME_BROWSER_STATE_STORE_H_

#include <memory>
#include <string>

#include "common/runtime/browser_state_store.h"
#include "common/runtime/local_origin_registry.h"

BrowserStateStoreConfig CreateBrowserStateStoreConfig(
    std::wstring cef_root_dir,
    std::wstring resource_cache_dir,
    ResourceRequestResolver* resource_resolver,
    std::shared_ptr<nexus_web_resource_scheme::LocalOriginRegistry>
        local_origin_registry);

#endif  // NEXUS_WEB_UI_RUNTIME_BROWSER_STATE_STORE_H_
