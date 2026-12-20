#include "common/runtime/page_upstream_queue.h"
#include <iostream>

int RunUpstreamProgressTests();

int RunPageUpstreamTests() {
  using namespace nexus_web_helper;
  int failures = 0;
  auto expect = [&failures](bool value, const char* description) {
    if (!value) { ++failures; std::cerr << description << '\n'; }
  };
  auto batch = [](const std::string& token, const std::string& kind, const std::string& value,
                   const std::string& key = "", LatencyPhase phase = LatencyPhase::kNone) {
    return PageUpstreamBatch{token, kind, {}, {{token, kind, value, key, phase}}};
  };
  PageUpstreamCredits credits;
  std::array<UpstreamPosition, 2> zero{};
  auto first = batch("a", "ordered", "data");
  expect(!credits.Submit(&first, 0), "data sent before initial admission");
  expect(credits.Progress(zero, 2), "initial credit rejected");
  expect(credits.Submit(&first, 0), "basic ordered slot unavailable");
  auto blocked = batch("a", "latest", "snapshot", "k");
  expect(!credits.Submit(&blocked, 1), "latest consumed finish reserve");
  auto finish = batch("a", "ordered", "", "k", LatencyPhase::kEnd);
  expect(credits.Submit(&finish, 2), "finish reserve unavailable");
  expect(credits.Expired(5000), "in-flight deadline not retained");
  auto forged = zero;
  forged[0] = {2, 999};
  expect(!credits.Progress(forged, 8) && credits.pending_items() == 2 && credits.capacity() == 2,
         "forged byte prefix changed credit");
  auto receipt = zero;
  receipt[0] = finish.end;
  expect(credits.Progress(receipt, 8) && credits.pending_items() == 0, "cumulative receipt failed");
  expect(credits.Progress(zero, 2) && credits.capacity() == 8 && credits.available() == 8,
         "delayed or duplicate receipt changed available credit");
  auto large = batch("a", "ordered", std::string(63 * 1024, 'A'));
  large.messages.push_back(large.messages.front());
  expect(!ValidUpstreamBatch(large), "oversized batch accepted");

  std::map<std::string, std::size_t> capacities;
  std::map<std::string, std::array<UpstreamPosition, 2>> consumed;
  PageUpstreamQueue queue([&](const std::string& token, const auto& positions, std::size_t capacity) {
    capacities[token] = capacity; consumed[token] = positions;
  });
  std::map<std::string, PageUpstreamCredits> senders;
  auto send = [&](const std::string& token, PageUpstreamBatch value, std::int64_t now) {
    auto& sender = senders[token];
    if (!sender.Progress(consumed[token], capacities[token]) || !sender.Submit(&value, now)) return false;
    return queue.Receive(std::move(value), now) == UpstreamReceive::kAccepted;
  };
  for (int index = 0; index < 12; ++index) {
    const auto token = std::to_string(index);
    expect(queue.Admit(token, token), "twelve basic pages not admitted");
    expect(capacities[token] >= 2, "basic page credit missing");
  }
  expect(queue.charged_items() == 64 && !queue.Admit("13", "13"), "process admission bound failed");
  std::vector<std::string> written;
  auto write = [&](const std::string& token, const PageUpstreamMessage& message) {
    if (token == "0") return UpstreamWrite::kBlocked;
    written.push_back(token + ":" + message.encoded_payload);
    return UpstreamWrite::kAccepted;
  };
  auto failed = [&](const std::string&, const char*) { ++failures; };
  expect(send("0", batch("0", "ordered", "blocked"), 0), "blocked page admission failed");
  expect(send("1", batch("1", "ordered", "normal"), 0), "other page admission failed");
  queue.Flush(1, write, failed);
  expect(written.size() == 1 && written[0] == "1:normal", "one page blocked another");
  expect(send("1", batch("1", "latest", "old", "k"), 10), "latest admission failed");
  expect(send("1", batch("1", "latest", "new", "k"), 20), "latest replacement failed");
  queue.Flush(21, write, failed);
  expect(written.back() == "1:new", "latest snapshot did not coalesce before ring");
  for (int index = 0; index < 30; ++index)
    send("2", batch("2", "ordered", std::string(100, 'A')), 30);
  expect(queue.queued_items() <= 16 + 1 && queue.inbox_items() <= 8,
         "paused native consumer exceeded per-page bounds");
  auto before = consumed["2"];
  queue.Flush(31, [](const auto&, const auto&) { return UpstreamWrite::kBlocked; }, failed);
  expect(consumed["2"] == before, "full next queue refunded an unadmitted batch");

  // Page identity loss alone cannot refund the old CEF window. The sealed
  // native prefix refunds unused permission, while still-unreceived data stays charged.
  std::array<UpstreamPosition, 2> final{};
  final[0] = {1, 4};
  queue.Retire("3");
  expect(queue.charged_items() == 64, "identity loss refunded unknown CEF content");
  expect(queue.Seal("3", final) && queue.charged_items() == 57,
         "sealed retirement did not retain exactly its unreceived item");
  auto old = batch("3", "ordered", "late"); old.end = final[0];
  expect(queue.Receive(old, 50) == UpstreamReceive::kAccepted && !queue.Contains("3") && queue.charged_items() == 56,
         "actual stale discard did not settle retirement");
  expect(queue.Admit("3", "new3"), "new page was not separately admitted");
  expect(consumed["new3"] == zero, "old page feedback credited the new page");

  PageUpstreamQueue retired([](const auto&, const auto&, auto) {});
  std::size_t generations = 0;
  while (retired.Admit("same", std::to_string(generations))) {
    retired.Retire(std::to_string(generations)); ++generations;
  }
  expect(retired.charged_items() <= 64 && generations <= 32 && generations > 0,
         "refresh reset the shared retirement budget");
  PageUpstreamQueue timestamps([](const auto&, const auto&, auto) {});
  expect(timestamps.Admit("page", "page"), "timestamp page admission failed");
  auto original = batch("page", "latest", "old", "key"); original.end = {1, 3}; original.deadline = 5000;
  auto replacement = batch("page", "latest", "new", "key"); replacement.end = {2, 6}; replacement.deadline = 9999;
  expect(timestamps.Receive(original, 0) == UpstreamReceive::kAccepted &&
         timestamps.Receive(replacement, 4999) == UpstreamReceive::kAccepted, "timestamp coalescing failed");
  bool timed_out = false;
  timestamps.Flush(5000, [](const auto&, const auto&) { return UpstreamWrite::kBlocked; },
      [&](const auto&, const char*) { timed_out = true; });
  expect(timed_out && timestamps.queued_items() == 0, "replacement reset original queue deadline");
  return failures + RunUpstreamProgressTests();
}

