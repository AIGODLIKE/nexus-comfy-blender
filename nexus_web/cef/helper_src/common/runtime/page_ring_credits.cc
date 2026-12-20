#include "common/runtime/page_ring_credits.h"
#include <algorithm>
namespace nexus_web_helper {
bool PageRingCredits::CanReserve(std::size_t pending) const {
  std::size_t active = 0;
  for (const auto& item : pages_) if (item.second.active) ++active;
  return pending <= 12 - active && charged() + pending * 4 <= 96;
}
std::size_t PageRingCredits::charged() const {
  std::size_t count=0;
  for (const auto& item:pages_) count+=item.second.active?item.second.capacity:item.second.flights.size();
  return count;
}
std::size_t PageRingCredits::outstanding() const {
  std::size_t count=0;
  for (const auto& item:pages_) count+=item.second.flights.size();
  return count;
}
bool PageRingCredits::Admit(const std::string& surface,const std::string& token,std::uint64_t creation_sequence,std::uint64_t page_generation) {
  if (token.empty() || pages_.count(token)) return false;
  std::size_t active=0;
  for (const auto& item:pages_) if(item.second.active) ++active;
  const auto used=charged();
  if(active>=12 || used>92) return false;
  const auto reserve=(11-active)*4;
  const auto spare=96-used;
  const auto capacity=std::min<std::size_t>(16,spare>reserve?spare-reserve:4);
  pages_.emplace(token,Page{surface,true,capacity,{},creation_sequence,page_generation});
  return true;
}
void PageRingCredits::Retire(const std::string& token) {
  const auto found=pages_.find(token);
  if(found==pages_.end()) return;
  found->second.active=false;
  if(found->second.flights.empty()) pages_.erase(found);
}
bool PageRingCredits::Available(const std::string& token, bool finish) const {
  const auto found=pages_.find(token);
  return found!=pages_.end() && found->second.active && found->second.flights.size()<found->second.capacity-(finish?0:1);
}
void PageRingCredits::Submit(const std::string& token,std::uint64_t sequence,std::int64_t now) {
  pages_.at(token).flights.push_back({sequence,now});
}
RingPageIdentity PageRingCredits::Consume(std::uint64_t sequence) {
  for(auto page=pages_.begin();page!=pages_.end();++page) {
    auto& flights=page->second.flights;
    const auto found=std::find_if(flights.begin(),flights.end(),[sequence](const Flight& f){return f.sequence==sequence;});
    if(found==flights.end()) continue;
    RingPageIdentity identity{page->second.surface,page->first,page->second.creation_sequence,page->second.page_generation};
    flights.erase(flights.begin(),std::next(found));
    if(!page->second.active && flights.empty()) pages_.erase(page);
    return identity;
  }
  return {};
}
std::vector<RingPageIdentity> PageRingCredits::Expired(std::int64_t now) const {
  std::vector<RingPageIdentity> result;
  for(const auto& item:pages_) {
    const auto& page=item.second;
    if(page.active && !page.flights.empty() && now-page.flights.front().at>=5000)
      result.push_back({page.surface,item.first,page.creation_sequence,page.page_generation});
  }
  return result;
}
}
