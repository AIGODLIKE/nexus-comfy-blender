#include "common/contract/control_protocol.h"

#include <algorithm>
#include <charconv>
#include <sstream>
#include <utility>

#include "common/contract/base64.h"

namespace {

std::string OptionalTokenValue(const std::string& value) {
  return value == "-" ? std::string() : value;
}

std::string OptionalBase64Value(const std::string& value) {
  return value == "-" ? std::string() : DecodeBase64String(value);
}

struct ControlKindName {
  const char* name;
  ControlKind kind;
};

constexpr ControlKindName kControlKindNames[] = {
    {"create_surface", ControlKind::kCreateSurface},
    {"prepare_preload", ControlKind::kPreparePreload},
    {"ack_page_fault", ControlKind::kAckPageFault},
    {"upstream_consumed", ControlKind::kUpstreamConsumed},
    {"resize_surface", ControlKind::kResizeSurface},
    {"surface_geometry", ControlKind::kSurfaceGeometry},
    {"surface_frame_rate", ControlKind::kSurfaceFrameRate},
    {"close_surface", ControlKind::kCloseSurface},
    {"status", ControlKind::kStatus},
    {"reset_surfaces", ControlKind::kResetSurfaces},
    {"quit", ControlKind::kQuit},
    {"browser_navigate", ControlKind::kBrowserNavigate},
    {"browser_back", ControlKind::kBrowserBack},
    {"browser_forward", ControlKind::kBrowserForward},
    {"browser_reload", ControlKind::kBrowserReload},
    {"browser_reload_ignore_cache", ControlKind::kBrowserReloadIgnoreCache},
    {"page_translation", ControlKind::kPageTranslation},
    {"browser_stop", ControlKind::kBrowserStop},
    {"js64", ControlKind::kJavaScriptBase64},
    {"page_data", ControlKind::kPageData},
    {"text64", ControlKind::kTextBase64},
    {"ime_commit64", ControlKind::kImeCommitBase64},
    {"ime_set64", ControlKind::kImeSetBase64},
    {"ime_finish", ControlKind::kImeFinish},
    {"ime_cancel", ControlKind::kImeCancel},
    {"key_down", ControlKind::kKeyDown},
    {"key_up", ControlKind::kKeyUp},
    {"move", ControlKind::kPointerMove},
    {"down", ControlKind::kPointerDown},
    {"up", ControlKind::kPointerUp},
    {"click", ControlKind::kPointerClick},
    {"wheel", ControlKind::kPointerWheel},
    {"leave", ControlKind::kPointerLeave},
};

bool ParsePositiveU64(const std::string& text, std::uint64_t* value) {
  const auto result = std::from_chars(text.data(), text.data() + text.size(), *value);
  return result.ec == std::errc() && result.ptr == text.data() + text.size() && *value > 0;
}

bool ParsePageFaultAck(std::istringstream& stream, ControlCommand* command) {
  std::string epoch, sequence, document, extra;
  if (!(stream >> epoch >> sequence >> document) || stream >> extra ||
      command->target == "-" || command->target.size() > 64 || document.size() > 172 ||
      !ParsePositiveU64(epoch, &command->fault_epoch) ||
      !ParsePositiveU64(sequence, &command->fault_sequence)) return false;
  command->fault_document_id = DecodeBase64String(document);
  return !command->fault_document_id.empty() && command->fault_document_id.size() <= 128;
}

bool IsParameterlessBrowserControlKind(ControlKind kind) {
  return kind == ControlKind::kBrowserBack ||
         kind == ControlKind::kBrowserForward ||
         kind == ControlKind::kBrowserReload ||
         kind == ControlKind::kBrowserReloadIgnoreCache ||
         kind == ControlKind::kBrowserStop;
}

bool ParseUpstreamConsumed(std::istringstream& stream, ControlCommand* command) {
  std::string epoch, count, sequence, failed, extra;
  std::uint64_t size=0;
  if (command->target!="-" || !(stream>>epoch>>count) ||
      !ParsePositiveU64(epoch,&command->fault_epoch) || !ParsePositiveU64(count,&size) || size>16) return false;
  for(std::uint64_t i=0;i<size;++i) {
    std::uint64_t value=0;
    if(!(stream>>sequence>>failed) || !ParsePositiveU64(sequence,&value) ||
        (failed!="0" && failed!="1" && failed!="2" && failed!="3")) return false;
    command->upstream_receipts.emplace_back(value,static_cast<unsigned int>(failed[0]-'0'));
  }
  return !(stream>>extra);
}

bool ParseCreateSurface(std::istringstream& stream, ControlCommand* command) {
  std::string encoded_url;
  std::string auth_token;
  std::string broker_service;
  std::string encoded_frame_file;
  if (!(stream >> command->surface_id >> encoded_url >>
        command->frame_channel.transport >> command->frame_channel.channel_id >>
        auth_token >> broker_service >> encoded_frame_file >> command->width >>
        command->height >> command->scale_factor >> command->browser_state_key >>
        command->cef_target_fps)) {
    return false;
  }
  command->frame_channel.auth_token = OptionalTokenValue(auth_token);
  command->frame_channel.broker_service = OptionalTokenValue(broker_service);
  command->frame_channel.frame_file =
      OptionalBase64Value(encoded_frame_file);
  int transparent = 0;
  if (stream >> transparent) {
    command->transparent = transparent != 0;
  }
  // Optional trailing field (protocol 13+): base64-encoded normalized local
  // resource root, "-" when absent. Older senders that stop after transparent
  // remain readable; a local nexus-web source requires this field to be set.
  std::string encoded_resource_root;
  if (stream >> encoded_resource_root) {
    command->resource_root_path = OptionalBase64Value(encoded_resource_root);
  }
  std::string preload_fingerprint;
  if (stream >> preload_fingerprint) {
    command->preload_fingerprint = OptionalTokenValue(preload_fingerprint);
  }
  command->url = DecodeBase64String(encoded_url);
  command->has_resize_size = command->width > 0 && command->height > 0;
  return !command->surface_id.empty() && !command->url.empty() &&
         !command->browser_state_key.empty() && command->has_resize_size &&
         command->cef_target_fps >= 30 && command->cef_target_fps <= 144;
}

bool ParseSurfaceFrameRate(std::istringstream& stream,
                           ControlCommand* command) {
  command->surface_id = command->target;
  return (stream >> command->cef_target_fps) &&
         !command->surface_id.empty() && command->cef_target_fps >= 30 &&
         command->cef_target_fps <= 144;
}

bool ParseCommandEnvelope(std::istringstream& stream,
                          ControlCommand* command) {
  std::string protocol;
  std::string raw_kind;
  if (!(stream >> protocol) || protocol != "v2" ||
      !(stream >> command->sequence >> command->target >> raw_kind) ||
      command->sequence == 0 || command->target.empty()) {
    return false;
  }
  command->raw_kind = raw_kind;
  command->kind = ParseControlKind(raw_kind);
  return true;
}

bool ParseHelperCommand(ControlCommand* command) {
  switch (command->kind) {
    case ControlKind::kCloseSurface:
      command->surface_id = command->target;
      return !command->surface_id.empty();
    case ControlKind::kStatus:
    case ControlKind::kResetSurfaces:
    case ControlKind::kQuit:
      return command->target == "-";
    default:
      return false;
  }
}

bool ParseBrowserCommand(std::istringstream& stream,
                         ControlCommand* command) {
  command->surface_id = command->target;
  if (IsParameterlessBrowserControlKind(command->kind)) {
    return !command->surface_id.empty();
  }
  if (command->kind != ControlKind::kBrowserNavigate) {
    return false;
  }
  std::string encoded_url;
  if (!(stream >> encoded_url)) {
    return false;
  }
  command->url = DecodeBase64String(encoded_url);
  return !command->surface_id.empty() && !command->url.empty();
}

bool IsTextCommand(ControlKind kind) {
  return kind == ControlKind::kJavaScriptBase64 ||
         kind == ControlKind::kTextBase64 ||
         kind == ControlKind::kImeCommitBase64 ||
         kind == ControlKind::kImeSetBase64 ||
         kind == ControlKind::kImeFinish || kind == ControlKind::kImeCancel ||
         kind == ControlKind::kKeyDown || kind == ControlKind::kKeyUp;
}

bool ParseTextCommand(std::istringstream& stream, ControlCommand* command) {
  command->surface_id = command->target;
  switch (command->kind) {
    case ControlKind::kJavaScriptBase64:
    case ControlKind::kTextBase64:
    case ControlKind::kImeCommitBase64:
      stream >> command->payload;
      return !command->surface_id.empty() && !command->payload.empty();
    case ControlKind::kImeSetBase64:
      if (!(stream >> command->payload)) {
        return false;
      }
      if (stream >> command->selection_from >> command->selection_to) {
        command->has_selection = true;
      }
      return !command->surface_id.empty() && !command->payload.empty();
    case ControlKind::kKeyDown:
    case ControlKind::kKeyUp:
      stream >> command->payload;
      stream >> command->modifiers;
      return !command->surface_id.empty() && !command->payload.empty();
    case ControlKind::kImeFinish:
    case ControlKind::kImeCancel:
      return !command->surface_id.empty();
    default:
      return false;
  }
}

bool ParseSurfaceGeometry(std::istringstream& stream,
                          ControlCommand* command) {
  command->surface_id = command->target;
  if (!(stream >> command->geometry_sequence >> command->screen_left_px >>
        command->screen_top_px >> command->screen_right_px >>
        command->screen_bottom_px >> command->view_width_dip >>
        command->view_height_dip >> command->scale_factor)) {
    return false;
  }
  command->has_screen_geometry =
      command->geometry_sequence > 0 &&
      command->screen_right_px > command->screen_left_px &&
      command->screen_bottom_px > command->screen_top_px &&
      command->view_width_dip > 0 && command->view_height_dip > 0 &&
      command->scale_factor > 0.0;
  return !command->surface_id.empty() && command->has_screen_geometry;
}

bool ParseSurfaceCommand(std::istringstream& stream, ControlCommand* command) {
  switch (command->kind) {
    case ControlKind::kCreateSurface:
      return ParseCreateSurface(stream, command);
    case ControlKind::kResizeSurface:
      command->surface_id = command->target;
      if (stream >> command->width >> command->height) {
        command->has_resize_size = command->width > 0 && command->height > 0;
        stream >> command->scale_factor;
      }
      return command->has_resize_size;
    case ControlKind::kSurfaceGeometry:
      return ParseSurfaceGeometry(stream, command);
    case ControlKind::kSurfaceFrameRate:
      return ParseSurfaceFrameRate(stream, command);
    default:
      return false;
  }
}

bool HasValidPointerTarget(const ControlCommand& command) {
  if (command.kind != ControlKind::kPointerDown &&
      command.kind != ControlKind::kPointerUp &&
      command.kind != ControlKind::kPointerClick) {
    return true;
  }
  return command.button == kNexusPointerButtonLeft ||
         command.button == kNexusPointerButtonRight ||
         command.button == kNexusPointerButtonMiddle;
}

bool HasValidPointerButtonState(const ControlCommand& command) {
  constexpr int kSupportedPointerButtons =
      kNexusPointerButtonLeft | kNexusPointerButtonRight |
      kNexusPointerButtonMiddle;
  return (command.buttons & ~kSupportedPointerButtons) == 0;
}

bool ParsePointerCommand(std::istringstream& stream, ControlCommand* command) {
  command->surface_id = command->target;
  if (!(stream >> command->x >> command->y >> command->delta_x >>
        command->delta_y >> command->button >> command->buttons >>
        command->modifiers >> command->click_count)) {
    return false;
  }
  command->has_pointer_position = true;
  command->click_count = std::max(1, command->click_count);
  return !command->surface_id.empty() && command->has_pointer_position &&
         HasValidPointerTarget(*command) &&
         HasValidPointerButtonState(*command);
}

bool ParseTranslationCommand(std::istringstream& stream, size_t line_size, ControlCommand* command) {
  std::string extra;
  command->surface_id = command->target;
  return command->target != "-" && command->target.size() <= 64 && line_size <= 33 * 1024 &&
      (stream >> command->payload) && !(stream >> extra);
}

}  // namespace

