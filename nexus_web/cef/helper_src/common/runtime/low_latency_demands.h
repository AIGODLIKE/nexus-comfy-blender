#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_LOW_LATENCY_DEMANDS_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_LOW_LATENCY_DEMANDS_H_
#include <map>
#include <string>
#include <utility>
#include "common/contract/page_message.h"

namespace nexus_web_helper {
// UI-thread-owned leases. Precision expires before operation ownership does.
class LowLatencyDemands {
 public:
  bool Update(const std::string& owner, const std::string& key, LatencyPhase phase, double now);
  bool Contains(const std::string& owner, const std::string& key) const {
    return demands_.count({owner, key}) != 0;
  }
  void ForgetOwner(const std::string& owner);
  void Expire(double now);
  bool WantsPrecision(double now) const;
  int NextDelay(double now) const;
  std::size_t size() const { return demands_.size(); }
  void Clear() { demands_.clear(); }
 private:
  struct Lease { double expires; double precision_until; };
  std::map<std::pair<std::string, std::string>, Lease> demands_;
};
}  // namespace nexus_web_helper
#endif
