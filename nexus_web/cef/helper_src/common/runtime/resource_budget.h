#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_BUDGET_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_BUDGET_H_

#include <cstdint>
#include <string>

namespace nexus_web_resource_scheme {

bool TryAcquireReadBudget(std::int64_t byte_length, std::string* reason);
void CommitReadBudgetDelivered(std::int64_t byte_count);
void ReleaseReadBudgetReservation(std::int64_t byte_length,
                                  std::int64_t delivered_bytes);
bool TryAcquireUploadBudget(std::string* reason);
void ReleaseUploadBudgetReservation();

}  // namespace nexus_web_resource_scheme

#endif  // NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_BUDGET_H_
