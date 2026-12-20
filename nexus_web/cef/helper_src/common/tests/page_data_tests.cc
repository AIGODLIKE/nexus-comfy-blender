#include "common/contract/control_protocol.h"
#include "common/contract/page_data.h"
#include <iostream>
#include <string>

int RunUpstreamTransportTests();
int RunPageUpstreamTests();

int RunPageDataTests() {
  using namespace nexus_web_helper;
  int failures = 0;
  auto expect = [&failures](bool result) {
    if (!result) { ++failures; std::cerr << "page data contract failed\n"; }
  };
  const std::string prefix = "v2 1 surface page_data ";
  const std::string identity = "18446744073709551615 9223372036854775809 9223372036854775810 ZG9j Y3R4 2 5000 ";
  auto parse = [&](const std::string& tail, ControlCommand* command) {
    return ParseControlCommandLine(prefix + identity + tail, command);
  };
  ControlCommand command;
  expect(parse("2 response YQ== host Yg==", &command));
  expect(command.kind == ControlKind::kPageData && command.page_data.helper_epoch == UINT64_MAX &&
         command.page_data.creation_sequence == 9223372036854775809ULL &&
         command.page_data.page_generation == 9223372036854775810ULL &&
         command.page_data.document_id == "doc" && command.page_data.context_token == "ctx" &&
         command.page_data.messages.size() == 2 && command.page_data.messages[1].payload == "Yg==");
  for (const auto* invalid : {"0", "17 host YQ==", "1 eval YQ==", "1 host a\"b", "1 host YQ== extra",
                            "1 host Y=Q=", "2 host YQ==", "-1 host YQ=="})
    expect(!parse(invalid, &command));
  expect(!parse("1 host " + std::string(kPageDataMaxItemBytes + 4, 'A'), &command));
  const std::string large(kPageDataMaxItemBytes, 'A');
  expect(parse("1 host " + large, &command));
  expect(!parse("2 host " + large + " host " + large, &command));
  expect(!ParseControlCommandLine(prefix + "0 1 1 ZG9j Y3R4 1 host YQ==", &command));
  expect(!ParseControlCommandLine(prefix + "1 1 1 ZG9j! Y3R4 1 host YQ==", &command));
  extern int RunPageRingTests();
  extern int RunPageDownstreamTests();
  return failures + RunUpstreamTransportTests() + RunPageUpstreamTests() + RunPageRingTests() + RunPageDownstreamTests();
}
