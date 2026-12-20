#ifndef NEXUS_WEB_LATEST_MACH_FRAME_H_
#define NEXUS_WEB_LATEST_MACH_FRAME_H_

#include <mach/mach.h>
#include <stdint.h>

enum NexusWebLatestMachFrameStatus {
  NEXUS_WEB_LATEST_MACH_FRAME_EMPTY = 0,
  NEXUS_WEB_LATEST_MACH_FRAME_READY = 1,
  NEXUS_WEB_LATEST_MACH_FRAME_STATUS_FAILED = 2,
  NEXUS_WEB_LATEST_MACH_FRAME_RECEIVE_FAILED = 3,
  NEXUS_WEB_LATEST_MACH_FRAME_INVALID = 4,
};

struct NexusWebLatestMachFrame {
  mach_port_t surface_port;
  uint32_t sequence;
  uint32_t paint_count;
  uint32_t queued_at_start;
  uint32_t received_count;
  int error_code;
};

int nexus_web_receive_latest_mach_frame(
    mach_port_t receive_port,
    NexusWebLatestMachFrame* frame);

#endif  // NEXUS_WEB_LATEST_MACH_FRAME_H_
