#ifndef NEXUS_WEB_HELPER_COMMON_SURFACE_WEBUI_UPSTREAM_H_
#define NEXUS_WEB_HELPER_COMMON_SURFACE_WEBUI_UPSTREAM_H_
#include <map>
#include <memory>
#include "common/runtime/page_upstream_queue.h"
#include "include/cef_v8.h"
#include "include/cef_process_message.h"

namespace nexus_web_helper {
bool ReadUpstreamPositions(CefRefPtr<CefListValue> args, std::size_t offset,
                            std::array<UpstreamPosition, 2>* positions);
bool ReadPageUpstreamBatch(CefRefPtr<CefListValue> args, PageUpstreamBatch* batch);
void SendUpstreamProgress(CefRefPtr<CefFrame> frame, const std::string& token,
                          const std::array<UpstreamPosition, 2>& positions, std::size_t capacity);
std::int64_t UpstreamNow();

class RendererUpstreams : public std::enable_shared_from_this<RendererUpstreams> {
 public:
  explicit RendererUpstreams(std::function<void(const std::string&, const char*)> failed) : failed_(std::move(failed)) {}
  bool Add(const std::string& token, CefRefPtr<CefV8Context> context, std::shared_ptr<bool> active);
  CefRefPtr<CefV8Value> Binding(const std::string& token);
  CefRefPtr<CefV8Value> Registration(const std::string& token);
  bool Post(const std::string& token, const CefV8ValueList& args, CefString& exception);
  bool Register(const std::string& token, CefRefPtr<CefV8Value> function);
  void Progress(CefRefPtr<CefListValue> args);
  void Retire(const std::string& token);
  void ForgetBrowser(CefRefPtr<CefBrowser> browser);
 private:
  struct Page {
    CefRefPtr<CefV8Context> context;
    CefRefPtr<CefFrame> frame;
    CefRefPtr<CefBrowser> browser;
    CefRefPtr<CefV8Value> progress;
    std::shared_ptr<bool> active;
    PageUpstreamCredits credits;
    std::int64_t created = 0;
    bool retired = false;
  };
  void Notify(const std::string& token);
  void ScheduleDeadline();
  void CheckDeadline();
  std::map<std::string, Page> pages_;
  std::function<void(const std::string&, const char*)> failed_;
  bool deadline_scheduled_ = false;
};
}  // namespace nexus_web_helper
#endif
