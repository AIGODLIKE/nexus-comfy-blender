#include "surface/macos_frame_transport.h"

#include <algorithm>
#include <cstdint>
#include <cstring>
#include <utility>

#if defined(OS_MAC)
#include <IOSurface/IOSurface.h>

#include "nexus_web_frame_broker_client.h"
#endif

#include "include/base/cef_callback.h"
#include "include/cef_task.h"
#include "include/wrapper/cef_closure_task.h"
#include "include/wrapper/cef_helpers.h"
#include "contract/frame_protocol.h"

namespace {

constexpr int kRetryDelaysMs[] = {1, 2, 4, 8, 16};
constexpr int kRetryDelayCount = 5;

}  // namespace

MacOSFrameTransport::MacOSFrameTransport(FrameChannelConfig frame_channel,
                                         FrameReadyCallback frame_ready_callback)
    : frame_channel_(std::move(frame_channel)),
      frame_ready_callback_(std::move(frame_ready_callback)) {
}

MacOSFrameTransport::~MacOSFrameTransport() {
  Close();
}

bool MacOSFrameTransport::FrameTransportEnabled() const {
  return frame_channel_.transport == "macos_xpc" &&
         !frame_channel_.broker_service.empty() &&
         !frame_channel_.channel_id.empty() &&
         !frame_channel_.auth_token.empty();
}

FrameTransportCounters MacOSFrameTransport::counters() const {
  return counters_;
}

void MacOSFrameTransport::Close() {
#if defined(OS_MAC)
  if (closed_) {
    return;
  }
  closed_ = true;
  ++generation_;
  retry_scheduled_ = false;
  ReleasePendingFrame();
  CloseMachPort();
#endif
}

void MacOSFrameTransport::SendAcceleratedFrame(void* surface,
                                               int width,
                                               int height,
                                               int paint_count) {
#if defined(OS_MAC)
  CEF_REQUIRE_UI_THREAD();
  if (closed_ || !FrameTransportEnabled() || !surface) {
    return;
  }
  QueueLatestFrame(surface, width, height, paint_count);
#else
  (void)surface;
  (void)width;
  (void)height;
  (void)paint_count;
#endif
}

#if defined(OS_MAC)
bool MacOSFrameTransport::ResolveServerPort() {
  if (mach_server_port_) {
    return true;
  }
  NexusWebFrameBrokerSlotIdentity identity = {};
  identity.broker_service = frame_channel_.broker_service.c_str();
  identity.channel_id = frame_channel_.channel_id.c_str();
  identity.auth_token = frame_channel_.auth_token.c_str();
  identity.runtime_id = "";
  identity.helper_key = "";
  identity.session_id = "";
  identity.surface_slot_index = 0;
  identity.slot_index = 0;
  char broker_message[256] = {};
  if (!resolver_) {
    const int begin_status = nexus_web_frame_broker_resolve_slot_async(
        &identity, &resolver_, broker_message, sizeof(broker_message));
    if (begin_status == NEXUS_WEB_FRAME_BROKER_TERMINAL) {
      ++counters_.route_failures;
      return false;
    }
  }
  mach_port_t resolved_port = MACH_PORT_NULL;
  const int lookup_status = nexus_web_frame_broker_resolver_poll(
      resolver_, &resolved_port, broker_message, sizeof(broker_message));
  if (lookup_status == NEXUS_WEB_FRAME_BROKER_PENDING) {
    return false;
  }
  nexus_web_frame_broker_resolver_close(&resolver_);
  nexus_web::macos::MachSendRight candidate(resolved_port);
  if (lookup_status != NEXUS_WEB_FRAME_BROKER_COMPLETE || !candidate) {
    ++counters_.route_failures;
    return false;
  }
  mach_server_port_ = std::move(candidate);
  return true;
}

bool MacOSFrameTransport::QueueLatestFrame(void* surface_ptr,
                                          int width,
                                          int height,
                                          int paint_count) {
  IOSurfaceRef surface = reinterpret_cast<IOSurfaceRef>(surface_ptr);
  if (!surface || width <= 0 || height <= 0) {
    return false;
  }
  mach_port_t surface_port = IOSurfaceCreateMachPort(surface);
  if (surface_port == MACH_PORT_NULL) {
    ++counters_.route_failures;
    return false;
  }
  if (pending_.surface_port) {
    ++counters_.replaced_pending;
    ReleasePendingFrame();
  }
  ++mach_sequence_;
  pending_.surface_port.Reset(surface_port);
  pending_.sequence = static_cast<uint32_t>(mach_sequence_);
  pending_.width = static_cast<uint32_t>(width);
  pending_.height = static_cast<uint32_t>(height);
  pending_.bytes_per_row =
      static_cast<uint32_t>(IOSurfaceGetBytesPerRow(surface));
  pending_.pixel_format = static_cast<uint32_t>(IOSurfaceGetPixelFormat(surface));
  pending_.paint_count = static_cast<uint32_t>(paint_count);
  retry_attempt_ = 0;
  if (TrySendPending()) {
    return true;
  }
  ScheduleRetry();
  return false;
}

