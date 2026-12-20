#ifndef CEF_TESTS_NEXUS_CEF_PROBE_CONTRACT_FRAME_PROTOCOL_H_
#define CEF_TESTS_NEXUS_CEF_PROBE_CONTRACT_FRAME_PROTOCOL_H_

#include <cstdint>

#if defined(OS_MAC)
#include <mach/mach.h>
#endif

#if defined(OS_MAC)
constexpr mach_msg_id_t kNexusIOSurfaceMachMsgId = 0x4E584946;  // NXIF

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
#endif

#endif  // CEF_TESTS_NEXUS_CEF_PROBE_CONTRACT_FRAME_PROTOCOL_H_
