#ifndef NEXUS_WEB_HELPER_COMMON_SURFACE_WEBUI_PAGE_DELIVERY_H_
#define NEXUS_WEB_HELPER_COMMON_SURFACE_WEBUI_PAGE_DELIVERY_H_
#include <array>
#include <functional>
#include <memory>
#include <map>
#include "common/contract/page_data.h"
#include "include/cef_frame.h"
#include "include/cef_v8.h"

namespace nexus_web_helper {
enum class PageDeliveryResult { kDelivered, kReleased, kFailed };
class PageReceivers : public std::enable_shared_from_this<PageReceivers> {
 public:
  PageReceivers(CefRefPtr<CefV8Context> context, std::shared_ptr<bool> active,
                std::string token, std::function<void()> failed)
      : context_(context), frame_(context->GetFrame()), active_(std::move(active)), token_(std::move(token)), failed_(std::move(failed)) {}
  bool Register(int route, CefRefPtr<CefV8Value> function);
  bool ready() const { return functions_[0] && functions_[1]; }
  void Clear();
  void Reject(std::uint64_t end);
  bool Complete(std::uint64_t end, std::size_t index, bool success);
  PageDeliveryResult Deliver(const PageDataEnvelope& data,
                             const std::function<bool()>& current);
 private:
  struct Batch {
    std::uint32_t mask = 0, expected = 0;
    std::size_t bytes = 0;
    std::int64_t deadline = 0;
    bool delivering = true;
  };
  PageDeliveryResult DeliverOne(const PageDataMessage& message, std::uint64_t end, std::size_t index, const std::function<bool()>& current);
  void Finish(std::uint64_t end, int status);
  CefRefPtr<CefV8Context> context_;
  CefRefPtr<CefFrame> frame_;
  std::shared_ptr<bool> active_;
  std::array<CefRefPtr<CefV8Value>, 2> functions_;
  std::string token_;
  std::function<void()> failed_;
  std::map<std::uint64_t, std::shared_ptr<Batch>> batches_;
  std::uint64_t received_ = 0;
};
void SendPageDataReceipt(CefRefPtr<CefFrame> frame, const std::string& token, std::uint64_t end, int status);
CefRefPtr<CefV8Value> CreatePageReceiverRegistration(const std::shared_ptr<PageReceivers>& receivers);
bool ForwardPageData(CefRefPtr<CefFrame> frame, const std::string& session_id,
                     const PageDataEnvelope& data);
bool PageDataMatches(const PageDataEnvelope& data, std::uint64_t epoch,
                     std::uint64_t creation, std::uint64_t generation,
                     const std::string& document, const std::string& context);
}  // namespace nexus_web_helper
#endif
