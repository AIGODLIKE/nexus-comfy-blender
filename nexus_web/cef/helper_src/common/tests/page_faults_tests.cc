#include "common/contract/page_faults.h"
#include "../../../../native/include/nexus_web_bridge.h"
#include "common/contract/control_protocol.h"
#include "common/surface/page_initialization.h"
#include "common/surface/popup_browser.h"

#include <array>
#include <atomic>
#include <chrono>
#include <cstring>
#include <thread>
#include <iostream>

namespace {
int failures = 0;
void Expect(bool condition, const char* message) {
  if (!condition) {
    std::cerr << message << '\n';
    ++failures;
  }
}

void TestPageFaults() {
  constexpr std::uint64_t epoch = 42;
  std::array<NexusWebPageFault, NEXUS_PAGE_FAULT_COUNT> storage{};
  auto* slots = storage.data();
  PageFaultStore faults;
  faults.Initialize(slots, epoch);
  for (int i = 0; i < NEXUS_PAGE_FAULT_COUNT; ++i) {
    const std::string document = "document-" + std::to_string(i);
    Expect(faults.Reserve("surface", document, 1, 1), "reservation failed before capacity");
    Expect(faults.Terminate("surface", document, "initialization_failed"), "termination failed");
    Expect(faults.Terminate("surface", document, "second_reason"), "duplicate termination failed");
  }
  faults.Release("surface", "");
  Expect(!faults.Reserve("new-surface", "new-document", 1, 1), "unconsumed fault was overwritten");
  NexusWebPageFault snapshot{};
  Expect(nexus_web_bridge_upstream_copy_fault(slots, &snapshot, sizeof(snapshot)) == 1, "destroyed page fault lost");
  Expect(snapshot.epoch == epoch && snapshot.sequence == 1 &&
         std::string(snapshot.reason, snapshot.reason_length) == "initialization_failed", "first reason lost");
  Expect(nexus_web_bridge_upstream_copy_fault(slots, &snapshot, sizeof(snapshot)) == 1, "reading consumed fault");
  Expect(!faults.Acknowledge(epoch - 1, "surface", "document-0", 1), "old epoch ack accepted");
  Expect(!faults.Acknowledge(epoch, "surface", "document-1", 1), "wrong page ack accepted");
  Expect(nexus_page_fault_claim(slots, NEXUS_PAGE_FAULT_READING), "reader pin failed");
  Expect(!faults.Acknowledge(epoch, "surface", "document-0", 1), "ack reclaimed a pinned record");
  nexus_page_fault_publish(slots, NEXUS_PAGE_FAULT_READY);
  Expect(faults.Acknowledge(epoch, "surface", "document-0", 1), "matching ack rejected");
  Expect(!faults.Acknowledge(epoch, "surface", "document-0", 1), "duplicate ack changed a free slot");
  Expect(faults.Reserve("surface", "refreshed", 1, 1), "consumption did not restore admission");
  Expect(faults.Terminate("surface", "refreshed", "new_failure"), "refresh failure lost");
  Expect(!faults.Acknowledge(epoch, "surface", "document-0", 1), "late ack consumed new fault");
  Expect(nexus_web_bridge_upstream_copy_fault(slots, &snapshot, sizeof(snapshot)) == 1 && snapshot.sequence == 65,
         "new generation sequence was reused");
  faults.Initialize(nullptr, 0);
  Expect(!faults.Reserve("surface", "after-exit", 1, 1), "detached process retained writable storage");
  ControlCommand command;
  Expect(ParseControlCommandLine("v2 2 surface ack_page_fault 42 65 cmVmcmVzaGVk", &command) &&
         command.fault_epoch == epoch && command.fault_document_id == "refreshed" &&
         command.fault_sequence == 65, "fault ack decode failed");
  for (const std::string& invalid : {"-1 65 YQ==", "42 0 YQ==", "42 1 YQ== extra",
                                    "18446744073709551616 1 YQ==", "42 1 -"}) {
    Expect(!ParseControlCommandLine("v2 3 surface ack_page_fault " + invalid, &command),
           "invalid fault ack accepted");
  }
}

void TestBatchFaults() {
  std::array<NexusWebPageFault, NEXUS_PAGE_FAULT_COUNT> slots{};
  std::array<NexusWebPageFault, NEXUS_PAGE_FAULT_COUNT> output{};
  std::memset(output.data(), 0x5a, sizeof(output));
  Expect(nexus_web_bridge_upstream_copy_faults(nullptr, output.data(), sizeof(output)) < 0, "null source accepted");
  Expect(nexus_web_bridge_upstream_copy_faults(slots.data(), nullptr, sizeof(output)) < 0, "null output accepted");
  Expect(nexus_web_bridge_upstream_copy_faults(slots.data(), output.data(), sizeof(output) - 1) < 0,
         "short output accepted");
  Expect(nexus_web_bridge_upstream_copy_faults(slots.data(), slots.data(), sizeof(slots)) < 0, "overlap accepted");
  Expect(nexus_web_bridge_upstream_copy_faults(slots.data(), slots.data() + 1, sizeof(slots)) < 0,
         "partial overlap accepted");
  Expect(nexus_web_bridge_upstream_copy_faults(slots.data(), output.data(), sizeof(output)) == 0 &&
         output[0].sequence == UINT64_C(0x5a5a5a5a5a5a5a5a), "empty scan touched output");
  for (int i = 0; i < NEXUS_PAGE_FAULT_COUNT; ++i) {
    slots[i].sequence = i + 1;
    nexus_page_fault_publish(&slots[i], i % 2 ? NEXUS_PAGE_FAULT_WRITING : NEXUS_PAGE_FAULT_READY);
  }
  Expect(nexus_web_bridge_upstream_copy_faults(slots.data(), output.data(), sizeof(output)) == 32,
         "sparse count incorrect");
  for (int i = 0; i < 32; ++i) Expect(output[i].sequence == static_cast<uint64_t>(2 * i + 1), "sparse order incorrect");
  for (auto& slot : slots) nexus_page_fault_publish(&slot, NEXUS_PAGE_FAULT_READY);
  Expect(nexus_web_bridge_upstream_copy_faults(slots.data(), output.data(), sizeof(output)) == 64,
         "full count incorrect");
  for (int i = 0; i < 64; ++i) {
    Expect(output[i].sequence == static_cast<uint64_t>(i + 1), "full content incorrect");
    Expect(nexus_page_fault_state(&slots[i]) == NEXUS_PAGE_FAULT_READY, "batch consumed or pinned a record");
  }
  nexus_page_fault_publish(&slots[7], NEXUS_PAGE_FAULT_READING);
  Expect(nexus_web_bridge_upstream_copy_faults(slots.data(), output.data(), sizeof(output)) == 63,
         "batch copied an already pinned record");
  Expect(nexus_page_fault_state(&slots[7]) == NEXUS_PAGE_FAULT_READING, "batch released another reader's pin");
}

void TestBatchInterleaving() {
  std::array<NexusWebPageFault, NEXUS_PAGE_FAULT_COUNT> slots{};
  PageFaultStore faults;
  faults.Initialize(slots.data(), 42);
  std::atomic<bool> finished{false};
  std::atomic<int> torn{0};
  std::atomic<uint64_t> observed{0};
  std::thread reader([&] {
    std::array<NexusWebPageFault, NEXUS_PAGE_FAULT_COUNT> output{};
    do {
      const int count = nexus_web_bridge_upstream_copy_faults(slots.data(), output.data(), sizeof(output));
      Expect(count >= 0 && count <= NEXUS_PAGE_FAULT_COUNT, "interleaving returned an invalid count");
      for (int i = 0; i < count; ++i) {
        const auto& item = output[i];
        if (item.epoch != 42 || item.sequence == 0 || item.reason_length != 7 ||
            std::string(item.reason, item.reason_length) != "failure" ||
            std::string(item.document, item.document_length) != std::to_string(item.sequence)) ++torn;
        observed.store(item.sequence);
      }
    } while (!finished.load());
  });
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(30);
  for (uint64_t sequence = 1; sequence <= 10000; ++sequence) {
    const auto document = std::to_string(sequence);
    Expect(faults.Reserve("surface", document, 1, 1), "interleaved reserve failed");
    Expect(faults.Terminate("surface", document, "failure"), "interleaved publish failed");
    while (observed.load() < sequence || !faults.Acknowledge(42, "surface", document, sequence)) {
      Expect(std::chrono::steady_clock::now() < deadline, "interleaved reader or acknowledgement stalled");
      std::this_thread::yield();
    }
  }
  finished.store(true);
  reader.join();
  Expect(torn.load() == 0, "interleaving returned a torn record");
  for (auto& slot : slots) Expect(nexus_page_fault_state(&slot) != NEXUS_PAGE_FAULT_READING, "reader left a pin");
}

using Completion = nexus_web_helper::PageInitialization::Completion;

void TestPageInitialization() {
  std::array<NexusWebPageFault, NEXUS_PAGE_FAULT_COUNT> storage{};
  PageFaultStore faults;
  faults.Initialize(storage.data(), 42);
  nexus_web_helper::PageInitialization page;
  Expect(page.Begin(faults, "surface", 1), "missing-context reservation failed");
  const auto first = page.generation();
  Expect(page.Expire(first), "missing context did not expire");
  NexusWebPageFault snapshot{};
  Expect(nexus_web_bridge_upstream_copy_fault(storage.data(), &snapshot, sizeof(snapshot)) == 1 &&
         std::string(snapshot.reason, snapshot.reason_length) == "page_initialization_timeout",
         "missing context lost its terminal reason");
  Expect(page.Complete("late", "late") == Completion::ignored, "late success revived a failed page");
  Expect(page.Begin(faults, "surface", 1), "refresh reservation failed");
  Expect(page.Bind("document", "token"), "context binding failed");
  Expect(!page.Expire(first), "old deadline ended the new document");
  Expect(page.Complete("document", "stale") == Completion::ignored, "wrong result identity accepted");
  Expect(!page.ready(), "identity establishment was reported as initialization success");
  Expect(page.Complete("document", "token") == Completion::publish && page.ready(), "matching success rejected");
  Expect(!page.Expire(page.generation()), "installed document expired");
  page.Reset();
  Expect(!page.ready() && page.Complete("document", "token") == Completion::ignored, "released document revived");
  Expect(nexus_web_bridge_upstream_copy_fault(storage.data() + 1, &snapshot, sizeof(snapshot)) == 0,
         "normal page retirement created a terminal failure");
  Expect(page.Begin(faults, "surface", 1) && page.Bind("next", "next"), "reopen failed");
  Expect(page.Expire(page.generation()), "missing completion did not expire");
  page.Reset();
  Expect(nexus_web_bridge_upstream_copy_fault(storage.data() + 1, &snapshot, sizeof(snapshot)) == 1,
         "release erased an initialization failure");
  nexus_web_helper::PageInitialization reopened;
  Expect(reopened.Begin(faults, "surface", 1), "recreated surface reservation failed");
  Expect(!reopened.Expire(first), "old surface deadline ended its replacement");
  reopened.Reset();
}

void TestDeferredInitialization() {
  std::array<NexusWebPageFault, NEXUS_PAGE_FAULT_COUNT> storage{};
  PageFaultStore faults;
  faults.Initialize(storage.data(), 43);
  nexus_web_helper::PageInitialization page;
  for (bool early : {false, true}) {
    Expect(page.Begin(faults, "surface", 1) && page.Bind("document", "token"), "deferred setup failed");
    Expect(!page.Expire(page.generation(), true), "deferred timer ran before synchronous success");
    if (early) Expect(page.Complete("document", "token", true) == Completion::ignored, "early result published context");
    Expect(page.Complete("document", "token") == Completion::publish && page.ready(), "synchronous result rejected");
    Expect(page.Matches("document", "token"), "current identity ended at synchronous completion");
    Expect(page.Complete("document", "token") == Completion::ignored, "duplicate synchronous success accepted");
    Expect(page.deferred_pending() != early, "deferred waiting state is incorrect");
    Expect(!page.Expire(page.generation()), "old synchronous deadline ended a ready page");
    if (!early) Expect(page.Complete("document", "token", true) == Completion::ignored, "deferred result republished context");
    Expect(!page.deferred_pending(), "deferred completion did not end wait");
    Expect(page.Complete("document", "token", true, "late_failure") == Completion::ignored &&
           page.deferred_failure().empty(), "duplicate result overwrote success");
    Expect(!page.Expire(page.generation(), true), "completed deferred initialization expired");
    page.Reset();
  }
  for (bool early : {false, true}) {
    const std::string document = early ? "early_failed" : "late_failed";
    Expect(page.Begin(faults, "surface", 1) && page.Bind(document, "token"), "failure setup failed");
    if (!early) Expect(page.Complete(document, "token") == Completion::publish, "failure setup did not publish");
    const auto failure = page.Complete(document, "token", true, "interaction_initialization");
    Expect(failure == (early ? Completion::ignored : Completion::failed), "failure applied at wrong phase");
    if (early) Expect(!page.ready() && page.Complete(document, "token") == Completion::failed, "early failure lost");
    page.Fail(page.deferred_failure());
    Expect(!page.Matches(document, "token") &&
           page.Complete(document, "token") == Completion::ignored, "failure revived");
    page.Reset();
  }
  Expect(page.Begin(faults, "surface", 1) && page.Bind("pending", "token"), "timeout setup failed");
  Expect(page.Complete("pending", "token") == Completion::publish && page.deferred_pending(), "missing deferred wait");
  const auto generation = page.generation();
  Expect(page.Expire(generation, true), "deferred completion did not expire after handshake admission");
  Expect(page.Complete("pending", "token", true) == Completion::ignored, "late deferred success revived a failed page");
  Expect(!page.Expire(generation, true), "duplicate deadline terminated twice");
  page.Reset();
  Expect(page.Begin(faults, "surface", 1) && page.Bind("new", "new"), "new document setup failed");
  Expect(page.Complete("new", "new") == Completion::publish, "new synchronous result rejected");
  Expect(!page.Expire(generation, true), "old deferred timer ended new document");
  Expect(page.Complete("pending", "token", true) == Completion::ignored, "old document completed new initialization");
  page.Reset();
  Expect(page.Complete("new", "new", true) == Completion::ignored, "released document accepted deferred result");
}

void TestPageCommunicationFailure() {
  std::array<NexusWebPageFault, NEXUS_PAGE_FAULT_COUNT> storage{};
  PageFaultStore faults;
  faults.Initialize(storage.data(), 99);
  nexus_web_helper::PageInitialization page;
  Expect(page.Begin(faults, "surface", 7), "communication reservation failed");
  const auto generation = page.generation();
  Expect(!page.Bind(std::string(129, 'x'), "token"), "invalid document was bound");
  Expect(page.Bind("document", "token"), "failed bind destroyed the reservation");
  Expect(page.Complete("document", "token") == Completion::publish, "ready publication failed");
  page.Complete("document", "token", true);
  page.Fail("page_communication_failed");
  page.Fail("second_reason");
  page.Reset();
  NexusWebPageFault snapshot{};
  Expect(nexus_web_bridge_upstream_copy_fault(storage.data(), &snapshot, sizeof(snapshot)) == 1 &&
         snapshot.surface_sequence == 7 && snapshot.page_generation == generation &&
         std::string(snapshot.document, snapshot.document_length) == "document" &&
         std::string(snapshot.reason, snapshot.reason_length) == "page_communication_failed",
         "post-initialization failure lost its identity or first reason");
}

}  // namespace

