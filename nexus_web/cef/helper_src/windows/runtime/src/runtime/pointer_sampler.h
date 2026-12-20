#ifndef NEXUS_WEB_UI_RUNTIME_RUNTIME_POINTER_SAMPLER_H_
#define NEXUS_WEB_UI_RUNTIME_RUNTIME_POINTER_SAMPLER_H_

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <cstdint>
#include <functional>
#include <string>

#include "include/cef_browser.h"
#include "include/internal/cef_types.h"
#include "runtime/interactive_timer_resolution.h"

struct ControlCommand;

namespace nexus_web_helper {

enum class SamplePositionStatus {
  kReady,
  kSkipTick,
  kStop,
};

class PointerSampler {
 public:
  using ReadPosition = std::function<SamplePositionStatus(const std::string&,
                                                          CefMouseEvent&,
                                                          int&)>;
  using IsFinished = std::function<bool()>;
  using ArmTickTimer = std::function<bool(unsigned int generation,
                                          std::int64_t interval_us)>;
  using DisarmTickTimer = std::function<void()>;

  PointerSampler(InteractiveTimerResolution& timer_resolution,
                 IsFinished is_finished,
                 ArmTickTimer arm_tick_timer,
                 DisarmTickTimer disarm_tick_timer);

  bool DeferMove(const ControlCommand& command, bool has_screen_geometry);
  void FlushBeforeCommand(const ControlCommand& command);
  void Refresh(const std::string& surface_id,
               CefRefPtr<CefBrowser> browser,
               const CefMouseEvent& event,
               int buttons,
               int key_modifiers,
               int frame_rate);
  void Stop();
  void StopSurface(const std::string& surface_id);
  void Run(unsigned int generation, const ReadPosition& read_position);

 private:
  static std::int64_t SampleIntervalUsForRate(int frame_rate);
  bool DispatchMove(int x, int y);
  void FlushReleaseMove(int x, int y, int key_modifiers);
  bool ArmForCurrentRate(int frame_rate);
  void ResetActiveCapture();
  void StopForPhysicalRelease();
  void ClearReleaseFlush();

  InteractiveTimerResolution& timer_resolution_;
  IsFinished is_finished_;
  ArmTickTimer arm_tick_timer_;
  DisarmTickTimer disarm_tick_timer_;
  std::string surface_id_;
  CefRefPtr<CefBrowser> browser_;
  int last_x_ = 0;
  int last_y_ = 0;
  std::uint32_t last_modifiers_ = 0;
  int pending_host_x_ = 0;
  int pending_host_y_ = 0;
  int key_modifiers_ = 0;
  int buttons_ = 0;
  int frame_rate_ = 120;
  std::int64_t sample_interval_us_ = 8333;
  unsigned int generation_ = 0;
  bool active_ = false;
  bool has_last_move_ = false;
  bool has_pending_host_move_ = false;
  std::string release_flush_surface_id_;
  CefRefPtr<CefBrowser> release_flush_browser_;
  int release_flush_buttons_ = 0;
  int release_flush_last_x_ = 0;
  int release_flush_last_y_ = 0;
  std::uint32_t release_flush_last_modifiers_ = 0;
  bool release_flush_has_last_move_ = false;
};

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_UI_RUNTIME_RUNTIME_POINTER_SAMPLER_H_