bool MacOSFrameTransport::TrySendPending() {
  CEF_REQUIRE_UI_THREAD();
  if (closed_ || !pending_.surface_port) {
    return false;
  }
  if (!ResolveServerPort()) {
    return false;
  }

  NexusIOSurfaceMachMessage message;
  std::memset(&message, 0, sizeof(message));
  message.header.msgh_bits =
      MACH_MSGH_BITS_COMPLEX | MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND, 0);
  message.header.msgh_size = sizeof(message);
  message.header.msgh_remote_port = mach_server_port_.get();
  message.header.msgh_local_port = MACH_PORT_NULL;
  message.header.msgh_id = kNexusIOSurfaceMachMsgId;
  message.body.msgh_descriptor_count = 1;
  message.surface_port.name = pending_.surface_port.get();
  message.surface_port.disposition = MACH_MSG_TYPE_COPY_SEND;
  message.surface_port.type = MACH_MSG_PORT_DESCRIPTOR;
  message.sequence = pending_.sequence;
  message.width = pending_.width;
  message.height = pending_.height;
  message.bytes_per_row = pending_.bytes_per_row;
  message.pixel_format = pending_.pixel_format;
  message.paint_count = pending_.paint_count;

  const mach_msg_return_t send_result = mach_msg(
      &message.header, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(message), 0,
      MACH_PORT_NULL, 0, MACH_PORT_NULL);
  if (send_result == MACH_MSG_SUCCESS) {
    const std::uint32_t delivered_sequence = pending_.sequence;
    pending_.surface_port.Reset();
    retry_attempt_ = 0;
    ++counters_.delivered;
    if (frame_ready_callback_) {
      frame_ready_callback_(delivered_sequence);
    }
    return true;
  }
  const mach_msg_return_t base_result = send_result & ~MACH_MSG_MASK;
  if (base_result == MACH_SEND_TIMED_OUT ||
      base_result == MACH_SEND_INVALID_DEST ||
      base_result == MACH_SEND_INTERRUPTED) {
    // These are the recoverable pseudo-receive results used by libsyscall's
    // own Mach server loop. Destroying this fixed-shape COPY_SEND attempt only
    // releases rights actually returned in the attempt buffer; the stable
    // pending IOSurface right remains independently owned above.
    mach_msg_destroy(&message.header);
  }
  if (base_result == MACH_SEND_TIMED_OUT) {
    ++counters_.send_timeouts;
    return false;
  }
  ++counters_.route_failures;
  CloseMachPort();
  if (base_result != MACH_SEND_INVALID_DEST &&
      base_result != MACH_SEND_INTERRUPTED) {
    // Other failures may have been partially consumed by the kernel. The
    // attempt is not inspected or destroyed; discard only our independent
    // original pending right and wait for a newer frame.
    ReleasePendingFrame();
  }
  return false;
}

void MacOSFrameTransport::ScheduleRetry() {
  if (closed_ || retry_scheduled_ || !pending_.surface_port) {
    return;
  }
  const int index = std::min(retry_attempt_, kRetryDelayCount - 1);
  const int delay_ms = kRetryDelaysMs[index];
  retry_attempt_ = std::min(retry_attempt_ + 1, kRetryDelayCount - 1);
  retry_scheduled_ = true;
  const uint64_t generation = generation_;
  CefPostDelayedTask(
      TID_UI,
      base::BindOnce(&MacOSFrameTransport::RetryPending,
                     CefRefPtr<MacOSFrameTransport>(this), generation),
      delay_ms);
}

void MacOSFrameTransport::RetryPending(uint64_t generation) {
  CEF_REQUIRE_UI_THREAD();
  retry_scheduled_ = false;
  if (closed_ || generation != generation_ ||
      !pending_.surface_port) {
    return;
  }
  ++counters_.retries;
  if (!TrySendPending()) {
    ScheduleRetry();
  }
}

void MacOSFrameTransport::ReleasePendingFrame() {
  pending_.surface_port.Reset();
}

void MacOSFrameTransport::CloseMachPort() {
  nexus_web_frame_broker_resolver_close(&resolver_);
  mach_server_port_.Reset();
}
#endif
