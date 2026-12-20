#include "common/contract/page_message.h"
#include "common/contract/event_payload.h"
#include "common/runtime/low_latency_demands.h"
#include "common/runtime/webui_event_queue.h"
#include "common/surface/webui_context.h"
#include <iostream>
#include <vector>

namespace {
class Writer final : public nexus_web_helper::WebUIEventWriter {
 public:
  bool open = false;
  bool blocked = false;
  std::string blocked_surface;
  int remaining_writes = -1;
  std::vector<std::string> values;
  bool AppendWebUIEvent(const std::string& surface, const std::string&, const std::string& value) override {
    blocked = !open || blocked_surface == surface || remaining_writes == 0;
    if (blocked) return false;
    values.push_back(value);
    if (remaining_writes > 0) --remaining_writes;
    return true;
  }
  bool AppendBridgeEvent(const std::string& surface, const std::string& value) override {
    return AppendWebUIEvent(surface, "ime_viewport_rect", value);
  }
  bool LastAppendBlockedByBackpressure() const override { return blocked; }
  void RecordDroppedLossy() override {}
  void RecordDroppedLossless() override {}
  void RecordCoalescedLossy() override {}
};

int TestNativeQueueIsolation() {
  int failures = 0;
  auto expect = [&failures](bool result, const char* message) {
    if (!result) { ++failures; std::cerr << message << "\n"; }
  };
  Writer bridge_writer;
  nexus_web_helper::WebUIEventQueue bridge(bridge_writer, [](const std::string&) {});
  expect(bridge.AppendBridgeEvent("surface", "ime_rect,1,2,3,4"),
         "bridge queue should retain a blocked snapshot");
  bridge_writer.open = true;
  expect(bridge.AppendBridgeEvent("surface", "ime_rect,10,20,30,40"),
         "bridge queue should accept a newer direct snapshot");
  bridge.Flush();
  expect(!bridge.HasPending() && bridge_writer.values ==
             std::vector<std::string>{"ime_rect,10,20,30,40"},
         "bridge queue delivered stale IME geometry after a direct write");

  Writer isolated_writer;
  nexus_web_helper::WebUIEventQueue isolated(isolated_writer, [](const std::string&) {});
  expect(isolated.AppendWebUIEvent("a", "text_focus", "a-1", "") &&
             isolated.AppendWebUIEvent("b", "text_focus", "b-1", ""),
         "native isolation fixture was rejected");
  isolated_writer.open = true;
  isolated_writer.blocked_surface = "a";
  isolated.Flush();
  expect(isolated.HasReliablePending("a") && !isolated.HasReliablePending("b") &&
             isolated_writer.values == std::vector<std::string>{"b-1"},
         "one surface's native quota blocked another surface's reliable queue");
  expect(isolated.AppendWebUIEvent("b", "text_focus", "b-2", "") &&
             isolated_writer.values == std::vector<std::string>{"b-1", "b-2"},
         "unrelated reliable backlog prevented a direct native write");
  isolated.Clear();
  isolated_writer.open = false;
  isolated_writer.blocked_surface.clear();
  isolated_writer.values.clear();
  for (const std::string& payload : {"a-1", "a-2", "b-1", "b-2"}) {
    expect(isolated.AppendWebUIEvent(payload.substr(0, 1), "text_focus", payload, ""),
           "native fairness fixture was rejected");
  }
  isolated_writer.open = true;
  for (int i = 0; i < 4; ++i) {
    isolated_writer.remaining_writes = 1;
    isolated.Flush();
  }
  expect(!isolated.HasPending() && isolated_writer.values ==
             std::vector<std::string>{"a-1", "b-1", "a-2", "b-2"},
         "native reliable scheduling lost fairness or same-surface FIFO");
  return failures;
}
}

