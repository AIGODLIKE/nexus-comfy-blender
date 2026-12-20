#include "common/runtime/webui_event_queue.h"

#include <algorithm>
#include <set>
#include <utility>
#include <vector>

#include "common/contract/event_payload.h"

namespace nexus_web_helper {
bool WebUIEventQueue::HasReliablePending(const std::string& surface) const {
  for (const auto& event : pending_webui_reliable_events_)
    if (event.surface_id == surface) return true;
  return false;
}
namespace {

constexpr std::size_t kReliablePendingMaxEvents = 32;
constexpr std::size_t kReliablePendingMaxBytes = 2 * 1024 * 1024;

bool LatestPageMessageKey(const std::string& surface_id,
                                 const std::string& kind,
                                 const std::string& coalesce_key,
                                 std::string* key) {
  if (kind != "latest" || coalesce_key.empty()) {
    return false;
  }
  *key = surface_id + '\0' + coalesce_key;
  return true;
}

bool ReliableWebUIEventKind(const std::string& kind) {
  return kind == "context_created" || kind == "context_released" ||
         kind == "ordered" || kind == "text_focus" ||
         kind == "popup_rect" ||
         kind == "resource_reject" || kind == "page_translation";
}

std::size_t PendingEventBytes(const std::string& surface_id,
                              const std::string& kind,
                              const std::string& payload) {
  return surface_id.size() + kind.size() + payload.size();
}

}  // namespace

bool WebUIEventQueue::AppendWebUIEvent(
    const std::string& surface_id,
    const std::string& kind,
    const std::string& encoded_payload,
    const std::string& coalesce_key) {
  if (surface_id.empty() || kind.empty() || encoded_payload.empty()) {
    return false;
  }
  if (kind == "latest" && !coalesce_key.empty()) {
    return QueueCoalescedWebUIEvent(surface_id, kind, encoded_payload, coalesce_key);
  }
  if (kind == "frame_ready") {
    return QueueLatestLossyWebUIEvent(surface_id, kind, encoded_payload,
                                      &pending_webui_frame_ready_);
  }
  if (kind == "cursor") {
    return QueueLatestLossyWebUIEvent(surface_id, kind, encoded_payload,
                                      &pending_webui_cursors_);
  }
  if (kind == "browser_state") {
    return QueueLatestLossyWebUIEvent(surface_id, kind, encoded_payload,
                                      &pending_webui_browser_states_);
  }
  if (ReliableWebUIEventKind(kind)) {
    PendingWebUIEvent event{surface_id, kind, encoded_payload};
    if (!HasReliablePending(surface_id)) {
      if (AppendWebUIEventDirect(event)) return true;
      if (!writer_.LastAppendBlockedByBackpressure()) return false;
    }
    return QueueReliableWebUIEvent(surface_id, kind, encoded_payload);
  }
  return writer_.AppendWebUIEvent(surface_id, kind, encoded_payload);
}

bool WebUIEventQueue::AppendBridgeEvent(
    const std::string& surface_id,
    const std::string& encoded_payload) {
  const auto old = pending_bridge_events_.find(surface_id);
  if (old != pending_bridge_events_.end() && Expired(old->second)) {
    failed_(surface_id); ForgetSurface(surface_id); return false;
  }
  if (writer_.AppendBridgeEvent(surface_id, encoded_payload)) {
    if (old != pending_bridge_events_.end()) {
      writer_.RecordDroppedLossy();
      pending_bridge_events_.erase(old);
    }
    return true;
  }
  if (surface_id.empty() || encoded_payload.empty()) {
    return false;
  }
  if (!writer_.LastAppendBlockedByBackpressure()) return false;
  PendingWebUIEvent event{surface_id, "ime_viewport_rect", encoded_payload,
                          writer_.LastAppendBlockedByBackpressure()};
  const auto pending = pending_bridge_events_.find(surface_id);
  if (pending != pending_bridge_events_.end() &&
      pending->second.backpressure) {
    writer_.RecordDroppedLossy();
  }
  if (pending != pending_bridge_events_.end()) event.at = pending->second.at;
  pending_bridge_events_[surface_id] = std::move(event);
  return true;
}

void WebUIEventQueue::DiscardLatest(const std::string& surface, const std::string& key) {
  pending_webui_latest_.erase(surface + '\0' + key);
}

void WebUIEventQueue::ForgetSurface(const std::string& surface_id) {
  for (auto event = pending_webui_reliable_events_.begin();
       event != pending_webui_reliable_events_.end();) {
    if (event->surface_id != surface_id) {
      ++event;
      continue;
    }
    pending_webui_reliable_bytes_ -= PendingEventBytes(
        event->surface_id, event->kind, event->encoded_payload);
    event = pending_webui_reliable_events_.erase(event);
  }
  pending_bridge_events_.erase(surface_id);
  pending_webui_browser_states_.erase(surface_id);
  pending_webui_cursors_.erase(surface_id);
  pending_webui_frame_ready_.erase(surface_id);
  for (auto event = pending_webui_latest_.begin();
       event != pending_webui_latest_.end();) {
    if (event->second.surface_id == surface_id) {
      event = pending_webui_latest_.erase(event);
    } else {
      ++event;
    }
  }
}

void WebUIEventQueue::FlushReliable() {
  std::set<std::string> unique;
  for (const auto& event : pending_webui_reliable_events_) unique.insert(event.surface_id);
  std::vector<std::string> surfaces(unique.begin(), unique.end());
  std::rotate(surfaces.begin(),
              std::upper_bound(surfaces.begin(), surfaces.end(), last_reliable_surface_),
              surfaces.end());
  std::set<std::string> blocked;
  // Each surface owns at most four queued reliable events.
  for (int round = 0; round < 4; ++round) {
    for (const auto& surface : surfaces) {
      if (blocked.count(surface)) continue;
      const auto found = std::find_if(pending_webui_reliable_events_.begin(),
          pending_webui_reliable_events_.end(),
          [&surface](const PendingWebUIEvent& event) { return event.surface_id == surface; });
      if (found == pending_webui_reliable_events_.end()) continue;
      const PendingWebUIEvent event = *found;
      if (!Expired(event)) {
        if (AppendWebUIEventDirect(event)) {
          pending_webui_reliable_bytes_ -= PendingEventBytes(
              event.surface_id, event.kind, event.encoded_payload);
          pending_webui_reliable_events_.erase(found);
          last_reliable_surface_ = surface;
          continue;
        }
        if (writer_.LastAppendBlockedByBackpressure()) {
          blocked.insert(surface);
          continue;
        }
      }
      blocked.insert(surface);
      failed_(surface);
      ForgetSurface(surface);
    }
  }
}

void WebUIEventQueue::Flush() {
  FlushReliable();

  std::map<std::string, PendingWebUIEvent> bridge_events;
  bridge_events.swap(pending_bridge_events_);
  for (const auto& item : bridge_events) {
    PendingWebUIEvent event = item.second;
    if (Expired(event)) { failed_(event.surface_id); ForgetSurface(event.surface_id); continue; }
    if (!writer_.AppendBridgeEvent(event.surface_id, event.encoded_payload)) {
      if (!writer_.LastAppendBlockedByBackpressure()) {
        failed_(event.surface_id);
        ForgetSurface(event.surface_id);
        continue;
      }
      event.backpressure = writer_.LastAppendBlockedByBackpressure();
      pending_bridge_events_[item.first] = std::move(event);
    }
  }
  FlushPendingWebUIEvents(&pending_webui_browser_states_);
  FlushPendingWebUIEvents(&pending_webui_cursors_);
  FlushPendingWebUIEvents(&pending_webui_frame_ready_);
  FlushPendingWebUIEvents(&pending_webui_latest_);
}

void WebUIEventQueue::Clear() {
  pending_webui_reliable_events_.clear();
  pending_webui_reliable_bytes_ = 0;
  last_reliable_surface_.clear();
  pending_bridge_events_.clear();
  pending_webui_browser_states_.clear();
  pending_webui_cursors_.clear();
  pending_webui_frame_ready_.clear();
  pending_webui_latest_.clear();
}

bool WebUIEventQueue::HasPending() const {
  return !pending_webui_reliable_events_.empty() ||
         !pending_bridge_events_.empty() ||
         !pending_webui_browser_states_.empty() ||
         !pending_webui_cursors_.empty() ||
         !pending_webui_frame_ready_.empty() ||
         !pending_webui_latest_.empty();
}

bool WebUIEventQueue::QueueCoalescedWebUIEvent(
    const std::string& surface_id,
    const std::string& kind,
    const std::string& encoded_payload,
    const std::string& coalesce_key) {
  std::string key;
  if (!LatestPageMessageKey(surface_id, kind, coalesce_key, &key)) {
    return false;
  }
  const auto pending = pending_webui_latest_.find(key);
  if (pending != pending_webui_latest_.end() && Expired(pending->second)) {
    failed_(surface_id); ForgetSurface(surface_id); return false;
  }
  const auto at = pending == pending_webui_latest_.end() ? std::chrono::steady_clock::now() : pending->second.at;
  if (pending != pending_webui_latest_.end()) {
    if (pending->second.backpressure) {
      writer_.RecordDroppedLossy();
    } else {
      writer_.RecordCoalescedLossy();
    }
    pending_webui_latest_.erase(pending);
  }
  PendingWebUIEvent event{surface_id, kind, encoded_payload};
  event.at = at;
  if (!pending_webui_reliable_events_.empty() || !AppendWebUIEventDirect(event)) {
    if (pending_webui_reliable_events_.empty() && !writer_.LastAppendBlockedByBackpressure()) return false;
    event.backpressure = true;
    pending_webui_latest_[key] = std::move(event);
  }
  return true;
}

bool WebUIEventQueue::QueueReliableWebUIEvent(
    const std::string& surface_id,
    const std::string& kind,
    const std::string& encoded_payload) {
  PendingWebUIEvent event{surface_id, kind, encoded_payload};
  const std::size_t event_bytes =
      PendingEventBytes(surface_id, kind, encoded_payload);
  std::size_t page_count=0;
  for(const auto& pending:pending_webui_reliable_events_) if(pending.surface_id==surface_id) ++page_count;
  if (page_count >= 4 || pending_webui_reliable_events_.size() >= kReliablePendingMaxEvents ||
      event_bytes > kReliablePendingMaxBytes - pending_webui_reliable_bytes_) {
    writer_.RecordDroppedLossless();
    return false;
  }
  pending_webui_reliable_events_.push_back(std::move(event));
  pending_webui_reliable_bytes_ += event_bytes;
  return true;
}

bool WebUIEventQueue::QueueLatestLossyWebUIEvent(
    const std::string& surface_id,
    const std::string& kind,
    const std::string& encoded_payload,
    std::map<std::string, PendingWebUIEvent>* pending_events) {
  const auto pending = pending_events->find(surface_id);
  if (pending != pending_events->end() && Expired(pending->second)) {
    failed_(surface_id); ForgetSurface(surface_id); return false;
  }
  PendingWebUIEvent event{surface_id, kind, encoded_payload};
  const bool appended = AppendWebUIEventDirect(event);
  if (!appended && !writer_.LastAppendBlockedByBackpressure()) return false;
  if (pending != pending_events->end()) {
    event.at = pending->second.at;
    if (pending->second.backpressure) {
      writer_.RecordDroppedLossy();
    } else {
      writer_.RecordCoalescedLossy();
    }
    pending_events->erase(pending);
  }
  if (!appended) {
    event.backpressure = writer_.LastAppendBlockedByBackpressure();
    (*pending_events)[surface_id] = std::move(event);
  }
  return true;
}

void WebUIEventQueue::FlushPendingWebUIEvents(
    std::map<std::string, PendingWebUIEvent>* pending_events) {
  std::map<std::string, PendingWebUIEvent> events;
  events.swap(*pending_events);
  std::set<std::string> failed;
  for (const auto& item : events) {
    PendingWebUIEvent event = item.second;
    if (failed.count(event.surface_id)) continue;
    if (Expired(event)) {
      failed.insert(event.surface_id); failed_(event.surface_id); ForgetSurface(event.surface_id); continue;
    }
    if (!AppendWebUIEventDirect(event)) {
      if (!writer_.LastAppendBlockedByBackpressure()) {
        failed.insert(event.surface_id);
        failed_(event.surface_id);
        ForgetSurface(event.surface_id);
        continue;
      }
      event.backpressure = writer_.LastAppendBlockedByBackpressure();
      (*pending_events)[item.first] = std::move(event);
    }
  }
}

bool WebUIEventQueue::AppendWebUIEventDirect(
    const PendingWebUIEvent& event) {
  return writer_.AppendWebUIEvent(event.surface_id, event.kind,
                                  event.encoded_payload);
}

bool WebUIEventQueue::Expired(const PendingWebUIEvent& event) const {
  return std::chrono::steady_clock::now()-event.at >= std::chrono::seconds(5);
}

}  // namespace nexus_web_helper
