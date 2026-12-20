#ifndef NEXUS_WEB_HELPER_BROWSER_DOWNSTREAMS_H_
#define NEXUS_WEB_HELPER_BROWSER_DOWNSTREAMS_H_
#include "common/runtime/page_downstream_queue.h"
#include "common/runtime/page_ring_credits.h"
#include "include/cef_frame.h"
#include <functional>
#include <memory>

namespace nexus_web_helper {
class BrowserDownstreams : public std::enable_shared_from_this<BrowserDownstreams> {
 public:
  using Progress = std::function<std::uint64_t(const RingPageIdentity&, const std::string&)>;
  using Failed = std::function<void(const std::string&, const std::string&, const char*)>;
  BrowserDownstreams(Progress progress, Failed failed) : progress_(std::move(progress)), failed_(std::move(failed)) {}
  bool CanReserve(std::size_t pending) const { return queue_.CanReserve(pending); }
  bool Admit(const std::string& surface, CefRefPtr<CefFrame> frame, const PageDataEnvelope& identity);
  bool Submit(const std::string& surface, CefRefPtr<CefFrame> frame, const PageDataEnvelope& data);
  void Receive(CefRefPtr<CefFrame> frame, CefRefPtr<CefListValue> args);
  void RetireSurface(const std::string& surface);
  void DestroySurface(const std::string& surface);
  void FeedbackConsumed(std::uint64_t sequence);
  void Poll();
  std::size_t charged() const { return queue_.charged(); }
 private:
  void Schedule();
  void Flush();
  void FlushFeedback();
  void Fail(const std::string& token, const char* reason);
  void CollectFrames();
  PageDownstreamQueue queue_;
  std::map<std::string, CefRefPtr<CefFrame>> frames_;
  Progress progress_;
  Failed failed_;
  bool scheduled_ = false;
};
}
#endif
