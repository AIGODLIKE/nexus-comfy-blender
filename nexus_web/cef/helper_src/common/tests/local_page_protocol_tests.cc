#include "common/contract/control_protocol.h"
#include "common/runtime/local_page_mime.h"
#include "common/runtime/local_page_protocol.h"

#include <cstdint>
#include <atomic>
#include <chrono>
#include <memory>
#include <thread>
#include "common/runtime/resource_read_stream.h"
#include "common/runtime/resource_budget.h"
#include <iostream>
#include <string>

std::string LocalPageMimeTestData() {
  return "local-page-mime 1\nfallback application/octet-stream\n"
         "extensionless-main text/html\nutf8 text/* application/json application/xml image/svg+xml\n"
         "mappings 10\nhtml text/html\nJS text/javascript\nmjs text/javascript\nwoff2 font/woff2\nwasm application/wasm\n"
         "json application/json\nsvg image/svg+xml\npng image/png\ncustom text/x-custom\nxml application/xml\n";
}

namespace {

void Expect(bool condition, const char* message, int* failures) {
  if (!condition) {
    std::cerr << message << '\n';
    ++*failures;
  }
}

void TestCreateSurfaceResourceRoot(int* failures) {
  ControlCommand remote_create;
  Expect(ParseControlCommandLine(
             "v2 7 - create_surface surface.remote "
             "aHR0cHM6Ly9leGFtcGxlLnRlc3Qv macos_xpc channel token "
             "broker - 640 480 2 runtime/default 120 1",
             &remote_create) &&
             remote_create.resource_root_path.empty(),
         "remote create_surface carried a resource root", failures);
  ControlCommand local_create;
  Expect(ParseControlCommandLine(
             "v2 7 - create_surface surface.local "
             "bmV4dXMtd2ViOi8vbG9jYWwtMTExMTExMTExMTExMTExMTExMTExMTExMTExMTEx"
             "MTEuMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIuaW52YWxpZC9pbmRleC5odG1s "
             "macos_xpc channel token broker - 640 480 2 runtime/default 120 0 "
             "L3RtcC9sb2NhbC1yb290",
             &local_create) &&
             local_create.kind == ControlKind::kCreateSurface &&
             local_create.resource_root_path == "/tmp/local-root",
         "trailing resource root decoding changed", failures);
}

void TestLocalPagePaths(int* failures) {
  using namespace nexus_web_resource_scheme;
  std::string relative;
  Expect(DecodeAndValidateLocalPagePath("/assets/app%20file.js", &relative) &&
             relative == "assets/app file.js",
         "valid local-page path decoding changed", failures);
  Expect(DecodeAndValidateLocalPagePath("/assets/%252F.js", &relative) &&
             relative == "assets/%2F.js",
         "local-page path was decoded more than once", failures);
  for (const std::string& path : {
           "", "relative.js", "/", "//app.js", "/assets/", "/./app.js",
           "/assets/../app.js", "/assets/%2e%2e/app.js",
           "/assets/%2Fapp.js", "/assets/%5capp.js", "/assets/%ZZ.js",
           "/assets/%00.js", "/assets\\app.js",
       }) {
    Expect(!DecodeAndValidateLocalPagePath(path, &relative),
           "unsafe local-page path was accepted", failures);
  }
}

void TestLocalPageRanges(int* failures) {
  using namespace nexus_web_resource_scheme;
  std::int64_t start = -1;
  std::int64_t end = -1;
  Expect(ParseSingleByteRange("bytes=2-5", 10, &start, &end) && start == 2 &&
             end == 5,
         "bounded byte range parsing changed", failures);
  Expect(ParseSingleByteRange("bytes=7-", 10, &start, &end) && start == 7 &&
             end == 9,
         "open-ended byte range parsing changed", failures);
  Expect(ParseSingleByteRange("bytes=-3", 10, &start, &end) && start == 7 &&
             end == 9,
         "suffix byte range parsing changed", failures);
  Expect(ParseSingleByteRange("bytes=-30", 10, &start, &end) && start == 0 &&
             end == 9,
         "oversized suffix byte range parsing changed", failures);
  Expect(ParseSingleByteRange("bytes=0-99", 10, &start, &end) && start == 0 &&
             end == 9,
         "byte range end clamping changed", failures);
  for (const std::string& header : {
           "", "items=0-1", "bytes=", "bytes=-0", "bytes=10-",
           "bytes=5-2", "bytes=1-2,4-5", "bytes=+1-2", "bytes=1-x",
       }) {
    Expect(!ParseSingleByteRange(header, 10, &start, &end),
           "invalid byte range was accepted", failures);
  }
  Expect(!ParseSingleByteRange("bytes=0-0", 0, &start, &end),
         "empty-file byte range was accepted", failures);
}

void TestLocalPageMimeAndPolicy(int* failures) {
  using namespace nexus_web_resource_scheme;
  auto rules = ParseLocalPageMimeRules(LocalPageMimeTestData());
  Expect(static_cast<bool>(rules), "valid MIME rules rejected", failures);
  if (!rules) return;
  Expect(MimeForPath(*rules, "assets/app.MJS") == "text/javascript" &&
             MimeForPath(*rules, "assets/font.woff2") == "font/woff2" &&
             MimeForPath(*rules, "assets/module.wasm") == "application/wasm" &&
             MimeForPath(*rules, "assets/unknown") == "application/octet-stream",
         "local-page MIME mapping changed", failures);
  Expect(MimeUsesUtf8Charset(*rules, MimeForPath(*rules, "index.html")) &&
             MimeUsesUtf8Charset(*rules, MimeForPath(*rules, "assets/app.js")) &&
             MimeUsesUtf8Charset(*rules, MimeForPath(*rules, "assets/data.json")) &&
             MimeUsesUtf8Charset(*rules, MimeForPath(*rules, "assets/icon.svg")) &&
             !MimeUsesUtf8Charset(*rules, MimeForPath(*rules, "assets/module.wasm")) &&
             !MimeUsesUtf8Charset(*rules, MimeForPath(*rules, "assets/image.png")),
         "local-page MIME charset mapping changed", failures);
  Expect(MimeForPath(*rules, "index", true) == "text/html" &&
             MimeForPath(*rules, "index.", true) == "text/html" &&
             MimeForPath(*rules, "folder.js/index", false) == "application/octet-stream" &&
             MimeForPath(*rules, "index.unknown", true) == "application/octet-stream" &&
             MimeUsesUtf8Charset(*rules, "text/x-future") &&
             MimeUsesUtf8Charset(*rules, "application/xml"),
         "extensionless document or UTF8 family changed", failures);
  const std::string policy = LocalPageContentSecurityPolicy();
  Expect(policy.find("script-src 'self'") != std::string::npos &&
             policy.find("'wasm-unsafe-eval'") != std::string::npos &&
             policy.find("'unsafe-eval'") == std::string::npos &&
             policy.find("nexus-web://resource") != std::string::npos &&
             policy.find("nexus-web://upload") != std::string::npos &&
             policy.find(" nexus-web: ") == std::string::npos,
         "local-page CSP boundary changed", failures);
}

void TestLocalPageMimeSnapshotAndValidation(int* failures) {
  using namespace nexus_web_resource_scheme;
  auto rules = ParseLocalPageMimeRules(LocalPageMimeTestData());
  LocalPageMimeSnapshot snapshot;
  Expect(!snapshot.Read() && !snapshot.Publish(nullptr), "unprepared MIME snapshot accepted", failures);
  auto factory = std::make_shared<LocalPageMimeSnapshot>();
  const auto existing_factory = factory;
  Expect(factory->Publish(rules) && existing_factory->Read() == rules && factory->Publish(rules),
         "existing factory did not receive immutable rules", failures);
  auto first_handler = existing_factory->Read();
  auto second_handler = existing_factory->Read();
  first_handler.reset();
  factory.reset();
  Expect(second_handler == rules && !existing_factory->Publish(ParseLocalPageMimeRules(LocalPageMimeTestData())),
         "another window revoked or replaced a retained MIME snapshot", failures);
  const std::pair<std::string, std::string> invalid[] = {
      {"local-page-mime 1", "local-page-mime 2"},
      {"mappings 10", "mappings 8"}, {"mappings 10", "mappings 257"},
      {"JS text/javascript", "HTML text/javascript"},
      {"JS text/javascript", "HTML text/html"},
      {"JS text/javascript", "../js text/javascript"},
      {"JS text/javascript", "js text/javascript;charset=utf-8"},
      {"JS text/javascript", "js */javascript"},
      {"utf8 text/*", "utf8 text/* TEXT/*"},
      {"utf8 text/*", "utf8 text/**"},
      {"utf8 text/*", "charset text/*"},
  };
  for (const auto& change : invalid) {
    auto broken = LocalPageMimeTestData();
    broken.replace(broken.find(change.first), change.first.size(), change.second);
    Expect(!ParseLocalPageMimeRules(broken), "invalid MIME data accepted", failures);
  }
  Expect(!ParseLocalPageMimeRules(LocalPageMimeTestData() + "\n") &&
             !ParseLocalPageMimeRules(std::string(32 * 1024 + 1, 'x')),
         "trailing or oversized MIME data accepted", failures);
}

class TestReadFile final : public nexus_web_resource_scheme::ResourceFile {
 public:
  explicit TestReadFile(std::shared_ptr<std::atomic<int>> state, bool fail = false)
      : state_(state), fail_(fail) {}
  ~TestReadFile() override { state_->store(2); }
  bool IsValid() const override { return true; }
  bool Read(void* data, std::size_t maximum, std::size_t* count) override {
    state_->store(1);
    std::this_thread::sleep_for(std::chrono::milliseconds(2));
    *count = fail_ ? 0 : maximum;
    std::fill_n(static_cast<char*>(data), *count, 'x');
    return !fail_;
  }
  bool ReadToStringLimited(std::size_t, std::string*) override { return false; }
  bool WriteAll(const std::string&) override { return false; }
  bool Flush() override { return false; }
  bool SizeMatches(std::int64_t) const override { return true; }
 private:
  std::shared_ptr<std::atomic<int>> state_;
  bool fail_;
};

void TestReadStreams(int* failures) {
  using namespace nexus_web_resource_scheme;
  std::string reason;
  auto state = std::make_shared<std::atomic<int>>(0);
  ResourceReadStream stream;
  char data[101] = {};
  int delivered = 0;
  Expect(stream.Open(std::make_unique<TestReadFile>(state), 100, &reason) &&
             stream.Read(data, sizeof(data), &delivered) && delivered == 100 &&
             data[100] == 0 && state->load() == 2 &&
             !stream.Read(data, sizeof(data), &delivered) && delivered == 0,
         "range length, last-byte cleanup or EOF changed", failures);
  for (int index = 0; index < 4; ++index) {
    Expect(stream.Open(std::make_unique<TestReadFile>(state), 100, &reason),
           "completed reads retained a concurrency reservation", failures);
    stream.Cancel();
  }
  Expect(stream.Open(std::make_unique<TestReadFile>(state, true), 100, &reason) &&
             !stream.Read(data, sizeof(data), &delivered) && delivered < 0 && state->load() == 2,
         "read error was reported as normal EOF", failures);
  state->store(0);
  Expect(stream.Open(std::make_unique<TestReadFile>(state), 200, &reason),
         "race stream failed to open", failures);
  std::thread reader([&]() { stream.Read(data, sizeof(data), &delivered); });
  while (state->load() == 0) std::this_thread::yield();
  stream.Cancel();
  reader.join();
  Expect(state->load() == 2 && !stream.Read(data, sizeof(data), &delivered) && delivered == 0,
         "cancel raced a live read or delivered trailing bytes", failures);
  stream.Cancel();
}

void TestMediaRanges(int* failures) {
  using nexus_web_resource_scheme::SelectMediaByteRange;
  Expect(SelectMediaByteRange("bytes=999999999999999999999999-999999999999999999999998,0-1",
                             false, false, 1000).status == 416 &&
         SelectMediaByteRange("bytes=000999999999999999999999999-999999999999999999999999,0-1",
                             false, false, 1000).status == 200,
         "huge reversed range comparison lost precision", failures);
  struct Case { const char* header; int status; std::int64_t start; std::int64_t length; };
  const Case cases[] = {
      {"", 200, 0, 1000}, {"bytes=100-199", 206, 100, 100},
      {"BYTES=900-", 206, 900, 100}, {"bytes=-50", 206, 950, 50},
      {"bytes=900-999999999999999999999999999", 206, 900, 100},
      {"bytes=-999999999999999999999999999", 206, 0, 1000},
      {"bytes=999999999999999999999999999-", 416, 0, 0},
      {"bytes=1000-", 416, 0, 0}, {"bytes=-0", 416, 0, 0},
      {"bytes=10-1", 416, 0, 0}, {"bytes=1-2,3-4", 200, 0, 1000},
      {"bytes=1-2,", 416, 0, 0}, {"bytes=1-2,bytes=3-4", 416, 0, 0},
      {"pages=1-2", 200, 0, 1000}, {"bytes=x-y", 416, 0, 0},
      {"pages=", 416, 0, 0}, {"pages=   ", 416, 0, 0},
  };
  for (const auto& item : cases) {
    const auto result = SelectMediaByteRange(item.header, false, false, 1000);
    Expect(result.status == item.status &&
               (result.status == 416 || (result.start == item.start && result.length == item.length)),
           "media range response changed", failures);
  }
  Expect(SelectMediaByteRange("", false, false, 1000, true).status == 416 &&
             SelectMediaByteRange("bytes=1-2", true, false, 1000).status == 416 &&
             SelectMediaByteRange("invalid", true, true, 1000).status == 200 &&
             SelectMediaByteRange("bytes=9999-", false, true, 1000).length == 1000 &&
             SelectMediaByteRange("", false, false, 0).length == 0 &&
             SelectMediaByteRange("bytes=0-", false, false, 0).status == 416,
         "media precedence or empty-file response changed", failures);
}

}  // namespace

int RunLocalPageProtocolTests() {
  int failures = 0;
  TestCreateSurfaceResourceRoot(&failures);
  TestLocalPagePaths(&failures);
  TestLocalPageRanges(&failures);
  TestMediaRanges(&failures);
  TestReadStreams(&failures);
  TestLocalPageMimeAndPolicy(&failures);
  TestLocalPageMimeSnapshotAndValidation(&failures);
  return failures;
}
