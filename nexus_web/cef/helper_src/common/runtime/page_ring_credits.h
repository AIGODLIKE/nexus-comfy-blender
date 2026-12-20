#ifndef NEXUS_WEB_HELPER_PAGE_RING_CREDITS_H_
#define NEXUS_WEB_HELPER_PAGE_RING_CREDITS_H_
#include <cstdint>
#include <deque>
#include <map>
#include <string>
#include <vector>

namespace nexus_web_helper {
struct RingPageIdentity {
  std::string surface, token;
  std::uint64_t creation_sequence=0, page_generation=0;
  bool native_event=false;
  bool Matches(std::uint64_t creation, std::uint64_t generation, const std::string& context) const {
    return creation_sequence==creation && page_generation==generation && (native_event || token==context);
  }
};
class PageRingCredits {
 public:
  bool CanReserve(std::size_t pending) const;
  bool Admit(const std::string& surface, const std::string& token, std::uint64_t creation_sequence=0, std::uint64_t page_generation=0);
  void Retire(const std::string& token);
  bool Available(const std::string& token, bool finish=false) const;
  void Submit(const std::string& token, std::uint64_t sequence, std::int64_t now);
  RingPageIdentity Consume(std::uint64_t sequence);
  std::vector<RingPageIdentity> Expired(std::int64_t now) const;
  std::size_t charged() const;
  std::size_t outstanding() const;
 private:
  struct Flight { std::uint64_t sequence; std::int64_t at; };
  struct Page { std::string surface; bool active=true; std::size_t capacity=4; std::deque<Flight> flights; std::uint64_t creation_sequence=0, page_generation=0; };
  std::map<std::string,Page> pages_;
};
}
#endif
