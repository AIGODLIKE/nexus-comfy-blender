#include "common/surface/framework_local_url.h"
#include "common/surface/framework_permission_policy.h"

#include <cstdint>
#include <iostream>
#include <string>
#include <vector>

namespace {

const std::string kTestLocalOrigin = "local-11111111111111111111111111111111."
                                     "22222222222222222222222222222222.localhost";

void Expect(bool condition, const char* message, int* failures) {
  if (!condition) {
    std::cerr << message << '\n';
    ++*failures;
  }
}

void TestFrameworkLocalOrigin(int* failures) {
  const std::string local_origin = "http://" + kTestLocalOrigin;
  Expect(nexus_web_helper::IsFrameworkLocalOrigin(local_origin),
         "valid framework local origin was rejected", failures);
  Expect(nexus_web_helper::IsFrameworkLocalOrigin(local_origin + "/"),
         "canonical Chromium framework origin was rejected", failures);
  for (const std::string& origin : std::vector<std::string>{
           "https://" + kTestLocalOrigin,
           local_origin + "//",
           local_origin + "/path",
           local_origin + ":80",
           "http://user@" + kTestLocalOrigin,
           "http://example.test",
       }) {
    Expect(!nexus_web_helper::IsFrameworkLocalOrigin(origin),
           "invalid framework local origin was accepted", failures);
  }
}

void TestLocalNetworkPermission(int* failures) {
  const std::string local_origin = "http://" + kTestLocalOrigin;
  constexpr std::uint32_t kLocalNetworkPermission = 1U << 25;
  constexpr std::uint32_t kUnrelatedPermission = 1U << 8;
  Expect(nexus_web_helper::ShouldAcceptFrameworkLocalNetworkPermission(
             local_origin, kLocalNetworkPermission, kLocalNetworkPermission),
         "trusted local-network permission request was rejected", failures);
  Expect(nexus_web_helper::ShouldAcceptFrameworkLocalNetworkPermission(
             local_origin + "/", kLocalNetworkPermission,
             kLocalNetworkPermission),
         "canonical Chromium local-network request was rejected", failures);
  Expect(!nexus_web_helper::ShouldAcceptFrameworkLocalNetworkPermission(
             "https://example.test", kLocalNetworkPermission,
             kLocalNetworkPermission),
         "remote local-network permission request was accepted", failures);
  Expect(!nexus_web_helper::ShouldAcceptFrameworkLocalNetworkPermission(
             local_origin, kUnrelatedPermission, kLocalNetworkPermission),
         "unrelated permission request was accepted", failures);
  Expect(!nexus_web_helper::ShouldAcceptFrameworkLocalNetworkPermission(
             local_origin, kLocalNetworkPermission | kUnrelatedPermission,
             kLocalNetworkPermission),
         "mixed permission request was accepted", failures);
  Expect(!nexus_web_helper::ShouldAcceptFrameworkLocalNetworkPermission(
             local_origin, kLocalNetworkPermission, 0),
         "missing platform permission bit was accepted", failures);

  constexpr std::uint32_t kLocalNetwork = 1U << 26;
  constexpr std::uint32_t kLoopbackNetwork = 1U << 27;
  constexpr std::uint32_t kNetworkPermissions =
      kLocalNetwork | kLoopbackNetwork;
  for (std::uint32_t requested :
       {kLocalNetwork, kLoopbackNetwork, kNetworkPermissions}) {
    Expect(nexus_web_helper::ShouldAcceptFrameworkLocalNetworkPermission(
               local_origin, requested, kNetworkPermissions),
           "trusted split network permission was rejected", failures);
    Expect(!nexus_web_helper::ShouldAcceptFrameworkLocalNetworkPermission(
               "https://example.test", requested, kNetworkPermissions),
           "remote split network permission was accepted", failures);
    Expect(!nexus_web_helper::ShouldAcceptFrameworkLocalNetworkPermission(
               local_origin, requested | kUnrelatedPermission,
               kNetworkPermissions),
           "split network request with unrelated permission was accepted",
           failures);
  }
  Expect(!nexus_web_helper::ShouldAcceptFrameworkLocalNetworkPermission(
             local_origin, 0, kNetworkPermissions),
         "empty permission request was accepted", failures);
  Expect(!nexus_web_helper::ShouldAcceptFrameworkLocalNetworkPermission(
             local_origin, kLocalNetworkPermission, kNetworkPermissions),
         "deprecated permission was accepted by the split network policy",
         failures);
}

}  // namespace

int RunFrameworkPermissionPolicyTests() {
  int failures = 0;
  TestFrameworkLocalOrigin(&failures);
  TestLocalNetworkPermission(&failures);
  return failures;
}
