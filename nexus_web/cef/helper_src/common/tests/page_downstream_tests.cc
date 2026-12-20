#include "common/runtime/page_downstream_queue.h"
#include <iostream>

int RunPageDownstreamTests() {
  using namespace nexus_web_helper;
  int failures = 0;
  auto expect = [&failures](bool value) { if (!value) { ++failures; std::cerr << "downstream credit contract failed\n"; } };
  auto data = [](const std::string& token, std::uint64_t end) {
    PageDataEnvelope value;
    value.context_token = token; value.document_id = "doc";
    value.creation_sequence = value.page_generation = value.helper_epoch = 1;
    value.deadline = 5000; value.delivery_end = end;
    value.messages.push_back({"host", "e30="});
    return value;
  };
  PageDownstreamQueue queue;
  expect(queue.CanReserve(12) && !queue.CanReserve(13));
  expect(queue.Admit("pending", data("pending", 1)) && queue.charged() == 2);
  expect(queue.CanReserve(11) && !queue.CanReserve(12));
  queue.Retire("pending");
  expect(queue.charged() == 0 && queue.pages().empty());
  expect(!queue.Submit("bad", data("bad", 2), 0) && queue.pages().empty());
  for (int page = 0; page < 12; ++page) expect(queue.Submit(std::to_string(page), data(std::to_string(page), 1), 0));
  expect(queue.charged() == 24 && !queue.Submit("extra", data("extra", 1), 0));
  for (int round = 1; round <= 7; ++round) {
    for (int page = 0; page < 6; ++page) {
      if (round == 1) queue.Sent(std::to_string(page));
      expect(queue.Submit(std::to_string(page), data(std::to_string(page), round + 1), 0));
      queue.Sent(std::to_string(page));
    }
  }
  for (int round = 2; round <= 6; ++round) expect(queue.Submit("6", data("6", round), 0));
  expect(queue.charged() == 64 && !queue.Submit("6", data("6", 7), 0));
  queue.RetireSurface("0");
  expect(queue.charged() == 64 && !queue.Submit("new", data("new", 1), 0));
  expect(queue.Submit("11", data("11", 2), 0));
  expect(queue.charged() == 64 && !queue.Submit("11", data("11", 3), 0));
  expect(queue.Consume("0", 2, 0));
  expect(queue.pages().at("0").consumed == 0);
  expect(queue.Consume("0", 1, 0) && queue.pages().at("0").consumed == 2);
  expect(!queue.Consume("0", 2, 0) && !queue.Consume("0", 1000, 0));
  expect(queue.charged() == 62 && queue.Submit("0", data("new", 1), 0));
  expect(queue.Consume("0", 8, 1));
  expect(queue.pages().at("new").active);
  expect(!queue.Submit("new", data("new", 2), 5000));
  expect(!queue.Expired(4999).size() && !queue.Expired(5000).empty());

  PageDownstreamQueue ordered;
  expect(ordered.Submit("a", data("a", 1), 0)); ordered.Sent("a");
  expect(ordered.Submit("a", data("a", 2), 0)); ordered.Sent("a");
  expect(ordered.Consume("a", 2, 0) && ordered.pages().at("a").consumed == 0);
  expect(ordered.Consume("a", 1, 1) && ordered.pages().at("a").consumed == 2);
  expect(ordered.pages().at("a").dispatched == 0);
  ordered.FeedbackPublished("a", 99);
  ordered.RetireSurface("a");
  expect(ordered.pages().size() == 1);
  ordered.FeedbackConsumed(98);
  expect(ordered.pages().size() == 1);
  ordered.FeedbackConsumed(99);
  expect(ordered.pages().empty());

  PageDownstreamQueue fair;
  expect(fair.Submit("a", data("a", 1), 0));
  expect(fair.Submit("a", data("a", 2), 0));
  expect(fair.Submit("b", data("b", 1), 0));
  expect(fair.Next() == "a"); fair.Sent("a");
  expect(fair.Next() == "b"); fair.Sent("b");
  expect(fair.Next() == "a"); fair.RetireSurface("a");
  expect(!fair.Pending("a") && fair.charged() == 4);
  expect(fair.Consume("a", 1, 2));
  expect(fair.pages().at("a").consumed == 2 && fair.pages().at("a").dispatched == 0);
  PageDownstreamQueue destroyed;
  expect(destroyed.Submit("closed", data("closed", 1), 0)); destroyed.Sent("closed");
  expect(destroyed.Submit("closed", data("closed", 2), 0)); destroyed.Sent("closed");
  destroyed.RetireSurface("closed");
  expect(destroyed.charged() == 2);
  destroyed.DestroySurface("closed");
  expect(destroyed.charged() == 0);
  expect(destroyed.pages().at("closed").consumed == 2);
  expect(destroyed.pages().at("closed").dispatched == 0);
  destroyed.FeedbackPublished("closed", 100);
  destroyed.FeedbackConsumed(100);
  expect(destroyed.pages().empty());
  return failures;
}
