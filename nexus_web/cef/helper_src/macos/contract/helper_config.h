#ifndef CEF_TESTS_NEXUS_CEF_PROBE_CONTRACT_HELPER_CONFIG_H_
#define CEF_TESTS_NEXUS_CEF_PROBE_CONTRACT_HELPER_CONFIG_H_

#include <string>

#include "common/contract/frame_channel.h"
#include "common/contract/protocol_versions.h"
#include "runtime/scoped_posix_resource.h"

struct ProbeSurfaceLaunch {
  std::string surface_id;
  std::string url;
  FrameChannelConfig frame_channel;
  std::string browser_state_key;
  // Normalized local resource root for virtual-localhost surfaces; empty
  // for remote/file surfaces.
  std::string resource_root_path;
  int width = 16;
  int height = 16;
  double scale_factor = 1.0;
  int cef_target_fps = 120;
  bool transparent = false;
};

struct HelperRuntimeConfig {
  std::string runtime_id;
  std::string helper_key;
  int helper_protocol = 0;
  std::string control_fifo;
  std::string control_ack_file;
  std::string cef_root_dir;
  std::string resource_cache_dir;
  std::string timing_file;
  int host_pid = 0;
  nexus_web_helper::ScopedFileDescriptor host_watchdog_fd;
  nexus_web_helper::ScopedFileDescriptor upstream_fd;
  unsigned int upstream_slot_count = 0;
  unsigned int upstream_payload_capacity = 0;
  unsigned long long upstream_epoch = 0;
};

#endif  // CEF_TESTS_NEXUS_CEF_PROBE_CONTRACT_HELPER_CONFIG_H_
