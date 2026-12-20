#ifndef NEXUS_WEB_HELPER_COMMON_SURFACE_BROWSER_UPSTREAMS_H_
#define NEXUS_WEB_HELPER_COMMON_SURFACE_BROWSER_UPSTREAMS_H_
#include "common/surface/webui_upstream.h"

namespace nexus_web_helper {
class BrowserUpstreams : public std::enable_shared_from_this<BrowserUpstreams> {
 public:
  using Write = std::function<UpstreamWrite(const std::string&, CefRefPtr<CefFrame>, const PageUpstreamMessage&)>;
  using Failed = std::function<void(const std::string&, const std::string&, const char*)>;
  BrowserUpstreams(Write write, Failed failed);
  bool Admit(const std::string& surface, const std::string& token, CefRefPtr<CefFrame> frame);
  void CancelAdmission(const std::string& token);
  bool Receive(CefRefPtr<CefFrame> frame, CefRefPtr<CefListValue> args);
  bool Seal(CefRefPtr<CefFrame> frame, CefRefPtr<CefListValue> args);
  void RetireSurface(const std::string& surface);
  void DestroySurface(const std::string& surface);
  void Schedule();
  const PageUpstreamQueue& queue() const { return queue_; }
 private:
  struct Endpoint {
    std::string surface;
    CefRefPtr<CefFrame> frame;
    std::array<UpstreamPosition, 2> positions{};
    std::size_t capacity = 0;
    bool feedback_pending = false;
  };
  void Progress(const std::string& token, const std::array<UpstreamPosition, 2>& positions, std::size_t capacity);
  void Flush();
  std::map<std::string, Endpoint> endpoints_;
  PageUpstreamQueue queue_;
  Write write_;
  Failed failed_;
  bool scheduled_ = false;
};
}  // namespace nexus_web_helper
#endif
