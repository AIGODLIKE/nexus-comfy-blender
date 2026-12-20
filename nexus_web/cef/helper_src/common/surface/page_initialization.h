#ifndef NEXUS_WEB_HELPER_COMMON_SURFACE_PAGE_INITIALIZATION_H_
#define NEXUS_WEB_HELPER_COMMON_SURFACE_PAGE_INITIALIZATION_H_

#include <cstdint>
#include <string>

#include "common/contract/page_faults.h"

namespace nexus_web_helper {

inline constexpr int kPageInitializationDeadlineMs = 5000;

// Browser-UI-thread ownership. A reservation exists even before the renderer
// creates a context, so a missing context/result has a retained failure.
class PageInitialization {
 public:
  bool Begin(PageFaultStore& faults, const std::string& surface, std::uint64_t surface_sequence);
  bool Bind(const std::string& document, const std::string& token);
  enum class Completion { ignored, publish, failed };
  Completion Complete(const std::string& document, const std::string& token,
                      bool deferred = false, const std::string& failure = {});
  bool Matches(const std::string& document, const std::string& token) const;
  bool Expire(std::uint64_t generation, bool deferred = false);
  void Fail(const std::string& reason);
  void Reset();
  bool ready() const { return ready_; }
  bool active() const { return active_; }
  bool deferred_pending() const { return ready_ && !deferred_complete_; }
  const std::string& deferred_failure() const { return deferred_failure_; }
  std::uint64_t generation() const { return generation_; }

 private:
  PageFaultStore* faults_ = nullptr;
  std::string surface_;
  std::string document_;
  std::string token_;
  std::uint64_t generation_ = 0;
  bool active_ = false;
  bool ready_ = false;
  bool deferred_complete_ = false;
  std::string deferred_failure_;
};

}  // namespace nexus_web_helper
#endif