int RunUpstreamProgressTests() {
  using namespace nexus_web_helper;
  int failures = 0;
  auto expect = [&failures](bool value, const char* description) {
    if (!value) { ++failures; std::cerr << description << '\n'; }
  };
  auto failed = [&](const std::string&, const char*) { ++failures; };
  auto batch = [](const std::string& token, const std::string& kind, const std::string& value,
                   const std::string& key = "", LatencyPhase phase = LatencyPhase::kNone) {
    return PageUpstreamBatch{token, kind, {}, {{token, kind, value, key, phase}}};
  };
  std::array<UpstreamPosition, 2> zero{};
  PageUpstreamCredits routes;
  expect(routes.Progress(zero, 8), "route credit admission failed");
  auto ordered = batch("routes", "ordered", "ordered");
  auto latest = batch("routes", "latest", "latest", "key");
  expect(routes.Submit(&ordered, 0) && routes.Submit(&latest, 1), "separate-route submit failed");
  auto out_of_order = zero; out_of_order[1] = latest.end;
  expect(routes.Progress(out_of_order, 8) && routes.pending_items() == 1,
         "latest receipt incorrectly settled ordered flight");
  expect(routes.Progress(out_of_order, 8) && routes.pending_items() == 1, "duplicate receipt minted credit");
  out_of_order[0] = ordered.end;
  expect(routes.Progress(out_of_order, 8) && routes.pending_items() == 0, "independent prefixes did not settle");

  PageUpstreamQueue late_queue([](const auto&, const auto&, auto) {});
  expect(late_queue.Admit("late", "late"), "late page admission failed");
  auto expired = batch("late", "ordered", "expired"); expired.end = {1, 7}; expired.deadline = 5000;
  expect(late_queue.Receive(expired, 5000) == UpstreamReceive::kExpired && late_queue.queued_items() == 0,
         "late CEF arrival reset its original deadline");

  PageUpstreamQueue fair([](const auto&, const auto&, auto) {});
  for (const auto* token : {"a", "b"}) {
    expect(fair.Admit(token, token), "fair page admission failed");
    auto message = batch(token, "ordered", "first"); message.end = {1, 5}; message.deadline = 5000;
    expect(fair.Receive(message, 0) == UpstreamReceive::kAccepted, "fair first admission failed");
    message.messages[0].encoded_payload = "second"; message.end = {2, 11};
    expect(fair.Receive(message, 0) == UpstreamReceive::kAccepted, "fair second admission failed");
  }
  std::vector<std::string> owners;
  for (int round = 0; round < 2; ++round) {
    bool available = true;
    fair.Flush(1, [&](const std::string& token, const auto&) {
      if (!available) return UpstreamWrite::kBlocked;
      available = false; owners.push_back(token); return UpstreamWrite::kAccepted;
    }, failed);
  }
  expect(owners.size() == 2 && owners[0] != owners[1], "one ring slot starved the next page");
  PageUpstreamQueue quantum([](const auto&, const auto&, auto) {});
  expect(quantum.CanReserve(12) && !quantum.CanReserve(13), "pending admission bound failed");
  expect(quantum.Admit("rollback", "rollback") && quantum.CancelAdmission("rollback") &&
      quantum.pages() == 0 && quantum.charged_items() == 0, "unused admission did not roll back");
  for (int index = 0; index < 12; ++index) {
    const auto token = std::to_string(index);
    expect(quantum.Admit(token, token), "quantum page admission failed");
    auto message = batch(token, "ordered", std::string(63 * 1024, 'A'));
    message.end = {1, 63 * 1024}; message.deadline = 5000;
    expect(quantum.Receive(message, 0) == UpstreamReceive::kAccepted, "large legal item rejected");
    expect(!quantum.CancelAdmission(token), "in-flight page was incorrectly rolled back");
  }
  std::vector<std::string> turns;
  for (int turn = 0; turn < 3; ++turn) {
    std::size_t bytes = 0;
    quantum.Flush(1, [&](const std::string& token, const PageUpstreamMessage& message) {
      bytes += message.encoded_payload.size(); turns.push_back(token); return UpstreamWrite::kAccepted;
    }, failed);
    expect(bytes == 252 * 1024, "upstream byte quantum exceeded or stalled");
  }
  expect(turns.size() == 12 && quantum.queued_items() == 0, "large legal page starved");
  quantum.Retire("0");
  expect(quantum.charged_items() == 64, "retirement refunded unknown CEF credit");
  quantum.DestroySurface("0");
  expect(quantum.charged_items() == 56 && quantum.CanReserve(1), "destroyed endpoint retained CEF credit");
  return failures;
}
