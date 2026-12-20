#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_SCHEME_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_SCHEME_H_

#include <memory>
#include <string>

#include "include/cef_browser.h"
#include "include/cef_frame.h"
#include "include/cef_request.h"
#include "include/cef_request_context_handler.h"
#include "include/cef_scheme.h"
#include "common/runtime/local_origin_registry.h"
#include "common/runtime/local_page_handler.h"
#include "common/runtime/resource_store.h"

struct ResourceSurfaceIdentity {
  std::string surface_id;
  std::string session_id;
  std::string document_id;
  std::string browser_state_key;
  std::string frame_url;
};

class ResourceRequestResolver {
 public:
  // Resolves the surface registered for a browser before its renderer-owned
  // session/document identity is available. Local-page loading uses this
  // narrower identity only to authorize the bound initial document and its
  // same-document subresources; capability URLs still require the full
  // ResolveResourceRequest identity below.
  virtual bool ResolveBrowserIdentity(CefRefPtr<CefBrowser> browser,
                                      ResourceSurfaceIdentity* identity) = 0;
  virtual bool ResolveResourceRequest(CefRefPtr<CefBrowser> browser,
                                      CefRefPtr<CefFrame> frame,
                                      ResourceSurfaceIdentity* identity) = 0;
  virtual void ReportResourceReject(const std::string& surface_id,
                                    const std::string& reason,
                                    const std::string& token_short_digest) = 0;

 protected:
  virtual ~ResourceRequestResolver() = default;
};

void RegisterNexusWebResourceScheme(CefRawPtr<CefSchemeRegistrar> registrar);

CefRefPtr<CefRequestContextHandler> CreateResourceContextHandler(
    std::shared_ptr<const nexus_web_resource_scheme::ResourceStore> store,
    std::string browser_state_key,
    ResourceRequestResolver* resolver,
    std::shared_ptr<const nexus_web_resource_scheme::LocalOriginRegistry>
        local_origin_registry,
    nexus_web_resource_scheme::RootConfinedFileOpener local_page_opener,
    std::shared_ptr<nexus_web_resource_scheme::LocalPageMimeSnapshot> local_page_mime);

#endif  // NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_SCHEME_H_
