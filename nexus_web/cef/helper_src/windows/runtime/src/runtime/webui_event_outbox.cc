#include "runtime/webui_event_outbox.h"

#include <utility>

#include "common/contract/event_payload.h"
#include "include/wrapper/cef_helpers.h"

namespace nexus_web_helper {
namespace {

constexpr int kPendingWebUIEventFlushDelayMs = 4;

}  // namespace

bool WindowsWebUIEventWriter::AppendWebUIEvent(
    const std::string& surface_id,
    const std::string& kind,
    const std::string& encoded_payload) {
  return upstream_sink_.AppendWebUIEvent(surface_id, kind, encoded_payload);
}

bool WindowsWebUIEventWriter::AppendBridgeEvent(
    const std::string& surface_id,
    const std::string& encoded_payload) {
  return upstream_sink_.AppendBridgeEvent(surface_id, encoded_payload);
}

bool WindowsWebUIEventWriter::LastAppendBlockedByBackpressure() const {
  return upstream_sink_.last_append_blocked_by_backpressure();
}

void WindowsWebUIEventWriter::RecordDroppedLossy() {
  upstream_sink_.RecordDroppedLossy();
}

void WindowsWebUIEventWriter::RecordDroppedLossless() {
  upstream_sink_.RecordDroppedLossless();
}

void WindowsWebUIEventWriter::RecordCoalescedLossy() {
  upstream_sink_.RecordCoalescedLossy();
}

WebUIEventOutbox::WebUIEventOutbox(
    UpstreamEventSink& upstream_sink,
    IsFinished is_finished,
    PostDelayedFlush post_delayed_flush,
    WebUIEventQueue::TransmissionFailed failed)
    : writer_(upstream_sink),
      queue_(writer_, std::move(failed)),
      is_finished_(std::move(is_finished)),
      post_delayed_flush_(std::move(post_delayed_flush)) {}

bool WebUIEventOutbox::AppendWebUIEvent(
    const std::string& surface_id,
    const std::string& kind,
    const std::string& encoded_payload) {
  if (stopped_ || is_finished_()) {
    return false;
  }
  const bool accepted = queue_.AppendWebUIEvent(
      surface_id, kind, encoded_payload, {});
  SchedulePendingWebUIEventFlush();
  return accepted;
}

bool WebUIEventOutbox::AppendBridgeEvent(
    const std::string& surface_id,
    const std::string& encoded_payload) {
  if (stopped_ || is_finished_()) {
    return false;
  }
  const bool accepted = queue_.AppendBridgeEvent(surface_id, encoded_payload);
  SchedulePendingWebUIEventFlush();
  return accepted;
}

void WebUIEventOutbox::ForgetSurface(const std::string& surface_id) {
  queue_.ForgetSurface(surface_id);
}

void WebUIEventOutbox::Flush() {
  CEF_REQUIRE_UI_THREAD();
  pending_webui_flush_scheduled_ = false;
  if (stopped_ || is_finished_()) {
    return;
  }
  queue_.Flush();
  SchedulePendingWebUIEventFlush();
}

void WebUIEventOutbox::Flush(unsigned int generation) {
  if (generation == generation_) {
    Flush();
  }
}

void WebUIEventOutbox::Stop() {
  if (stopped_) {
    return;
  }
  stopped_ = true;
  ++generation_;
  pending_webui_flush_scheduled_ = false;
  queue_.Clear();
}

void WebUIEventOutbox::SchedulePendingWebUIEventFlush() {
  if (pending_webui_flush_scheduled_ || stopped_ || is_finished_() ||
      !queue_.HasPending()) {
    return;
  }
  pending_webui_flush_scheduled_ = true;
  post_delayed_flush_(generation_, kPendingWebUIEventFlushDelayMs);
}

}  // namespace nexus_web_helper
