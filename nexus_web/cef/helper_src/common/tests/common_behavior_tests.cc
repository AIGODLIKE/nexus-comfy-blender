#include "common/contract/base64.h"
#include "common/contract/browser_state_key.h"
#include "common/contract/control_protocol.h"
#include "common/contract/event_payload.h"
#include "common/contract/standard_output_encoding.h"
#include "common/contract/upstream_event_ring.h"
#include "common/runtime/local_origin_registry.h"
#include "common/runtime/resource_budget.h"
#include "common/runtime/resource_reject_policy.h"
#include "common/runtime/resource_store.h"
#include "common/runtime/webui_event_queue.h"
#include "common/surface/framework_local_url.h"
#include "common/surface/webui_context.h"
#include "common/tests/pointer_coordinates_tests.h"
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <memory>
#include <string>
#include <vector>

int RunPreloadResourcesTests();
int RunPageFaultTests();
int RunPageDataTests();
int RunLocalPageProtocolTests();
int RunFrameworkPermissionPolicyTests();
namespace {

int g_failures = 0;
int g_fence_calls = 0;

void Expect(bool condition, const char* message) {
  if (!condition) {
    std::cerr << message << '\n';
    ++g_failures;
  }
}

template <typename T>
void Store(std::vector<std::uint8_t>* buffer, std::size_t offset, T value) {
  std::memcpy(buffer->data() + offset, &value, sizeof(T));
}

template <typename T>
T Load(const std::vector<std::uint8_t>& buffer, std::size_t offset) {
  T value{};
  std::memcpy(&value, buffer.data() + offset, sizeof(T));
  return value;
}

void Fence() {
  ++g_fence_calls;
}

void TestBrowserStateKey() {
  for (const std::string& valid : {
           "runtime/default",
           " runtime / default ",
           "runtime/@default",
           "runtime/.default_",
       }) {
    Expect(nexus_web_helper::IsValidBrowserStateKey(valid),
           "valid browser state key was rejected");
  }
  for (const std::string& invalid : {
           "",
           "/runtime",
           "runtime/",
           "runtime//default",
           "runtime/   /default",
           "runtime/._@_./default",
       }) {
    Expect(!nexus_web_helper::IsValidBrowserStateKey(invalid),
           "invalid browser state key was accepted");
  }
}

class FakeEventWriter final : public nexus_web_helper::WebUIEventWriter {
 public:
  bool AppendWebUIEvent(const std::string& surface_id,
                        const std::string& kind,
                        const std::string& encoded_payload) override {
    (void)surface_id;
    (void)kind;
    last_backpressure = !accept && !permanent_failure;
    if (accept) {
      written_payloads.push_back(encoded_payload);
    }
    return accept;
  }

  bool AppendBridgeEvent(const std::string& surface_id,
                         const std::string& encoded_payload) override {
    return AppendWebUIEvent(surface_id, "ime_viewport_rect", encoded_payload);
  }

  bool LastAppendBlockedByBackpressure() const override {
    return last_backpressure;
  }

  void RecordDroppedLossy() override { ++dropped_lossy; }
  void RecordDroppedLossless() override { ++dropped_lossless; }
  void RecordCoalescedLossy() override { ++coalesced_lossy; }

