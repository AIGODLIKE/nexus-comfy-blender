#ifndef NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_MACOS_DISPLAY_LINK_H_
#define NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_MACOS_DISPLAY_LINK_H_

#include <cstdint>
#include <functional>
#include <memory>

class MacOSDisplayLink {
 public:
  using TickCallback = std::function<bool()>;

  MacOSDisplayLink();
  ~MacOSDisplayLink();
  MacOSDisplayLink(const MacOSDisplayLink&) = delete;
  MacOSDisplayLink& operator=(const MacOSDisplayLink&) = delete;

  static std::uint32_t DisplayIdForPixelRect(int left_px,
                                             int top_px,
                                             int right_px,
                                             int bottom_px,
                                             double scale_factor);

  bool Start(std::uint32_t display_id, TickCallback callback);
  void Stop();
  void AcknowledgeTick();

  bool running() const;

 private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

#endif  // NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_MACOS_DISPLAY_LINK_H_