ControlKind ParseControlKind(const std::string& kind) {
  for (const auto& entry : kControlKindNames) {
    if (kind == entry.name) {
      return entry.kind;
    }
  }
  return ControlKind::kUnknown;
}

bool IsBrowserControlKind(ControlKind kind) {
  return kind == ControlKind::kBrowserNavigate ||
         IsParameterlessBrowserControlKind(kind);
}

bool IsPointerControlKind(ControlKind kind) {
  return kind == ControlKind::kPointerMove ||
         kind == ControlKind::kPointerDown || kind == ControlKind::kPointerUp ||
         kind == ControlKind::kPointerClick ||
         kind == ControlKind::kPointerWheel ||
         kind == ControlKind::kPointerLeave;
}

bool ParseControlCommandLine(const std::string& line, ControlCommand* command) {
  if (command == nullptr || line.size() > 1024 * 1024) {
    return false;
  }
  ControlCommand parsed;
  std::istringstream stream(line);
  if (!ParseCommandEnvelope(stream, &parsed)) {
    return false;
  }
  bool valid = false;
  if (parsed.kind == ControlKind::kPageData) {
    parsed.surface_id = parsed.target;
    valid = parsed.target != "-" && parsed.target.size() <= 64 &&
        line.size() <= nexus_web_helper::kPageDataMaxCommandBytes &&
        nexus_web_helper::ParsePageData(stream, &parsed.page_data);
  } else if (parsed.kind == ControlKind::kPageTranslation) {
    valid = ParseTranslationCommand(stream, line.size(), &parsed);
  } else if (parsed.kind == ControlKind::kPreparePreload) {
    std::getline(stream, parsed.payload);
    valid = parsed.target == "-" && !parsed.payload.empty() && parsed.payload.size() <= 768 * 1024;
  } else if (parsed.kind == ControlKind::kAckPageFault) {
    valid = ParsePageFaultAck(stream, &parsed);
  } else if (parsed.kind == ControlKind::kUpstreamConsumed) {
    valid = line.size() <= 1024 && ParseUpstreamConsumed(stream, &parsed);
  } else if (IsBrowserControlKind(parsed.kind)) {
    valid = ParseBrowserCommand(stream, &parsed);
  } else if (IsTextCommand(parsed.kind)) {
    valid = ParseTextCommand(stream, &parsed);
  } else if (IsPointerControlKind(parsed.kind)) {
    valid = ParsePointerCommand(stream, &parsed);
  } else if (parsed.kind == ControlKind::kCreateSurface ||
             parsed.kind == ControlKind::kResizeSurface ||
             parsed.kind == ControlKind::kSurfaceGeometry ||
             parsed.kind == ControlKind::kSurfaceFrameRate) {
    valid = ParseSurfaceCommand(stream, &parsed);
  } else {
    valid = ParseHelperCommand(&parsed);
  }
  if (!valid) {
    return false;
  }
  *command = std::move(parsed);
  return true;
}
