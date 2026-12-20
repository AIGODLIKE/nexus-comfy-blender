#include "runtime/webui_event_outbox.h"

#include <utility>

#include "include/wrapper/cef_helpers.h"

namespace nexus_web_helper {
namespace {

constexpr int kPendingWebUIEventFlushDelayMs = 4;

}  // namespace

bool MacWebUIEventWriter::AppendWebUIEvent(
    const std::string& surface_id,
    const std::string& kind,
    const std::string& encoded_payload) {
  return event_sink_.AppendWebUIEvent(surface_id, kind, encoded_payload);
}

bool MacWebUIEventWriter::AppendBridgeEvent(
    const std::string& surface_id,
    const std::string& encoded_payload) {
  return event_sink_.WriteBridgeEvent(surface_id, encoded_payload);
}

bool MacWebUIEventWriter::LastAppendBlockedByBackpressure() const {
  return event_sink_.last_upstream_append_blocked_by_backpressure();
}

void MacWebUIEventWriter::RecordDroppedLossy() {
  event_sink_.RecordDroppedLossy();
}

void MacWebUIEventWriter::RecordDroppedLossless() {
  event_sink_.RecordDroppedLossless();
}

void MacWebUIEventWriter::RecordCoalescedLossy() {
  event_sink_.RecordCoalescedLossy();
}

WebUIEventOutbox::WebUIEventOutbox(EventSink& event_sink,
                                   IsQuitting is_quitting,
                                   PostDelayedFlush post_delayed_flush,
    WebUIEventQueue::TransmissionFailed failed)
    : writer_(event_sink),
      queue_(writer_, std::move(failed)),
      is_quitting_(std::move(is_quitting)),
      post_delayed_flush_(std::move(post_delayed_flush)) {}

bool WebUIEventOutbox::AppendWebUIEvent(
    const std::string& surface_id,
    const std::string& kind,
    const std::string& encoded_payload,
    const std::string& coalesce_key) {
  const bool accepted = queue_.AppendWebUIEvent(
      surface_id, kind, encoded_payload, coalesce_key);
  SchedulePendingWebUIEventFlush();
  return accepted;
}

bool WebUIEventOutbox::WriteBridgeEvent(
    const std::string& surface_id,
    const std::string& encoded_payload) {
  const bool accepted = queue_.AppendBridgeEvent(surface_id, encoded_payload);
  SchedulePendingWebUIEventFlush();
  return accepted;
}

void WebUIEventOutbox::ForgetSurface(const std::string& surface_id) {
  queue_.ForgetSurface(surface_id);
}

void WebUIEventOutbox::FlushPendingWebUIEvents() {
  CEF_REQUIRE_UI_THREAD();
  pending_webui_flush_scheduled_ = false;
  if (is_quitting_()) {
    return;
  }
  queue_.Flush();
  SchedulePendingWebUIEventFlush();
}

void WebUIEventOutbox::SchedulePendingWebUIEventFlush() {
  if (pending_webui_flush_scheduled_ || is_quitting_() ||
      !queue_.HasPending()) {
    return;
  }
  pending_webui_flush_scheduled_ = true;
  post_delayed_flush_(kPendingWebUIEventFlushDelayMs);
}

}  // namespace nexus_web_helper
