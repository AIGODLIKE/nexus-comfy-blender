#ifndef CEF_TESTS_NEXUS_CEF_PROBE_SURFACE_MACOS_POPUP_COMPOSITOR_H_
#define CEF_TESTS_NEXUS_CEF_PROBE_SURFACE_MACOS_POPUP_COMPOSITOR_H_

#include <memory>

class MacOSPopupCompositor {
 public:
  enum class Layer {
    kView,
    kPopup,
  };

  MacOSPopupCompositor();
  ~MacOSPopupCompositor();
  MacOSPopupCompositor(const MacOSPopupCompositor&) = delete;
  MacOSPopupCompositor& operator=(const MacOSPopupCompositor&) = delete;

  void SetPopupVisible(bool visible);
  void SetPopupRectDip(int x, int y, int width, int height, double scale);
  bool UpdateLayer(Layer layer, void* surface, int width, int height);
  bool ComposeCurrent();

  bool HasViewLayer() const;
  bool HasOutputFrame() const;
  void* OutputSurface() const;
  int OutputWidth() const;
  int OutputHeight() const;

 private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

#endif  // CEF_TESTS_NEXUS_CEF_PROBE_SURFACE_MACOS_POPUP_COMPOSITOR_H_
