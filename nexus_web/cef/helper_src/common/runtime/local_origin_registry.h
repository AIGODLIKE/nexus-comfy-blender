#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_LOCAL_ORIGIN_REGISTRY_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_LOCAL_ORIGIN_REGISTRY_H_

#include <map>
#include <mutex>
#include <string>

namespace nexus_web_resource_scheme {

// Surface-scoped bindings of virtual-localhost origins to normalized resource
// roots. Multiple surfaces may share one origin only when they point at the
// same root; binding the same origin to a different root is rejected instead of
// silently overriding an in-use mapping. Bindings are created before browser
// creation and removed when the surface closes, create fails, surfaces reset,
// or the helper exits.
class LocalOriginRegistry {
 public:
  // Registers the normalized root for |origin|. Returns false when the origin
  // is already bound to a different root.
  bool BindOrigin(const std::string& origin, const std::string& root_path);

  // Records one surface's initial URL under an already-bound origin. The
  // origin must already be bound (create_surface rejects virtual-localhost URLs
  // without a matching root binding).
  bool BindSurface(const std::string& origin,
                   const std::string& surface_id,
                   const std::string& initial_url);

  // Removes one surface from its origin; the origin binding itself stays until
  // the last surface is gone.
  bool UnbindSurface(const std::string& origin, const std::string& surface_id);

  // Removes a surface from whichever origin owns it (close/cleanup paths that
  // do not know the origin).
  bool UnbindSurfaceAnywhere(const std::string& surface_id);

  // Returns the normalized root for |origin|, or false when not bound.
  bool ResolveRoot(const std::string& origin, std::string* root_path) const;

  // Returns whether |surface_id| is bound under |origin|.
  bool HasSurface(const std::string& origin,
                  const std::string& surface_id) const;

  // Returns whether any surface under |origin| was created with |url| as its
  // initial document (same framework-local document semantics: scheme, host,
  // and path; query and fragment ignored). Used to authorize the initial
  // main-frame request that can arrive before browser identity registration.
  bool HasInitialUrl(const std::string& origin, const std::string& url) const;

  // Removes every binding.
  void Clear();

 private:
  struct OriginBinding {
    std::string root_path;
    std::map<std::string, std::string> surfaces;  // surface_id -> initial_url
  };

  bool HasSurfaceLocked(const OriginBinding& binding,
                        const std::string& surface_id) const;

  mutable std::mutex mutex_;
  std::map<std::string, OriginBinding> bindings_;
};

// Binds one surface's virtual-localhost origin before browser creation. Returns
// false for remote/file URLs that carry a resource root, for local URLs
// without a root, and for same-origin/different-root conflicts.
bool BindSurfaceLocalOrigin(LocalOriginRegistry* registry,
                            const std::string& url,
                            const std::string& surface_id,
                            const std::string& resource_root_path);

}  // namespace nexus_web_resource_scheme

#endif  // NEXUS_WEB_HELPER_COMMON_RUNTIME_LOCAL_ORIGIN_REGISTRY_H_
