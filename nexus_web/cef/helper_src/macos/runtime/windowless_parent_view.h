#ifndef NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_WINDOWLESS_PARENT_VIEW_H_
#define NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_WINDOWLESS_PARENT_VIEW_H_

#include "include/internal/cef_mac.h"

#include <functional>
#include <memory>
#include <string>
#include <vector>

struct NativeSelectMenuOption {
  std::string label;
  bool disabled = false;
  bool selected = false;
};

struct NativeSelectMenuRequest {
  int anchor_x_dip = 0;
  int anchor_y_dip = 0;
  int anchor_width_dip = 0;
  int anchor_height_dip = 0;
  int selected_index = -1;
  std::vector<NativeSelectMenuOption> options;
};

enum class NativeSelectMenuOpen { kOpened, kClosing, kFailed };
enum class NativeSelectMenuOutcome { kSelected, kDismissed, kCancelled, kFailed };
struct NativeSelectMenuResult {
  NativeSelectMenuOutcome outcome = NativeSelectMenuOutcome::kDismissed;
  int selected_index = -1;
};
using NativeSelectMenuCallback = std::function<void(const NativeSelectMenuResult&)>;

class WindowlessParentView {
 public:
  WindowlessParentView(int width_px, int height_px, double scale_factor);
  ~WindowlessParentView();
  WindowlessParentView(const WindowlessParentView&) = delete;
  WindowlessParentView& operator=(const WindowlessParentView&) = delete;

  CefWindowHandle Handle() const;
  bool CurrentPointerLocation(int viewport_width, int viewport_height,
                              int* x_dip, int* y_dip) const;
  void UpdateScreenBounds(int left_px,
                          int top_px,
                          int right_px,
                          int bottom_px,
                          double scale_factor);
  NativeSelectMenuOpen ShowNativeSelectMenu(const NativeSelectMenuRequest& request,
                            NativeSelectMenuCallback callback);
  void CancelNativeSelectMenu();

 private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

#endif  // NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_WINDOWLESS_PARENT_VIEW_H_
