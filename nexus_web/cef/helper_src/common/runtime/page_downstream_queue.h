#ifndef NEXUS_WEB_HELPER_PAGE_DOWNSTREAM_QUEUE_H_
#define NEXUS_WEB_HELPER_PAGE_DOWNSTREAM_QUEUE_H_
#include <deque>
#include <map>
#include "common/contract/page_data.h"

namespace nexus_web_helper {
class PageDownstreamQueue {
 public:
  struct Flight {
    PageDataEnvelope data;
    std::uint64_t begin = 0;
    bool sent = false;
    bool consumed = false;
    int status = 0;
  };
  struct Page {
    std::string surface;
    PageDataEnvelope identity;
    std::deque<Flight> flights;
    bool active = true;
    int terminal = 0, published_terminal = 0;
    std::uint64_t submitted = 0, consumed = 0, dispatched = 0;
    std::uint64_t published = 0, feedback_sequence = 0;
  };
  bool CanReserve(std::size_t pending) const;
  bool Admit(const std::string& surface, const PageDataEnvelope& identity);
  bool Submit(const std::string& surface, const PageDataEnvelope& data, std::int64_t now);
  std::string Next() const;
  const PageDataEnvelope* Pending(const std::string& token) const;
  void Sent(const std::string& token);
  bool Consume(const std::string& token, std::uint64_t end, int status);
  void RetireSurface(const std::string& surface);
  void DestroySurface(const std::string& surface);
  void Retire(const std::string& token);
  void FeedbackPublished(const std::string& token, std::uint64_t sequence);
  void FeedbackConsumed(std::uint64_t sequence);
  std::vector<std::string> Expired(std::int64_t now) const;
  std::size_t charged() const;
  const std::map<std::string, Page>& pages() const { return pages_; }
 private:
  static void Advance(Page& page);
  void Collect();
  std::map<std::string, Page> pages_;
  std::string last_;
};
}
#endif
