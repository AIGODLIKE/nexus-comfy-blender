#include "common/runtime/preload_resources.h"
#include "common/runtime/resource_manifest.h"
#include "common/contract/control_buffer.h"
#include "common/contract/control_protocol.h"

#include <iostream>
#include <algorithm>

std::string LocalPageMimeTestData();

int RunPreloadResourcesTests() {
  using namespace nexus_web_helper;
  using nexus_web_resource_scheme::Sha256Hex;
  int failures = 0;
  auto expect = [&failures](bool ok, const char* message) {
    if (!ok) { std::cerr << message << '\n'; ++failures; }
  };
  PreloadResources package{42, "0.2.0", 30, std::string(64, 'a'), {}, nullptr};
  const std::string body = "void 0;\n";
  package.resources.push_back({"runtime/preload_resources/test.js", Sha256Hex(body), body});
  const auto mime = LocalPageMimeTestData();
  const PreloadResource data{"runtime/preload_resources/local_page_mime.txt", Sha256Hex(mime), mime, "local-page-mime"};
  package.resources.push_back(data);
  const auto payload = EncodePreloadResources(package);
  auto parsed = ParsePreloadResources(payload, 42, Sha256Hex);
  expect(parsed && parsed->resources[0].content == body, "preload round trip failed");
  expect(parsed && parsed->resources[1].format == "local-page-mime" && parsed->local_page_mime &&
         EncodePreloadResources(*parsed) == payload, "MIME category lost during renderer re-encoding");
  for (const auto& format : {"javascript", "json", ""}) {
    auto bad = package;
    bad.resources[1].format = format;
    expect(!ParsePreloadResources(EncodePreloadResources(bad), 42, Sha256Hex), "invalid category accepted");
  }
  auto missing_data = package;
  missing_data.resources.pop_back();
  expect(!ParsePreloadResources(EncodePreloadResources(missing_data), 42, Sha256Hex), "missing MIME rules accepted");
  auto bad_data = package;
  bad_data.resources[1].content = "invalid MIME data\n";
  bad_data.resources[1].sha256 = Sha256Hex(bad_data.resources[1].content);
  expect(!ParsePreloadResources(EncodePreloadResources(bad_data), 42, Sha256Hex), "malformed MIME rules accepted");
  ControlCommand command;
  expect(ParseControlCommandLine("v2 1 - prepare_preload " + payload, &command) &&
         ParsePreloadResources(command.payload, 42, Sha256Hex), "preload control round trip failed");
  expect(!ParsePreloadResources(payload, 43, Sha256Hex), "old helper epoch accepted");
  expect(!ParsePreloadResources(payload.substr(0, payload.size() - 1), 42, Sha256Hex), "truncated preload accepted");
  expect(!ParsePreloadResources(payload + " unexpected", 42, Sha256Hex), "trailing preload fields accepted");
  expect(!ParsePreloadResources("42 1" + payload.substr(4), 42, Sha256Hex), "unsupported format accepted");
  auto broken = package;
  broken.resources[0].content = "void 1;\n";
  expect(!ParsePreloadResources(EncodePreloadResources(broken), 42, Sha256Hex), "bad digest accepted");
  broken.resources[0].content = std::string("\xc0\xaf\n", 3);
  broken.resources[0].sha256 = Sha256Hex(broken.resources[0].content);
  expect(!ParsePreloadResources(EncodePreloadResources(broken), 42, Sha256Hex), "invalid UTF8 accepted");
  broken = package;
  broken.resources.push_back(broken.resources[0]);
  expect(!ParsePreloadResources(EncodePreloadResources(broken), 42, Sha256Hex), "duplicate resources accepted");
  PreloadResourceStore store;
  expect(!store.Matches(package.fingerprint), "unprepared store matches");
  expect(store.Prepare(payload, 42, Sha256Hex), "prepare failed");
  const auto original = store.resources();
  expect(store.Prepare(payload, 42, Sha256Hex) && store.resources() == original, "repeat allocated a retained copy");
  broken = package;
  broken.fingerprint = std::string(64, 'b');
  expect(!store.Prepare(EncodePreloadResources(broken), 42, Sha256Hex) && store.resources() == original,
         "another identity replaced active resources");
  PreloadResourceStore restarted;
  expect(!restarted.Prepare(payload, 43, Sha256Hex), "restarted helper accepted previous epoch");
  package.epoch = 43;
  expect(restarted.Prepare(EncodePreloadResources(package), 43, Sha256Hex), "retransmission to new helper failed");
  package.resources.clear();
  for (size_t i = 0; i < kMaxPreloadEntries; ++i) {
    std::string content(kMaxPreloadTotalBytes / kMaxPreloadEntries - 1, 'x');
    content += '\n';
    package.resources.push_back({"runtime/preload_resources/resource" + std::to_string(i) + ".js",
                                 Sha256Hex(content), content});
  }
  const auto replaced_bytes = package.resources.back().content.size();
  package.resources.back() = data;
  package.resources.front().content.insert(0, replaced_bytes - data.content.size(), 'x');
  package.resources.front().sha256 = Sha256Hex(package.resources.front().content);
  const auto maximum = EncodePreloadResources(package);
  expect(maximum.size() + 256 < kMaxPreloadControlBytes &&
         ParsePreloadResources(maximum, 43, Sha256Hex), "maximum resource package does not fit");
  ControlLineBuffer buffer;
  const auto now = ControlLineBuffer::Clock::now();
  const auto line = "v2 2 - prepare_preload " + maximum + "\n";
  for (size_t offset = 0; offset < line.size(); offset += 4096) {
    expect(buffer.Append(line.data() + offset, std::min(size_t(4096), line.size() - offset), now),
           "maximum control command rejected while receiving chunks");
  }
  expect(buffer.Drain(now).size() == 1 && !buffer.failed(), "maximum command not published atomically");
  ControlLineBuffer partial;
  partial.Append("v2 2 - prepare_preload ", 22, now);
  expect(partial.Drain(now + std::chrono::seconds(3)).empty() && partial.failed(), "partial command did not expire");
  expect(!partial.Append("suffix\n", 7, now), "expired command suffix became a new command");
  ControlLineBuffer full;
  std::string oversized(ControlLineBuffer::kMaxBytes + 1, 'a');
  expect(!full.Append(oversized.data(), oversized.size(), now), "unbounded input buffer");
  return failures;
}
