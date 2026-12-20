#ifndef NEXUS_WEB_HELPER_COMMON_SURFACE_FRAMEWORK_PERMISSION_POLICY_H_
#define NEXUS_WEB_HELPER_COMMON_SURFACE_FRAMEWORK_PERMISSION_POLICY_H_

#include <cstdint>
#include <string>

namespace nexus_web_helper {

// Accepts only nonempty network permission requests from a trusted local page.
// The platform adapter supplies the CEF permission mask, keeping this policy
// independent of each platform's pinned CEF API.
bool ShouldAcceptFrameworkLocalNetworkPermission(
    const std::string& requesting_origin,
    std::uint32_t requested_permissions,
    std::uint32_t allowed_network_permissions);

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_HELPER_COMMON_SURFACE_FRAMEWORK_PERMISSION_POLICY_H_
