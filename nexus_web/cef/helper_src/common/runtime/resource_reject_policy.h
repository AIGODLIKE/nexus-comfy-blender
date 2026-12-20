#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_REJECT_POLICY_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_REJECT_POLICY_H_

#include <map>
#include <string>

namespace nexus_web_helper {

struct ResourceRejectAction {
  bool flush_now = false;
  bool schedule_flush = false;
  int delay_ms = 0;
};

struct ResourceRejectBatch {
  int count = 0;
  std::string token_short_digest;
};

class ResourceRejectPolicy {
 public:
  ResourceRejectAction Report(const std::string& surface_id,
                              const std::string& reason,
                              const std::string& token_short_digest,
                              double now_ms);
  bool Flush(const std::string& surface_id,
             const std::string& reason,
             double now_ms,
             ResourceRejectBatch* batch);
  void ClearSurface(const std::string& surface_id);
  void Clear();

 private:
  std::map<std::string, double> last_flush_ms_;
  std::map<std::string, int> counts_;
  std::map<std::string, bool> flush_scheduled_;
  std::map<std::string, std::string> last_token_;
};

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_REJECT_POLICY_H_
