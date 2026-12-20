#include "common/surface/framework_permission_policy.h"

#include "common/surface/framework_local_url.h"

namespace nexus_web_helper {

bool ShouldAcceptFrameworkLocalNetworkPermission(
    const std::string& requesting_origin,
    std::uint32_t requested_permissions,
    std::uint32_t allowed_network_permissions) {
  return requested_permissions != 0 &&
         (requested_permissions & ~allowed_network_permissions) == 0 &&
         IsFrameworkLocalOrigin(requesting_origin);
}

}  // namespace nexus_web_helper
