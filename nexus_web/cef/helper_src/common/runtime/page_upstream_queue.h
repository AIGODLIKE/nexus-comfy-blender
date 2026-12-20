#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_PAGE_UPSTREAM_QUEUE_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_PAGE_UPSTREAM_QUEUE_H_
#include <functional>
#include <map>
#include "common/contract/page_upstream.h"

namespace nexus_web_helper {
enum class UpstreamWrite { kAccepted, kBlocked, kFailed };
enum class UpstreamReceive { kAccepted, kExpired, kInvalid };
class PageUpstreamQueue {
 public:
  using Progress = std::function<void(const std::string&, const std::array<UpstreamPosition, 2>&, std::size_t)>;
  using Write = std::function<UpstreamWrite(const std::string&, const PageUpstreamMessage&)>;
  using Failed = std::function<void(const std::string&, const char*)>;
  explicit PageUpstreamQueue(Progress progress) : progress_(std::move(progress)) {}
  bool Admit(const std::string& surface, const std::string& token);
  bool CanReserve(std::size_t pending) const;
  bool CancelAdmission(const std::string& token);
  UpstreamReceive Receive(PageUpstreamBatch batch, std::int64_t now);
  void Retire(const std::string& token);
  bool Seal(const std::string& token, const std::array<UpstreamPosition, 2>& submitted);
  void ForgetSurface(const std::string& surface);
  void DestroySurface(const std::string& surface);
  void Flush(std::int64_t now, const Write& write, const Failed& failed);
  bool HasPending() const;
  std::size_t charged_items() const;
  std::size_t queued_items() const;
  std::size_t inbox_items() const;
  std::size_t pages() const { return pages_.size(); }
  bool Contains(const std::string& token) const { return pages_.count(token) != 0; }
 private:
  struct Item { PageUpstreamMessage message; std::int64_t at; };
  struct Incoming { PageUpstreamBatch batch; std::int64_t at; };
  struct Page {
    std::string surface;
    bool active = true;
    bool sealed = false;
    std::size_t capacity = kUpstreamPageBase;
    std::array<UpstreamPosition, 2> received{}, consumed{}, submitted{};
    std::array<std::deque<Incoming>, 2> inbox;
    std::deque<Item> ordered;
    std::map<std::string, Item> latest;
  };
  bool MoveBatch(Page& page, const Incoming& incoming);
  bool ConsumeInbox(Page& page, std::int64_t now);
  static bool Expired(const Page& page, std::int64_t now);
  void Report(const std::string& token, const Page& page);
  void CollectRetired();
  std::size_t QueueCharge(const Page& page) const;
  std::map<std::string, Page> pages_;
  Progress progress_;
  std::string last_page_;
};
}  // namespace nexus_web_helper
#endif
