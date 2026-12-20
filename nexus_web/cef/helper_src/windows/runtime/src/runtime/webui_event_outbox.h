#ifndef NEXUS_WEB_UI_RUNTIME_RUNTIME_WEBUI_EVENT_OUTBOX_H_
#define NEXUS_WEB_UI_RUNTIME_RUNTIME_WEBUI_EVENT_OUTBOX_H_

#include <functional>
#include <string>

#include "common/runtime/webui_event_queue.h"
#include "runtime/upstream_event_sink.h"

namespace nexus_web_helper {

class WindowsWebUIEventWriter final : public WebUIEventWriter {
 public:
  explicit WindowsWebUIEventWriter(UpstreamEventSink& upstream_sink)
      : upstream_sink_(upstream_sink) {}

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
  UpstreamEventSink& upstream_sink_;
};

class WebUIEventOutbox {
 public:
  using IsFinished = std::function<bool()>;
  using PostDelayedFlush = std::function<void(unsigned int generation,
                                              int delay_ms)>;

  WebUIEventOutbox(UpstreamEventSink& upstream_sink,
                   IsFinished is_finished,
                   PostDelayedFlush post_delayed_flush,
                   WebUIEventQueue::TransmissionFailed failed);

  bool AppendWebUIEvent(const std::string& surface_id,
                        const std::string& kind,
                        const std::string& encoded_payload);
  bool AppendBridgeEvent(const std::string& surface_id,
                         const std::string& encoded_payload);
  void ForgetSurface(const std::string& surface_id);
  void Flush();
  void Flush(unsigned int generation);
  void Stop();
  bool HasReliablePending(const std::string& surface) const { return queue_.HasReliablePending(surface); }

 private:
  void SchedulePendingWebUIEventFlush();

  WindowsWebUIEventWriter writer_;
  WebUIEventQueue queue_;
  IsFinished is_finished_;
  PostDelayedFlush post_delayed_flush_;
  bool pending_webui_flush_scheduled_ = false;
  bool stopped_ = false;
  unsigned int generation_ = 0;
};

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_UI_RUNTIME_RUNTIME_WEBUI_EVENT_OUTBOX_H_
