#ifndef NEXUS_WEB_HELPER_COMMON_CONTRACT_CONTROL_PROTOCOL_H_
#define NEXUS_WEB_HELPER_COMMON_CONTRACT_CONTROL_PROTOCOL_H_

#include <cstdint>
#include <string>
#include <vector>
#include <utility>

#include "common/contract/frame_channel.h"
#include "common/contract/page_data.h"

inline constexpr int kNexusPointerButtonLeft = 1 << 0;
inline constexpr int kNexusPointerButtonRight = 1 << 1;
inline constexpr int kNexusPointerButtonMiddle = 1 << 2;
inline constexpr int kNexusPointerModifierShift = 1 << 0;
inline constexpr int kNexusPointerModifierControl = 1 << 1;
inline constexpr int kNexusPointerModifierAlt = 1 << 2;
inline constexpr int kNexusPointerModifierCommand = 1 << 3;

enum class ControlKind {
  kCreateSurface,
  kPreparePreload,
  kAckPageFault,
  kUpstreamConsumed,
  kResizeSurface,
  kSurfaceFrameRate,
  kSurfaceGeometry,
  kCloseSurface,
  kStatus,
  kResetSurfaces,
  kQuit,
  kBrowserNavigate,
  kBrowserBack,
  kBrowserForward,
  kBrowserReload,
  kBrowserReloadIgnoreCache,
  kBrowserStop,
  kPageTranslation,
  kJavaScriptBase64,
  kPageData,
  kTextBase64,
  kImeCommitBase64,
  kImeSetBase64,
  kImeFinish,
  kImeCancel,
  kKeyDown,
  kKeyUp,
  kPointerMove,
  kPointerDown,
  kPointerUp,
  kPointerClick,
  kPointerWheel,
  kPointerLeave,
  kUnknown,
};

struct ControlCommand {
  unsigned int sequence = 0;
  std::string target;
  ControlKind kind = ControlKind::kUnknown;
  std::string raw_kind;
  std::string surface_id;
  std::string url;
  FrameChannelConfig frame_channel;
  std::string browser_state_key;
  // Optional trailing create_surface field: normalized local resource root for
  // virtual-localhost surfaces; empty for remote/file surfaces.
  std::string resource_root_path;
  std::string preload_fingerprint;
  std::uint64_t fault_epoch = 0;
  std::uint64_t fault_sequence = 0;
  std::string fault_document_id;
  std::string payload;
  nexus_web_helper::PageDataEnvelope page_data;
  std::vector<std::pair<std::uint64_t, unsigned int>> upstream_receipts;
  int selection_from = 0;
  int selection_to = 0;
  int x = 0;
  int y = 0;
  int delta_x = 0;
  int delta_y = 0;
  int button = 0;
  int buttons = 0;
  int modifiers = 0;
  int click_count = 1;
  int width = 0;
  int height = 0;
  unsigned int geometry_sequence = 0;
  int screen_left_px = 0;
  int screen_top_px = 0;
  int screen_right_px = 0;
  int screen_bottom_px = 0;
  int view_width_dip = 0;
  int view_height_dip = 0;
  double scale_factor = 1.0;
  int cef_target_fps = 120;
  bool has_pointer_position = false;
  bool has_resize_size = false;
  bool has_screen_geometry = false;
  bool has_selection = false;
  bool transparent = false;
};

ControlKind ParseControlKind(const std::string& kind);
bool ParseControlCommandLine(const std::string& line, ControlCommand* command);
bool IsBrowserControlKind(ControlKind kind);
bool IsPointerControlKind(ControlKind kind);

#endif  // NEXUS_WEB_HELPER_COMMON_CONTRACT_CONTROL_PROTOCOL_H_