  bool accept = false;
  bool permanent_failure = false;
  bool last_backpressure = false;
  int dropped_lossy = 0;
  int dropped_lossless = 0;
  int coalesced_lossy = 0;
  std::vector<std::string> written_payloads;
};

class FakeResourceFile final
    : public nexus_web_resource_scheme::ResourceFile {
 public:
  bool IsValid() const override { return true; }
  bool Read(void* data,
            std::size_t max_bytes,
            std::size_t* bytes_read) override {
    (void)data;
    (void)max_bytes;
    if (bytes_read == nullptr) {
      return false;
    }
    *bytes_read = 0;
    return true;
  }
  bool ReadToStringLimited(std::size_t max_bytes,
                           std::string* text) override {
    (void)max_bytes;
    if (text == nullptr) {
      return false;
    }
    text->clear();
    return true;
  }
  bool WriteAll(const std::string& data) override {
    (void)data;
    return true;
  }
  bool Flush() override { return true; }
  bool SizeMatches(std::int64_t expected) const override {
    return expected == 0;
  }
};

class FakeResourceFileSystem final
    : public nexus_web_resource_scheme::ResourceStoreFileSystem {
 public:
  bool IsConfigured() const override { return true; }

  std::unique_ptr<nexus_web_resource_scheme::ResourceFile> OpenExisting(
      const std::string& directory,
      const std::string& file_name) const override {
    operations.push_back("open:" + directory + "/" + file_name);
    return std::make_unique<FakeResourceFile>();
  }

  std::unique_ptr<nexus_web_resource_scheme::ResourceFile> CreateNew(
      const std::string& directory,
      const std::string& file_name) const override {
    operations.push_back("create:" + directory + "/" + file_name);
    return std::make_unique<FakeResourceFile>();
  }

  bool Exists(const std::string& directory,
              const std::string& file_name) const override {
    operations.push_back("exists:" + directory + "/" + file_name);
    return true;
  }

  bool CommitNew(const std::string& source_directory,
                 const std::string& source_file_name,
                 const std::string& destination_directory,
                 const std::string& destination_file_name) const override {
    operations.push_back("commit:" + source_directory + "/" +
                         source_file_name + "->" + destination_directory +
                         "/" + destination_file_name);
    return true;
  }

  bool Delete(const std::string& directory,
              const std::string& file_name) const override {
    operations.push_back("delete:" + directory + "/" + file_name);
    return true;
  }

  mutable std::vector<std::string> operations;
};

std::vector<std::uint8_t> Ring(std::uint32_t slot_count,
                               std::uint32_t payload_capacity,
                               std::uint64_t epoch) {
  std::size_t size = 0;
  Expect(UpstreamEventWriter::RequiredSize(slot_count, payload_capacity, &size),
         "ring size should be valid");
  std::vector<std::uint8_t> buffer(size, 0);
  std::memcpy(buffer.data(), "NXUP", 4);
  Store<std::uint16_t>(&buffer, 4, 2);
  Store<std::uint16_t>(&buffer, 6, 128);
  Store<std::uint32_t>(&buffer, 8, slot_count);
  Store<std::uint32_t>(&buffer, 12, payload_capacity);
  Store<std::uint32_t>(&buffer, 16, 128 + payload_capacity);
  Store<std::uint64_t>(&buffer, 24, epoch);
  return buffer;
}

void TestEventPayloads() {
  std::string controls;
  controls.push_back('\0');
  controls.push_back('\b');
  controls.push_back('\f');
  controls.push_back('\n');
  controls.push_back('\r');
  controls.push_back('\t');
  controls.push_back(static_cast<char>(0x1f));
  Expect(JsonEscape(controls) == "\\u0000\\b\\f\\n\\r\\t\\u001f",
         "JSON control escaping changed");
  Expect(JsonEscape("\\\"") == "\\\\\\\"",
         "JSON quote escaping changed");
  Expect(BrowserStateJson("https://example.invalid/a", "title", true, false,
                          true) ==
             "{\"canGoBack\":true,\"canGoForward\":false,\"loading\":true,"
             "\"title\":\"title\",\"url\":\"https://example.invalid/a\"}",
         "browser-state JSON contract changed");
  Expect(TextFocusJson(true, false, "input") ==
             "{\"editable\":false,\"element_tag\":\"input\",\"focused\":true}",
         "text-focus JSON contract changed");
  Expect(EncodeBase64String("").empty(), "empty Base64 changed");
  Expect(EncodeBase64String("Nexus") == "TmV4dXM=", "ASCII Base64 changed");
  Expect(EncodeBase64String(std::string("\x00\xff", 2)) == "AP8=",
         "binary Base64 changed");
  std::string repeated_base64;
  for (int index = 0; index < 32; ++index) {
    repeated_base64 += "YWFh";
  }
  Expect(EncodeBase64String(std::string(96, 'a')) == repeated_base64,
         "long Base64 encoding changed");
  const std::string maximum_message(kMaxWebUIMessagePayloadBytes, 'A');
  // Worst case: a maximum-length legal context token wrapped around a
  // maximum-size message payload must still fit the upstream event slot.
  const std::string maximum_token(
      nexus_web_helper::kMaxWebUIContextTokenBytes, 't');
  const std::string context_bound =
      ContextBoundWebUIMessageJson(maximum_token, maximum_message);
  Expect(context_bound.size() <= kMaxWebUIEventPayloadBytes,
         "context wrapper no longer fits the upstream event slot");
  Expect(context_bound.find("\"contextToken\":\"" + maximum_token + "\"") !=
             std::string::npos &&
             context_bound.find("\"payload\":\"") != std::string::npos,
         "context-bound WebUI message contract changed");
}

void TestControlProtocol() {
  Expect(DecodeBase64String("TmV4dXM=") == "Nexus",
         "Base64 decoding changed");
  Expect(DecodeBase64String(" TmV4\tdXM=\n") == "Nexus",
         "Base64 whitespace handling changed");
  Expect(DecodeBase64String("AP8=") == std::string("\x00\xff", 2),
         "binary Base64 decoding changed");
  Expect(DecodeBase64String("not@base64").empty(),
         "invalid Base64 was accepted");
  Expect(DecodeBase64String("AA===").empty() &&
             DecodeBase64String("AA=A").empty() &&
             DecodeBase64String("AB==").empty() &&
             DecodeBase64String("A").empty(),
         "malformed Base64 padding was accepted");

  ControlCommand create;
  Expect(ParseControlCommandLine(
             "v2 7 - create_surface surface.main "
             "aHR0cHM6Ly9leGFtcGxlLnRlc3Qv macos_xpc channel token "
             "broker - 640 480 2 runtime/default 120 1",
             &create),
         "valid create_surface command was rejected");
  Expect(create.kind == ControlKind::kCreateSurface &&
             create.surface_id == "surface.main" &&
             create.url == "https://example.test/" &&
             create.frame_channel.transport == "macos_xpc" &&
             create.frame_channel.channel_id == "channel" &&
             create.frame_channel.auth_token == "token" &&
             create.frame_channel.broker_service == "broker" &&
             create.frame_channel.frame_file.empty() && create.width == 640 &&
             create.height == 480 && create.scale_factor == 2.0 &&
             create.browser_state_key == "runtime/default" &&
             create.cef_target_fps == 120 && create.transparent,
         "create_surface decoding changed");

  ControlCommand pointer;
  Expect(ParseControlCommandLine(
             "v2 8 surface.main move 4 5 0 0 0 0 0 1", &pointer) &&
             pointer.kind == ControlKind::kPointerMove && pointer.x == 4 &&
             pointer.y == 5,
         "valid pointer command was rejected");
  for (const char* kind : {"down", "up", "click"}) {
    Expect(ParseControlCommandLine(
               std::string("v2 9 surface.main ") + kind +
                   " 4 5 0 0 2 6 0 1",
               &pointer) &&
               pointer.button == kNexusPointerButtonRight &&
               pointer.buttons ==
                   (kNexusPointerButtonRight | kNexusPointerButtonMiddle),
           "valid multi-button pointer state was rejected");
  }
  ControlCommand invalid;
  invalid.sequence = 41;
  invalid.surface_id = "unchanged";
  for (const char* kind : {"down", "up", "click"}) {
    Expect(!ParseControlCommandLine(
               std::string("v2 10 surface.main ") + kind +
                   " 4 5 0 0 6 6 0 1",
               &invalid),
           "combined pointer target was accepted");
  }
  Expect(!ParseControlCommandLine(
             "v2 11 surface.main move 4 5 0 0 0 0", &invalid),
         "truncated pointer command was accepted");
  Expect(!ParseControlCommandLine(
             "v2 12 surface.main move 4 5 0 0 0 8 0 1", &invalid),
         "pointer state with unsupported buttons was accepted");
  Expect(!ParseControlCommandLine(
             "v2 9 surface.main resize_surface 0 480 1", &invalid),
         "invalid surface size was accepted");
  Expect(invalid.sequence == 41 && invalid.surface_id == "unchanged",
         "failed control parsing leaked partial command state");
  Expect(!ParseControlCommandLine("v2 10 surface.main text64", &invalid),
         "missing text payload was accepted");
}

void TestResourceStore() {
  using namespace nexus_web_resource_scheme;
  auto file_system = std::make_unique<FakeResourceFileSystem>();
  FakeResourceFileSystem* observed = file_system.get();
  const std::shared_ptr<const ResourceStore> store =
      CreateResourceStore(std::move(file_system));
  Expect(store->IsConfigured(), "resource store configuration changed");
  Expect(store->OpenManifest("digest") != nullptr,
         "manifest open routing changed");
  Expect(store->OpenData("payload.bin") != nullptr,
         "data open routing changed");
  Expect(store->CreateTemp("payload.bin", "abc123") != nullptr,
         "temporary file routing changed");
  Expect(store->DataExists("payload.bin"), "data existence routing changed");
  Expect(store->CommitTemp("payload.bin", "abc123"),
         "temporary commit routing changed");
  Expect(store->DeleteTemp("payload.bin", "abc123") &&
             store->DeleteData("payload.bin") &&
             store->DeleteManifest("digest"),
         "resource deletion routing changed");
  const std::vector<std::string> expected = {
      "open:manifests/digest.json",
      "open:data/payload.bin",
      "create:tmp/payload.bin.abc123.tmp",
      "exists:data/payload.bin",
      "commit:tmp/payload.bin.abc123.tmp->data/payload.bin",
      "delete:tmp/payload.bin.abc123.tmp",
      "delete:data/payload.bin",
      "delete:manifests/digest.json",
  };
  Expect(observed->operations == expected, "resource store layout changed");
}

void TestResourceBudgets() {
  using namespace nexus_web_resource_scheme;
  std::string reason;
  for (int index = 0; index < 4; ++index) {
    Expect(TryAcquireReadBudget(16, &reason),
           "read budget should allow four readers");
  }
  Expect(!TryAcquireReadBudget(16, &reason) &&
             reason == "read_concurrency_exceeded",
         "read concurrency limit changed");
  for (int index = 0; index < 4; ++index) {
    ReleaseReadBudgetReservation(16, 0);
  }
  Expect(!TryAcquireReadBudget(512LL * 1024LL * 1024LL + 1, &reason) &&
             reason == "read_bytes_exceeded",
         "read byte limit changed");
  Expect(TryAcquireReadBudget(32, &reason),
         "released read budget was not reusable");
  CommitReadBudgetDelivered(7);
  ReleaseReadBudgetReservation(32, 7);

  Expect(TryAcquireUploadBudget(&reason), "first upload should be allowed");
  Expect(TryAcquireUploadBudget(&reason), "second upload should be allowed");
  Expect(!TryAcquireUploadBudget(&reason) &&
             reason == "upload_concurrency_exceeded",
         "upload concurrency limit changed");
  ReleaseUploadBudgetReservation();
  ReleaseUploadBudgetReservation();
}

void TestResourceRejectPolicy() {
  nexus_web_helper::ResourceRejectPolicy policy;
  const nexus_web_helper::ResourceRejectAction first =
      policy.Report("surface", "reason", "token-one", 1000.0);
  Expect(first.flush_now && !first.schedule_flush,
         "first resource reject should flush immediately");
  nexus_web_helper::ResourceRejectBatch batch;
  Expect(policy.Flush("surface", "reason", 1000.0, &batch) &&
             batch.count == 1 && batch.token_short_digest == "token-one",
         "first resource reject batch changed");
  const nexus_web_helper::ResourceRejectAction second =
      policy.Report("surface", "reason", "token-two", 1100.0);
  const nexus_web_helper::ResourceRejectAction third =
      policy.Report("surface", "reason", "token-three", 1200.0);
  Expect(second.schedule_flush && second.delay_ms == 900 &&
             !third.schedule_flush && !third.flush_now,
         "resource reject throttle scheduling changed");
  Expect(policy.Flush("surface", "reason", 2000.0, &batch) &&
             batch.count == 2 && batch.token_short_digest == "token-three",
         "resource reject coalescing changed");
  policy.Report("other", "reason", "", 2100.0);
  policy.ClearSurface("other");
  Expect(!policy.Flush("other", "reason", 2200.0, &batch),
         "resource reject surface cleanup changed");
}

void TestUpstreamRing() {
  constexpr std::uint64_t kEpoch = 42;
  std::vector<std::uint8_t> buffer = Ring(1, 64, kEpoch);
  UpstreamEventWriter writer;
  Expect(writer.Initialize(buffer.data(), buffer.size(), 1, 64, kEpoch),
         "valid upstream ring was rejected");
  g_fence_calls = 0;
  Expect(writer.AppendWebUIEvent("surface", "ordered", "payload", &Fence),
         "valid upstream event was rejected");
  Expect(g_fence_calls == 2, "publication fence count changed");
  Expect(buffer[128] == 2 && buffer[129] == 1,
         "upstream slot state or channel changed");
  Expect(Load<std::uint64_t>(buffer, 136) == 1 &&
             Load<std::uint64_t>(buffer, 32) == 1,
         "upstream sequence publication changed");
  Expect(!writer.AppendWebUIEvent("surface", "ordered", "next", &Fence) &&
             writer.last_append_blocked_by_backpressure(),
         "ready upstream slot should cause backpressure");
  Expect(writer.page_faults().Reserve("surface", "document", 1, 1) &&
             writer.page_faults().Terminate("surface", "document", "queue_full"),
         "full business queue blocked terminal publication");
  buffer[128] = 3;
  Expect(writer.AppendBridgeEvent("surface", "bridge", &Fence),
         "consumed upstream slot was not reused");
  Expect(Load<std::uint64_t>(buffer, 136) == 2,
         "failed append advanced upstream sequence");
  writer.RecordDroppedLossy();
  writer.RecordDroppedLossless();
  writer.RecordCoalescedLossy();
  const UpstreamCounters counters = writer.counters();
  Expect(counters.dropped_lossy == 1 && counters.dropped_lossless == 1 &&
             counters.coalesced_lossy == 1,
         "upstream counters changed");

  std::vector<std::uint8_t> bad = Ring(1, 64, kEpoch);
  bad[0] = 'B';
  UpstreamEventWriter rejected;
  Expect(!rejected.Initialize(bad.data(), bad.size(), 1, 64, kEpoch),
         "bad upstream header was accepted");
  std::size_t ignored = 0;
  Expect(!UpstreamEventWriter::RequiredSize(0, 64, &ignored),
         "zero-slot upstream ring was accepted");
}

const std::string kTestLocalOrigin = "local-11111111111111111111111111111111."
                                     "22222222222222222222222222222222.localhost";

void TestFrameworkLocalUrl() {
  Expect(nexus_web_helper::IsFrameworkLocalOriginHost(kTestLocalOrigin),
         "valid local origin host was rejected");
  for (const std::string& host : std::vector<std::string>{
           "resource", "upload", "local-abc.localhost", "local-abc.invalid",
           "local-11111111111111111111111111111111.localhost",
           "local-11111111111111111111111111111111.22222222222222222222222222222222",
           "local-1111111111111111111111111111111G."
           "22222222222222222222222222222222.localhost",
           "LOCAL-11111111111111111111111111111111."
           "22222222222222222222222222222222.LOCALHOST",
           "Local-11111111111111111111111111111111."
           "22222222222222222222222222222222.localhost",
       }) {
    Expect(!nexus_web_helper::IsFrameworkLocalOriginHost(host),
           "invalid local origin host was accepted");
  }
  Expect(nexus_web_helper::IsFrameworkLocalUrl("file:///tmp/page.html"),
         "legacy file page was rejected as framework local");
  Expect(nexus_web_helper::IsFrameworkLocalUrl(
             "http://" + kTestLocalOrigin + "/ui/index.html?x=1#frag"),
         "virtual localhost page was rejected");
  Expect(nexus_web_helper::IsFrameworkLocalUrl(
             "http://" + kTestLocalOrigin + "/assets/app.js"),
         "virtual localhost subresource was rejected");
  Expect(!nexus_web_helper::IsFrameworkLocalUrl(
             "nexus-web://" + kTestLocalOrigin + "/ui/index.html"),
         "legacy nexus-web local page was accepted");
  Expect(!nexus_web_helper::IsFrameworkLocalUrl(
             "nexus-web://resource/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"),
         "resource capability host was accepted as a local page");
  Expect(!nexus_web_helper::IsFrameworkLocalUrl(
             "nexus-web://upload/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"),
         "upload capability host was accepted as a local page");
  Expect(!nexus_web_helper::IsFrameworkLocalUrl("https://example.test/"),
         "remote page was accepted as a local page");
  Expect(nexus_web_helper::IsSameFrameworkLocalDocument(
             "http://" + kTestLocalOrigin + "/index.html",
             "http://" + kTestLocalOrigin + "/index.html?q=1#top"),
         "same local document with query/fragment mismatch was rejected");
  Expect(!nexus_web_helper::IsSameFrameworkLocalDocument(
             "http://" + kTestLocalOrigin + "/index.html",
             "http://" + kTestLocalOrigin + "/other.html"),
         "different local documents compared equal");

  std::string host;
  std::string path;
  Expect(nexus_web_helper::ParseLocalPageUrl(
             "http://" + kTestLocalOrigin + "/ui/index.html?x=1#frag",
             &host, &path) &&
             host == kTestLocalOrigin && path == "/ui/index.html",
         "local page URL parsing changed");
  Expect(!nexus_web_helper::ParseLocalPageUrl(
             "nexus-web://resource/token", &host, &path),
         "capability URL parsed as a local page");
  Expect(!nexus_web_helper::ParseLocalPageUrl(
             "http://user@" + kTestLocalOrigin + "/page", &host, &path),
         "userinfo local URL parsed as a local page");
  Expect(!nexus_web_helper::ParseLocalPageUrl(
             "http://" + kTestLocalOrigin + ":80/page", &host, &path),
         "ported local URL parsed as a local page");
  Expect(!nexus_web_helper::ParseLocalPageUrl(
             "https://example.test/page", &host, &path),
         "remote URL parsed as a local page");
}

void TestLocalOriginBinding() {
  auto registry =
      std::make_shared<nexus_web_resource_scheme::LocalOriginRegistry>();
  const std::string url = "http://" + kTestLocalOrigin + "/index.html";
  Expect(nexus_web_resource_scheme::BindSurfaceLocalOrigin(
             registry.get(), url, "surface.a", "/tmp/root"),
         "local surface binding was rejected");
  Expect(nexus_web_resource_scheme::BindSurfaceLocalOrigin(
             registry.get(), url, "surface.b", "/tmp/root"),
         "same-origin same-root second surface was rejected");
  Expect(!nexus_web_resource_scheme::BindSurfaceLocalOrigin(
             registry.get(), url, "surface.c", "/tmp/other"),
         "same-origin different-root binding was accepted");
  std::string root;
  Expect(registry->ResolveRoot(kTestLocalOrigin, &root) && root == "/tmp/root",
         "resolved root changed");
  Expect(registry->HasSurface(kTestLocalOrigin, "surface.a") &&
             registry->HasSurface(kTestLocalOrigin, "surface.b"),
         "bound surfaces missing");
  Expect(registry->HasInitialUrl(kTestLocalOrigin, url + "?q=1"),
         "initial URL lookup ignored query");
  // Local URL without a root: rejected.
  Expect(!nexus_web_resource_scheme::BindSurfaceLocalOrigin(
             registry.get(), url, "surface.d", ""),
         "local URL without root was accepted");
  // Remote URL with a root: rejected; without a root: no binding.
  Expect(!nexus_web_resource_scheme::BindSurfaceLocalOrigin(
             registry.get(), "https://example.test/", "surface.e",
             "/tmp/root"),
         "remote URL with root was accepted");
  Expect(nexus_web_resource_scheme::BindSurfaceLocalOrigin(
             registry.get(), "https://example.test/", "surface.e", ""),
         "remote URL without root was rejected");
  registry->UnbindSurfaceAnywhere("surface.a");
  Expect(!registry->HasSurface(kTestLocalOrigin, "surface.a"),
         "unbound surface still present");
  registry->UnbindSurfaceAnywhere("surface.b");
  Expect(!registry->ResolveRoot(kTestLocalOrigin, &root),
         "origin survived last surface unbind");
}

void TestWebUIEventQueue() {
  FakeEventWriter writer;
  nexus_web_helper::WebUIEventQueue queue(writer, [](const std::string&) {});
  Expect(queue.AppendWebUIEvent("surface", "latest",
                                "first", "gesture"),
         "transform update should be accepted under backpressure");
  Expect(queue.AppendWebUIEvent("surface", "latest",
                                "latest", "gesture") &&
             writer.dropped_lossy == 1,
         "transform update coalescing changed");
  writer.accept = true;
  queue.Flush();
  Expect(!queue.HasPending() && writer.written_payloads.size() == 1 &&
             writer.written_payloads[0] == "latest",
         "transform queue did not retain the latest event");

  FakeEventWriter frame_writer;
  nexus_web_helper::WebUIEventQueue frames(frame_writer, [](const std::string&) {});
  Expect(frames.AppendWebUIEvent("surface", "frame_ready", "41", "") &&
             frames.AppendWebUIEvent("surface", "frame_ready", "42", "") &&
             frame_writer.dropped_lossy == 1,
         "frame-ready coalescing changed");
  frame_writer.accept = true;
  frames.Flush();
  Expect(!frames.HasPending() && frame_writer.written_payloads.size() == 1 &&
             frame_writer.written_payloads[0] == "42",
         "frame-ready queue did not retain the latest sequence");

  FakeEventWriter browser_state_writer;
  nexus_web_helper::WebUIEventQueue browser_states(browser_state_writer, [](const std::string&) {});
  Expect(browser_states.AppendWebUIEvent("surface", "browser_state", "old", ""),
         "browser-state queue should retain a blocked snapshot");
  browser_state_writer.accept = true;
  Expect(browser_states.AppendWebUIEvent("surface", "browser_state", "new", "") &&
             browser_state_writer.dropped_lossy == 1,
         "browser-state queue did not replace the blocked snapshot");
  browser_states.Flush();
  Expect(!browser_states.HasPending() &&
             browser_state_writer.written_payloads.size() == 1 &&
             browser_state_writer.written_payloads[0] == "new",
         "browser-state queue delivered a stale snapshot after a direct write");

  FakeEventWriter retired_load_end_writer;
  nexus_web_helper::WebUIEventQueue retired_load_end(retired_load_end_writer, [](const std::string&) {});
  Expect(!retired_load_end.AppendWebUIEvent("surface", "load_end", "old", ""),
         "retired load-end event was still queued as reliable");

  FakeEventWriter blocked_writer;
  std::vector<std::string> failed_surfaces;
  nexus_web_helper::WebUIEventQueue reliable(blocked_writer,
      [&failed_surfaces](const std::string& surface) { failed_surfaces.push_back(surface); });
  for (int index = 0; index < 4; ++index) {
    Expect(reliable.AppendWebUIEvent("surface", "ordered", "payload", ""),
           "reliable queue limit changed too early");
  }
  Expect(!reliable.AppendWebUIEvent("surface", "ordered", "payload", "") &&
             blocked_writer.dropped_lossless == 1,
         "reliable queue limit did not report an explicit drop");
  reliable.ForgetSurface("surface");
  Expect(!reliable.HasPending() && reliable.AppendWebUIEvent("replacement", "ordered", "payload", ""),
         "reliable surface cleanup changed");
  blocked_writer.permanent_failure = true;
  reliable.Flush();
  Expect(!reliable.HasPending() && failed_surfaces == std::vector<std::string>{"replacement"},
         "accepted send failure was retained or lost without termination");
  Expect(!reliable.AppendWebUIEvent("rejected", "ordered", "rejected", "") && failed_surfaces.size() == 1,
         "permanent rejection was treated as backpressure or repeated termination");
  FakeEventWriter cleanup_writer;
  nexus_web_helper::WebUIEventQueue cleanup(cleanup_writer, [](const std::string&) {});
  for (const std::string& surface : {"closed", "retained"}) {
    Expect(cleanup.AppendBridgeEvent(surface, "bridge-" + surface),
           "bridge cleanup fixture was rejected");
    Expect(cleanup.AppendWebUIEvent(surface, "browser_state",
                                    "browser-" + surface, ""),
           "browser-state cleanup fixture was rejected");
    Expect(cleanup.AppendWebUIEvent(surface, "cursor", "cursor-" + surface,
                                    ""),
           "cursor cleanup fixture was rejected");
    Expect(cleanup.AppendWebUIEvent(surface, "frame_ready",
                                    "frame-" + surface, ""),
           "frame-ready cleanup fixture was rejected");
    Expect(cleanup.AppendWebUIEvent(surface, "latest",
                                    "transform-" + surface, "gesture"),
           "transform cleanup fixture was rejected");
  }
  cleanup.ForgetSurface("closed");
  cleanup_writer.accept = true;
  cleanup.Flush();
  Expect(!cleanup.HasPending() && cleanup_writer.written_payloads.size() == 5,
         "surface cleanup retained the wrong event count");
  for (const std::string& payload : cleanup_writer.written_payloads) {
    Expect(payload.find("closed") == std::string::npos,
           "closed surface event survived cleanup");
  }

  reliable.Clear();
  Expect(!reliable.HasPending(), "reliable queue cleanup changed");
}

}  // namespace

int main() {
  g_failures += RunPreloadResourcesTests();
  nexus_web_helper::tests::TestCapturedPointerCoordinates(Expect);
  TestBrowserStateKey();
  TestEventPayloads();
  TestControlProtocol();
  TestResourceStore();
  TestResourceBudgets();
  TestResourceRejectPolicy();
  TestUpstreamRing();
  g_failures += RunPageFaultTests();
  g_failures += RunPageDataTests();
  TestFrameworkLocalUrl();
  g_failures += RunFrameworkPermissionPolicyTests();
  TestLocalOriginBinding();
  g_failures += RunLocalPageProtocolTests();
  TestWebUIEventQueue();
  if (g_failures != 0) {
    std::cerr << g_failures << " common helper checks failed\n";
    return 1;
  }
  std::cout << "common helper checks passed\n";
  return 0;
}
