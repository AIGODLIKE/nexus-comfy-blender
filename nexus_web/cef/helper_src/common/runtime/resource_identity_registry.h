#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_IDENTITY_REGISTRY_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_IDENTITY_REGISTRY_H_

#include <map>
#include <mutex>
#include <string>

#include "include/cef_browser.h"
#include "include/cef_frame.h"
#include "common/runtime/resource_scheme.h"

namespace nexus_web_helper {

class ResourceIdentityRegistry {
 public:
  void Register(int browser_id, ResourceSurfaceIdentity identity);
  void Remove(int browser_id);
  void RemoveBySurface(const std::string& surface_id);
  void UpdateSurfaceDocument(const std::string& surface_id,
                             const std::string& session_id,
                             const std::string& document_id);
  bool ResolveBrowser(CefRefPtr<CefBrowser> browser,
                      ResourceSurfaceIdentity* identity);
  bool Resolve(CefRefPtr<CefBrowser> browser,
               CefRefPtr<CefFrame> frame,
               ResourceSurfaceIdentity* identity);

 private:
  std::mutex mutex_;
  std::map<int, ResourceSurfaceIdentity> identities_;
};

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_IDENTITY_REGISTRY_H_
