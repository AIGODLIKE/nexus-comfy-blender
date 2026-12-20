#include "common/runtime/page_ring_credits.h"
#include "common/contract/control_protocol.h"
#include <iostream>

int RunPageRingTests() {
  using namespace nexus_web_helper;
  int failures=0;
  auto expect=[&](bool value){if(!value){++failures;std::cerr<<"page ring credit contract failed\n";}};
  PageRingCredits credits;
  expect(credits.CanReserve(12) && !credits.CanReserve(13));
  const RingPageIdentity old_native{"reused", "", 1, 1, true};
  expect(old_native.Matches(1, 1, "") && !old_native.Matches(2, 1, ""));
  expect(old_native.Matches(1, 1, "new-context") && !old_native.Matches(1, 2, ""));
  const RingPageIdentity business{"reused", "old-context", 1, 1};
  expect(business.Matches(1, 1, "old-context") && !business.Matches(1, 1, "new-context"));
  for(int i=0;i<12;++i) expect(credits.Admit(std::to_string(i),std::to_string(i)));
  expect(credits.charged()==96 && !credits.Admit("extra","extra"));
  for(std::uint64_t i=1;i<=15;++i) {
    expect(credits.Available("0")); credits.Submit("0",i,0);
  }
  expect(!credits.Available("0") && credits.Available("0",true));
  credits.Submit("0",16,0);
  expect(!credits.Available("0",true) && credits.Available("11"));
  expect(credits.Consume(100).token.empty() && credits.outstanding()==16);
  expect(credits.Expired(4999).empty() && credits.Expired(5000).size()==1);
  credits.Retire("0");
  expect(!credits.CanReserve(1));
  expect(credits.Expired(5000).empty() && !credits.Admit("new","new"));
  expect(credits.Consume(8).token=="0" && credits.outstanding()==8);
  expect(credits.Consume(8).token.empty() && credits.outstanding()==8);
  expect(credits.Consume(16).token=="0" && credits.outstanding()==0);
  expect(credits.CanReserve(1));
  expect(credits.Admit("new","new") && credits.Consume(16).token.empty());
  ControlCommand command;
  expect(ParseControlCommandLine("v2 1 - upstream_consumed 18446744073709551615 2 18446744073709551615 0 4 3",&command));
  expect(command.upstream_receipts.size()==2 && command.upstream_receipts.back().second==3);
  for(const auto* invalid:{"0 1 2 0","1 0","1 17","1 1 0 0","1 1 2 4","1 1 2 0 extra"})
    expect(!ParseControlCommandLine(std::string("v2 1 - upstream_consumed ")+invalid,&command));
  return failures;
}
