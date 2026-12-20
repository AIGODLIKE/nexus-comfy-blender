#include "common/runtime/resource_identity_registry.h"

#include <utility>

#include "common/surface/framework_local_url.h"

namespace nexus_web_helper {

void ResourceIdentityRegistry::Register(int browser_id,
                                        ResourceSurfaceIdentity identity) {
  std::lock_guard<std::mutex> lock(mutex_);
  identities_[browser_id] = std::move(identity);
}

void ResourceIdentityRegistry::Remove(int browser_id) {
  std::lock_guard<std::mutex> lock(mutex_);
  identities_.erase(browser_id);
}

void ResourceIdentityRegistry::RemoveBySurface(
    const std::string& surface_id) {
  std::lock_guard<std::mutex> lock(mutex_);
  for (auto item = identities_.begin(); item != identities_.end();) {
    if (item->second.surface_id == surface_id) {
      item = identities_.erase(item);
    } else {
      ++item;
    }
  }
}

void ResourceIdentityRegistry::UpdateSurfaceDocument(
    const std::string& surface_id,
    const std::string& session_id,
    const std::string& document_id) {
  std::lock_guard<std::mutex> lock(mutex_);
  for (auto& item : identities_) {
    if (item.second.surface_id != surface_id) {
      continue;
    }
    item.second.session_id = session_id;
    item.second.document_id = document_id;
  }
}

bool ResourceIdentityRegistry::ResolveBrowser(
    CefRefPtr<CefBrowser> browser,
    ResourceSurfaceIdentity* identity) {
  if (!browser || identity == nullptr) {
    return false;
  }
  std::lock_guard<std::mutex> lock(mutex_);
  auto found = identities_.find(browser->GetIdentifier());
  if (found == identities_.end()) {
    return false;
  }
  *identity = found->second;
  return true;
}

bool ResourceIdentityRegistry::Resolve(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    ResourceSurfaceIdentity* identity) {
  if (!browser || !frame || !frame->IsMain() || identity == nullptr) {
    return false;
  }
  const std::string frame_url = frame->GetURL().ToString();
  if (!IsFrameworkLocalUrl(frame_url)) {
    return false;
  }
  ResourceSurfaceIdentity found;
  if (!ResolveBrowser(browser, &found) || found.session_id.empty() ||
      found.document_id.empty()) {
    return false;
  }
  if (!IsSameFrameworkLocalDocument(frame_url, found.frame_url)) {
    return false;
  }
  *identity = std::move(found);
  identity->frame_url = frame_url;
  return true;
}

}  // namespace nexus_web_helper
