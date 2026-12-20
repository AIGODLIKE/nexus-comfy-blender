#ifndef CEF_TESTS_NEXUS_CEF_PROBE_SURFACE_MACOS_FRAME_TRANSPORT_H_
#define CEF_TESTS_NEXUS_CEF_PROBE_SURFACE_MACOS_FRAME_TRANSPORT_H_

#include <cstdint>
#include <functional>
#include <string>

#include "include/cef_base.h"
#include "contract/helper_config.h"

#if defined(OS_MAC)
#include <mach/mach.h>
#include "nexus_web_frame_broker_client.h"
#include "nexus_web_macos_resource.h"
#endif

struct FrameTransportCounters {
  uint64_t delivered = 0;
  uint64_t replaced_pending = 0;
  uint64_t send_timeouts = 0;
  uint64_t route_failures = 0;
  uint64_t retries = 0;
};

class MacOSFrameTransport : public CefBaseRefCounted {
 public:
  using FrameReadyCallback = std::function<void(std::uint32_t sequence)>;

  MacOSFrameTransport(FrameChannelConfig frame_channel,
                      FrameReadyCallback frame_ready_callback);

  bool FrameTransportEnabled() const;
  FrameTransportCounters counters() const;
  void Close();
  void SendAcceleratedFrame(void* surface,
                            int width,
                            int height,
                            int paint_count);

 private:
  ~MacOSFrameTransport() override;

#if defined(OS_MAC)
  struct PendingFrame {
    nexus_web::macos::MachSendRight surface_port;
    uint32_t sequence = 0;
    uint32_t width = 0;
    uint32_t height = 0;
    uint32_t bytes_per_row = 0;
    uint32_t pixel_format = 0;
    uint32_t paint_count = 0;
  };

  bool ResolveServerPort();
  bool QueueLatestFrame(void* surface,
                        int width,
                        int height,
                        int paint_count);
  bool TrySendPending();
  void ScheduleRetry();
  void RetryPending(uint64_t generation);
  void ReleasePendingFrame();
  void CloseMachPort();

  PendingFrame pending_;
  nexus_web::macos::MachSendRight mach_server_port_;
  NexusWebFrameBrokerResolver resolver_ = nullptr;
  int retry_attempt_ = 0;
  bool retry_scheduled_ = false;
  bool closed_ = false;
  uint64_t generation_ = 1;
#endif

  FrameChannelConfig frame_channel_;
  FrameReadyCallback frame_ready_callback_;
  unsigned int mach_sequence_ = 0;
  FrameTransportCounters counters_;

  IMPLEMENT_REFCOUNTING(MacOSFrameTransport);
  DISALLOW_COPY_AND_ASSIGN(MacOSFrameTransport);
};

#endif  // CEF_TESTS_NEXUS_CEF_PROBE_SURFACE_MACOS_FRAME_TRANSPORT_H_
