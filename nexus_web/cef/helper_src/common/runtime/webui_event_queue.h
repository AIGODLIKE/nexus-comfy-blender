#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_WEBUI_EVENT_QUEUE_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_WEBUI_EVENT_QUEUE_H_

#include <cstddef>
#include <chrono>
#include <deque>
#include <functional>
#include <map>
#include <string>
#include <utility>

namespace nexus_web_helper {

class WebUIEventWriter {
 public:
  virtual ~WebUIEventWriter() = default;
  virtual bool AppendWebUIEvent(const std::string& surface_id,
                                const std::string& kind,
                                const std::string& encoded_payload) = 0;
  virtual bool AppendBridgeEvent(const std::string& surface_id,
                                 const std::string& encoded_payload) = 0;
  virtual bool LastAppendBlockedByBackpressure() const = 0;
  virtual void RecordDroppedLossy() = 0;
  virtual void RecordDroppedLossless() = 0;
  virtual void RecordCoalescedLossy() = 0;
};

class WebUIEventQueue {
 public:
  using TransmissionFailed = std::function<void(const std::string&)>;
  WebUIEventQueue(WebUIEventWriter& writer, TransmissionFailed failed)
      : writer_(writer), failed_(std::move(failed)) {}

  bool AppendWebUIEvent(const std::string& surface_id,
                        const std::string& kind,
                        const std::string& encoded_payload,
                        const std::string& coalesce_key);
  bool AppendBridgeEvent(const std::string& surface_id,
                         const std::string& encoded_payload);
  void DiscardLatest(const std::string& surface, const std::string& key);
  void ForgetSurface(const std::string& surface_id);
  void Flush();
  void Clear();
  bool HasPending() const;
  bool HasReliablePending(const std::string& surface) const;

 private:
  struct PendingWebUIEvent {
    std::string surface_id;
    std::string kind;
    std::string encoded_payload;
    bool backpressure = false;
    std::chrono::steady_clock::time_point at = std::chrono::steady_clock::now();
  };

  bool QueueCoalescedWebUIEvent(const std::string& surface_id,
                                const std::string& kind,
                                const std::string& encoded_payload,
                                const std::string& coalesce_key);
  bool QueueReliableWebUIEvent(const std::string& surface_id,
                               const std::string& kind,
                               const std::string& encoded_payload);
  bool QueueLatestLossyWebUIEvent(
      const std::string& surface_id,
      const std::string& kind,
      const std::string& encoded_payload,
      std::map<std::string, PendingWebUIEvent>* pending_events);
  void FlushPendingWebUIEvents(
      std::map<std::string, PendingWebUIEvent>* pending_events);
  void FlushReliable();
  bool AppendWebUIEventDirect(const PendingWebUIEvent& event);
  bool Expired(const PendingWebUIEvent& event) const;

  WebUIEventWriter& writer_;
  TransmissionFailed failed_;
  std::deque<PendingWebUIEvent> pending_webui_reliable_events_;
  std::size_t pending_webui_reliable_bytes_ = 0;
  std::string last_reliable_surface_;
  std::map<std::string, PendingWebUIEvent> pending_bridge_events_;
  std::map<std::string, PendingWebUIEvent> pending_webui_browser_states_;
  std::map<std::string, PendingWebUIEvent> pending_webui_cursors_;
  std::map<std::string, PendingWebUIEvent> pending_webui_frame_ready_;
  std::map<std::string, PendingWebUIEvent> pending_webui_latest_;
};

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_HELPER_COMMON_RUNTIME_WEBUI_EVENT_QUEUE_H_
