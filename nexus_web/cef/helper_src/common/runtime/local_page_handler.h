#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_LOCAL_PAGE_HANDLER_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_LOCAL_PAGE_HANDLER_H_

#include <functional>
#include <memory>
#include <string>

#include "common/runtime/local_origin_registry.h"
#include "common/runtime/local_page_mime.h"
#include "common/runtime/resource_store.h"
#include "common/surface/framework_local_url.h"
#include "include/cef_browser.h"
#include "include/cef_frame.h"
#include "include/cef_request.h"
#include "include/cef_resource_request_handler.h"

class ResourceRequestResolver;

namespace nexus_web_resource_scheme {

// Platform-injected opener that opens one regular file under |root_path| with
// full containment enforcement (final filesystem identity, symlink/reparse
// rejection, no string-prefix path checks). Returns null when the file is
// missing, not a regular file, or escapes the root.
using RootConfinedFileOpener = std::function<std::unique_ptr<ResourceFile>(
    const std::string& root_path, const std::string& relative_path)>;

// Creates a resource handler that serves one regular file from a bound local
// origin's normalized root. The handler independently verifies the request,
// surface identity, and final filesystem containment on every request.
CefRefPtr<CefResourceRequestHandler> CreateLocalPageRequestHandler(
    std::shared_ptr<const LocalOriginRegistry> registry,
    std::string browser_state_key,
    ResourceRequestResolver* resolver,
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    RootConfinedFileOpener file_opener,
    std::shared_ptr<const LocalPageMimeRules> mime_rules);

}  // namespace nexus_web_resource_scheme

#endif  // NEXUS_WEB_HELPER_COMMON_RUNTIME_LOCAL_PAGE_HANDLER_H_