int RunPageFaultTests() {
  // Closing, aborting or navigating ordinary popups never touches page faults.
  int active = 0;
  int closed = 0;
  nexus_web_helper::PopupBrowserOwner popups([&](bool added) { active += added ? 1 : -1; });
  Expect(popups.Reserve({1, 1}) && popups.Reserve({1, 2}), "popup reservation failed");
  Expect(!popups.Reserve({1, 1}) && active == 2, "duplicate popup was counted twice");
  popups.Created({1, 1}, [&] { ++closed; popups.Retire({1, 1}); });
  popups.Retire({1, 2});  // Failed creation.
  popups.Retire({1, 2});
  Expect(active == 1 && closed == 0, "popup failure affected another browser");
  Expect(popups.Reserve({2, 1}), "nested popup ID collided with another opener");
  popups.Created({2, 1}, [&] { ++closed; popups.Retire({2, 1}); });
  Expect(popups.Reserve({1, 3}), "pending popup reservation failed");
  popups.CloseAll();
  Expect(closed == 2 && active == 1, "owner close did not close live popups or lost pending creation");
  popups.Created({1, 3}, [&] { ++closed; popups.Retire({1, 3}); });
  popups.CloseAll();
  Expect(closed == 3 && active == 0 && !popups.Reserve({1, 4}),
         "late popup survived owner close or closing ran twice");
  nexus_web_helper::PopupBrowserOwner other([&](bool added) { active += added ? 1 : -1; });
  Expect(other.Reserve({3, 1}), "another surface inherited closed state");
  other.Retire({3, 1});  // User close.
  Expect(other.Reserve({3, 2}), "repeat popup creation failed after user close");
  other.Retire({3, 2});
  Expect(active == 0, "popup cleanup leaked a browser reservation");
  TestPageFaults();
  TestBatchFaults();
  TestBatchInterleaving();
  TestPageInitialization();
  TestDeferredInitialization();
  TestPageCommunicationFailure();
  return failures;
}
