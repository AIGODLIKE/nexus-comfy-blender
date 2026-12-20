#ifndef NEXUS_WEB_UI_RUNTIME_RUNTIME_INTERACTIVE_TIMER_RESOLUTION_H_
#define NEXUS_WEB_UI_RUNTIME_RUNTIME_INTERACTIVE_TIMER_RESOLUTION_H_

#include <functional>
#include <string>
#include "common/runtime/low_latency_demands.h"

namespace nexus_web_helper {

class InteractiveTimerResolution {
 public:
  using IsFinished = std::function<bool()>;
  using PostDelayedRelease = std::function<void(unsigned int generation,
                                                int delay_ms)>;

  InteractiveTimerResolution(IsFinished is_finished,
                             PostDelayedRelease post_delayed_release);

  bool Update(const std::string& surface, const std::string& key,
              LatencyPhase phase);
  void ForgetSurface(const std::string& surface);
  void RenewPointer(const std::string& surface);
  void ReleasePointer(const std::string& surface);
  void MaybeRelease(unsigned int generation);
  void Stop();
  bool HasDemand(const std::string& surface, const std::string& key) const {
    return demands_.Contains(surface, key);
  }
  bool active() const { return active_; }
  std::size_t demand_count() const { return demands_.size(); }
  unsigned int begin_count() const { return begin_count_; }
  unsigned int end_count() const { return end_count_; }

 private:
  void Reconcile();
  void Release();

  IsFinished is_finished_;
  PostDelayedRelease post_delayed_release_;
  LowLatencyDemands demands_;
  std::string pointer_owner_;
  double pointer_deadline_ms_ = 0.0;
  bool active_ = false;
  bool release_scheduled_ = false;
  bool stopped_ = false;
  unsigned int generation_ = 0;
  unsigned int begin_count_ = 0;
  unsigned int end_count_ = 0;
};

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_UI_RUNTIME_RUNTIME_INTERACTIVE_TIMER_RESOLUTION_H_
