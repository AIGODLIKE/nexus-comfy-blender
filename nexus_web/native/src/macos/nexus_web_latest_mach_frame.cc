#include "nexus_web_latest_mach_frame.h"
#include "nexus_web_macos_resource.h"

#include <algorithm>

namespace {

constexpr mach_msg_id_t kNexusIOSurfaceMachMsgId = 0x4E584946;
constexpr uint32_t kMaxDrainFrames = 64;

struct NexusIOSurfaceMachMessage {
  mach_msg_header_t header;
  mach_msg_body_t body;
  mach_msg_port_descriptor_t surface_port;
  uint32_t sequence;
  uint32_t width;
  uint32_t height;
  uint32_t bytes_per_row;
  uint32_t pixel_format;
  uint32_t paint_count;
};

struct NexusIOSurfaceMachReceiveBuffer {
  NexusIOSurfaceMachMessage message;
  mach_msg_max_trailer_t trailer;
  uint8_t padding[512];
};

}  // namespace

int nexus_web_receive_latest_mach_frame(
    mach_port_t receive_port,
    NexusWebLatestMachFrame* frame) {
  if (!frame || receive_port == MACH_PORT_NULL) {
    return NEXUS_WEB_LATEST_MACH_FRAME_STATUS_FAILED;
  }
  *frame = {};
  nexus_web::macos::MachSendRight latest_surface;
  mach_port_status_t port_status = {};
  mach_msg_type_number_t status_count = MACH_PORT_RECEIVE_STATUS_COUNT;
  const kern_return_t status_result = mach_port_get_attributes(
      mach_task_self(), receive_port, MACH_PORT_RECEIVE_STATUS,
      reinterpret_cast<mach_port_info_t>(&port_status), &status_count);
  if (status_result != KERN_SUCCESS) {
    frame->error_code = status_result;
    return NEXUS_WEB_LATEST_MACH_FRAME_STATUS_FAILED;
  }
  frame->queued_at_start = static_cast<uint32_t>(port_status.mps_msgcount);
  const uint32_t receive_limit =
      std::min(frame->queued_at_start, kMaxDrainFrames);
  for (uint32_t index = 0; index < receive_limit; ++index) {
    NexusIOSurfaceMachReceiveBuffer buffer = {};
    const mach_msg_return_t receive_result = mach_msg(
        &buffer.message.header, MACH_RCV_MSG | MACH_RCV_TIMEOUT, 0,
        sizeof(buffer), receive_port, 0, MACH_PORT_NULL);
    if (receive_result != MACH_MSG_SUCCESS) {
      if ((receive_result & ~MACH_MSG_MASK) == MACH_RCV_BODY_ERROR) {
        mach_msg_destroy(&buffer.message.header);
      }
      frame->error_code = receive_result;
      return NEXUS_WEB_LATEST_MACH_FRAME_RECEIVE_FAILED;
    }
    NexusIOSurfaceMachMessage& message = buffer.message;
    const bool valid =
        (message.header.msgh_bits & MACH_MSGH_BITS_COMPLEX) != 0 &&
        message.header.msgh_size == sizeof(NexusIOSurfaceMachMessage) &&
        message.header.msgh_id == kNexusIOSurfaceMachMsgId &&
        message.header.msgh_remote_port == MACH_PORT_NULL &&
        MACH_MSGH_BITS_REMOTE(message.header.msgh_bits) == 0 &&
        message.body.msgh_descriptor_count == 1 &&
        message.surface_port.type == MACH_MSG_PORT_DESCRIPTOR &&
        message.surface_port.disposition == MACH_MSG_TYPE_PORT_SEND &&
        message.surface_port.name != MACH_PORT_NULL;
    if (!valid) {
      mach_msg_destroy(&message.header);
      return NEXUS_WEB_LATEST_MACH_FRAME_INVALID;
    }
    latest_surface.Reset(message.surface_port.name);
    frame->sequence = message.sequence;
    frame->paint_count = message.paint_count;
    ++frame->received_count;
  }
  if (!latest_surface) {
    return NEXUS_WEB_LATEST_MACH_FRAME_EMPTY;
  }
  frame->surface_port = latest_surface.Release();
  return NEXUS_WEB_LATEST_MACH_FRAME_READY;
}