int RunUpstreamTransportTests() {
  using namespace nexus_web_helper;
  int failures = 0;
  auto expect = [&failures](bool result) {
    if (!result) { ++failures; std::cerr << "upstream transport contract failed\n"; }
  };
  WebUIContextIdentity identity{"document", "token"};
  expect(identity.Matches("document", "token"));
  expect(!identity.Matches("old-document", "token") &&
         !identity.Matches("document", "old-token"));
  WebUIContextProcessEvent context_event;
  context_event.session_id = "surface";
  context_event.frame_id = "frame";
  context_event.runtime_protocol = kNexusWebUIBinaryProtocol;
  expect(context_event.Matches("surface", "frame"));
  expect(!context_event.Matches("old-surface", "frame") &&
         !context_event.Matches("surface", "old-frame"));
  ++context_event.runtime_protocol;
  expect(!context_event.Matches("surface", "frame"));

  PageUpstreamMessage message{"ctx", "ordered", "opaque arbitrary business", ""};
  expect(ValidPageUpstreamMessage(message));
  for (const auto* forged : {"text_focus", "frame_ready", "context_created", "resource_reject", "cursor"}) {
    message.kind = forged;
    expect(!ValidPageUpstreamMessage(message));
  }
  message.kind = "latest";
  expect(!ValidPageUpstreamMessage(message));
  message.coalesce_key = "operation";
  expect(ValidPageUpstreamMessage(message));
  for (const auto* phase : {"begin", "renew", "end", "none"})
    expect(ParseLatencyPhase(phase, &message.latency));
  expect(!ParseLatencyPhase("businessName", &message.latency));
  message.latency = LatencyPhase::kBegin;
  expect(!ValidPageUpstreamMessage(message));
  message.kind = "ordered";
  expect(ValidPageUpstreamMessage(message));
  message.latency = LatencyPhase::kRenew;
  expect(!ValidPageUpstreamMessage(message));
  message.latency = LatencyPhase::kEnd;
  message.encoded_payload.clear();
  expect(ValidPageUpstreamMessage(message));
  message.coalesce_key.assign(kPageMessageKeyBytes + 1, 'k');
  expect(!ValidPageUpstreamMessage(message));
  message.coalesce_key = std::string("k\0k", 3);
  expect(!ValidPageUpstreamMessage(message));
  expect(PageUpstreamMessageJson(std::string(128, 't'), std::string(128, '\1'),
      std::string(kMaxWebUIMessagePayloadBytes, 'A'), INT64_MAX).size() <= kMaxWebUIEventPayloadBytes);

  LowLatencyDemands demands;
  expect(demands.Update("A", "op1", LatencyPhase::kNone, 0) && demands.size() == 0);
  expect(demands.Update("A", "op1", LatencyPhase::kBegin, 0) && !demands.WantsPrecision(0));
  expect(demands.Update("A", "op1", LatencyPhase::kRenew, 10) && demands.WantsPrecision(10));
  demands.Update("A", "op2", LatencyPhase::kBegin, 20);
  demands.Update("A", "op2", LatencyPhase::kRenew, 20);
  demands.Update("B", "op1", LatencyPhase::kBegin, 20);
  demands.Update("B", "op1", LatencyPhase::kRenew, 20);
  demands.Update("A", "op1", LatencyPhase::kEnd, 30);
  expect(demands.size() == 2 && demands.WantsPrecision(30));
  demands.Update("A", "op1", LatencyPhase::kRenew, 40);
  expect(demands.size() == 2 && !demands.Contains("A", "op1"));
  demands.ForgetOwner("A");
  expect(demands.size() == 1 && demands.WantsPrecision(50));
  expect(!demands.WantsPrecision(1020) && demands.NextDelay(1020) == 4000);
  demands.Update("B", "op1", LatencyPhase::kRenew, 2000);
  expect(demands.WantsPrecision(2000));
  demands.Expire(7000);
  demands.Update("B", "op1", LatencyPhase::kRenew, 7000);
  expect(demands.size() == 0 && !demands.WantsPrecision(7000));
  for (int owner = 0; owner < 4; ++owner)
    for (int key = 0; key < 32; ++key)
      expect(demands.Update(std::to_string(owner), std::to_string(key), LatencyPhase::kBegin, 8000));
  expect(!demands.Update("0", "overflow", LatencyPhase::kBegin, 8000));
  expect(!demands.Update("other", "overflow", LatencyPhase::kBegin, 8000));
  demands.Clear();
  expect(demands.size() == 0);

  Writer writer;
  WebUIEventQueue queue(writer, [](const std::string&) {});
  auto key = [](const std::string& page, const std::string& op) { return page + '\0' + op; };
  expect(queue.AppendWebUIEvent("A", "ordered", "begin", ""));
  writer.open = true;
  expect(queue.AppendWebUIEvent("A", "latest", "old", key("page1", "op")));
  expect(writer.values.empty());  // A latest snapshot cannot overtake its queued begin.
  writer.open = false;
  queue.AppendWebUIEvent("A", "latest", "new", key("page1", "op"));
  queue.AppendWebUIEvent("A", "latest", "other-page", key("page2", "op"));
  queue.AppendWebUIEvent("A", "latest", "other-op", key("page1", "op2"));
  queue.AppendWebUIEvent("B", "latest", "other-window", key("page1", "op"));
  queue.DiscardLatest("A", key("page1", "op"));
  queue.AppendWebUIEvent("A", "ordered", "end", "");
  writer.open = true;
  queue.Flush();
  expect(writer.values == std::vector<std::string>({"begin", "end", "other-op", "other-page", "other-window"}));
  return failures + TestNativeQueueIsolation();
}
