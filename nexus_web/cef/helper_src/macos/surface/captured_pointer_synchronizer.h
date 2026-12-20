#ifndef NEXUS_WEB_UI_RUNTIME_MACOS_SURFACE_CAPTURED_POINTER_SYNCHRONIZER_H_
#define NEXUS_WEB_UI_RUNTIME_MACOS_SURFACE_CAPTURED_POINTER_SYNCHRONIZER_H_

#include <string>

#include "include/cef_browser.h"

struct ControlCommand;

class CapturedPointerSynchronizer {
 public:
  explicit CapturedPointerSynchronizer(std::string surface_id);

  bool DeferMove(const ControlCommand& command);
  void FlushBeforeCommand(CefRefPtr<CefBrowser> browser,
                          const ControlCommand& command,
                          int* width,
                          int* height,
                          double* scale_factor);
  void ObserveHandledCommand(const ControlCommand& command);
  bool DispatchAtDisplayTick(CefRefPtr<CefBrowser> browser,
                             int x_dip,
                             int y_dip,
                             int* width,
                             int* height,
                             double* scale_factor);

 private:
  bool DispatchMove(CefRefPtr<CefBrowser> browser,
                    int x_dip,
                    int y_dip,
                    int* width,
                    int* height,
                    double* scale_factor);
  void Stop();

  const std::string surface_id_;
  int buttons_ = 0;
  int modifiers_ = 0;
  int pending_host_x_ = 0;
  int pending_host_y_ = 0;
  int last_x_ = 0;
  int last_y_ = 0;
  int last_buttons_ = 0;
  int last_modifiers_ = 0;
  bool active_ = false;
  bool has_pending_host_move_ = false;
  bool has_last_move_ = false;
};

#endif  // NEXUS_WEB_UI_RUNTIME_MACOS_SURFACE_CAPTURED_POINTER_SYNCHRONIZER_H_
