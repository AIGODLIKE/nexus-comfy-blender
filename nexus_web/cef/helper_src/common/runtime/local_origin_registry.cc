#include "common/runtime/local_origin_registry.h"

#include <utility>

#include "common/surface/framework_local_url.h"

namespace nexus_web_resource_scheme {

bool BindSurfaceLocalOrigin(LocalOriginRegistry* registry,
                            const std::string& url,
                            const std::string& surface_id,
                            const std::string& resource_root_path) {
  if (registry == nullptr) {
    return false;
  }
  std::string origin;
  std::string path;
  if (!nexus_web_helper::ParseLocalPageUrl(url, &origin, &path)) {
    // Not a virtual-localhost page URL: no binding needed, and a resource root
    // must not ride along on remote/file surfaces.
    return resource_root_path.empty();
  }
  if (resource_root_path.empty()) {
    return false;
  }
  if (!registry->BindOrigin(origin, resource_root_path)) {
    return false;
  }
  return registry->BindSurface(origin, surface_id, url);
}

bool LocalOriginRegistry::BindOrigin(const std::string& origin,
                                     const std::string& root_path) {
  std::lock_guard<std::mutex> lock(mutex_);
  auto found = bindings_.find(origin);
  if (found != bindings_.end()) {
    return found->second.root_path == root_path;
  }
  OriginBinding binding;
  binding.root_path = root_path;
  bindings_.emplace(origin, std::move(binding));
  return true;
}

bool LocalOriginRegistry::BindSurface(const std::string& origin,
                                      const std::string& surface_id,
                                      const std::string& initial_url) {
  if (origin.empty() || surface_id.empty() || initial_url.empty()) {
    return false;
  }
  std::lock_guard<std::mutex> lock(mutex_);
  auto found = bindings_.find(origin);
  if (found == bindings_.end()) {
    return false;
  }
  found->second.surfaces[surface_id] = initial_url;
  return true;
}

bool LocalOriginRegistry::UnbindSurface(const std::string& origin,
                                        const std::string& surface_id) {
  std::lock_guard<std::mutex> lock(mutex_);
  auto found = bindings_.find(origin);
  if (found == bindings_.end()) {
    return false;
  }
  found->second.surfaces.erase(surface_id);
  if (found->second.surfaces.empty()) {
    bindings_.erase(found);
  }
  return true;
}

bool LocalOriginRegistry::UnbindSurfaceAnywhere(
    const std::string& surface_id) {
  std::lock_guard<std::mutex> lock(mutex_);
  for (auto item = bindings_.begin(); item != bindings_.end();) {
    item->second.surfaces.erase(surface_id);
    if (item->second.surfaces.empty()) {
      item = bindings_.erase(item);
    } else {
      ++item;
    }
  }
  return true;
}

bool LocalOriginRegistry::ResolveRoot(const std::string& origin,
                                      std::string* root_path) const {
  if (root_path == nullptr) {
    return false;
  }
  std::lock_guard<std::mutex> lock(mutex_);
  auto found = bindings_.find(origin);
  if (found == bindings_.end()) {
    return false;
  }
  *root_path = found->second.root_path;
  return true;
}

bool LocalOriginRegistry::HasSurface(const std::string& origin,
                                     const std::string& surface_id) const {
  std::lock_guard<std::mutex> lock(mutex_);
  auto found = bindings_.find(origin);
  return found != bindings_.end() &&
         HasSurfaceLocked(found->second, surface_id);
}

bool LocalOriginRegistry::HasInitialUrl(const std::string& origin,
                                        const std::string& url) const {
  std::lock_guard<std::mutex> lock(mutex_);
  auto found = bindings_.find(origin);
  if (found == bindings_.end()) {
    return false;
  }
  for (const auto& entry : found->second.surfaces) {
    if (nexus_web_helper::IsSameFrameworkLocalDocument(entry.second, url)) {
      return true;
    }
  }
  return false;
}

void LocalOriginRegistry::Clear() {
  std::lock_guard<std::mutex> lock(mutex_);
  bindings_.clear();
}

bool LocalOriginRegistry::HasSurfaceLocked(
    const OriginBinding& binding,
    const std::string& surface_id) const {
  return binding.surfaces.find(surface_id) != binding.surfaces.end();
}

}  // namespace nexus_web_resource_scheme
