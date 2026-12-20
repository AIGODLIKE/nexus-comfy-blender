#ifndef NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_WEBUI_EVENT_OUTBOX_H_
#define NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_WEBUI_EVENT_OUTBOX_H_

#include <functional>
#include <string>

#include "common/runtime/webui_event_queue.h"
#include "runtime/event_sink.h"

namespace nexus_web_helper {

class MacWebUIEventWriter final : public WebUIEventWriter {
 public:
  explicit MacWebUIEventWriter(EventSink& event_sink)
      : event_sink_(event_sink) {}

  bool AppendWebUIEvent(const std::string& surface_id,
                        const std::string& kind,
                        const std::string& encoded_payload) override;
  bool AppendBridgeEvent(const std::string& surface_id,
                         const std::string& encoded_payload) override;
  bool LastAppendBlockedByBackpressure() const override;
  void RecordDroppedLossy() override;
  void RecordDroppedLossless() override;
  void RecordCoalescedLossy() override;

 private:
  EventSink& event_sink_;
};

class WebUIEventOutbox {
 public:
  using IsQuitting = std::function<bool()>;
  using PostDelayedFlush = std::function<void(int delay_ms)>;

  WebUIEventOutbox(EventSink& event_sink,
                   IsQuitting is_quitting,
                   PostDelayedFlush post_delayed_flush,
                   WebUIEventQueue::TransmissionFailed failed);

  bool AppendWebUIEvent(const std::string& surface_id,
                        const std::string& kind,
                        const std::string& encoded_payload,
                        const std::string& coalesce_key);
  bool WriteBridgeEvent(const std::string& surface_id,
                        const std::string& encoded_payload);
  bool HasReliablePending(const std::string& surface) const { return queue_.HasReliablePending(surface); }
  void ForgetSurface(const std::string& surface_id);
  void FlushPendingWebUIEvents();

 private:
  void SchedulePendingWebUIEventFlush();

  MacWebUIEventWriter writer_;
  WebUIEventQueue queue_;
  IsQuitting is_quitting_;
  PostDelayedFlush post_delayed_flush_;
  bool pending_webui_flush_scheduled_ = false;
};

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_WEBUI_EVENT_OUTBOX_H_
