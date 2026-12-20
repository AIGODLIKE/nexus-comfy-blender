#ifndef NEXUS_WEB_UI_RUNTIME_HANDOFF_SINK_H_
#define NEXUS_WEB_UI_RUNTIME_HANDOFF_SINK_H_

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <cstdint>
#include <string>
#include <vector>

#include "frame/windows_frame_service.h"
#include "nexus_web_windows_frame_shared.h"

// One frame's signed descriptor. The source handle remains owned by the Helper;
// the host may duplicate it only after claiming the matching shared token.
struct FrameDescriptor {
  std::string surface_id;
  NexusWebWindowsFrameSharedMemory* shared_memory = nullptr;
  std::uint64_t frame = 0;
  std::uint64_t capture_counter = 0;
  std::uint64_t generation = 0;
  std::uint32_t ring_slot = 0;
  HANDLE helper_shared_handle = nullptr;  // borrowed Helper-process handle
  std::uint32_t helper_pid = 0;
  std::uint32_t helper_session_id = 0;
  std::uint64_t helper_creation_time = 0;
  std::uint64_t token_sequence = 0;
  int host_pid = 0;
  int width = 0;
  int height = 0;
  int format = 0;  // DXGI_FORMAT
  LUID adapter_luid = {};
};

enum class FrameHandoffStatus {
  kSkipped,
  kPublished,
  kFailed,
};

struct FrameHandoffResult {
  FrameHandoffStatus status = FrameHandoffStatus::kSkipped;
  std::string log_line;
};

FrameHandoffResult WriteFrameDescriptor(
    const FrameDescriptor& descriptor,
    const std::vector<std::uint8_t>& frame_key);

#endif  // NEXUS_WEB_UI_RUNTIME_HANDOFF_SINK_H_
