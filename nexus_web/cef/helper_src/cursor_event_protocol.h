#ifndef NEXUS_WEB_UI_RUNTIME_CURSOR_EVENT_PROTOCOL_H_
#define NEXUS_WEB_UI_RUNTIME_CURSOR_EVENT_PROTOCOL_H_

#include <cmath>
#include <cstdint>
#include <cstring>
#include <limits>
#include <string>

#include "include/cef_display_handler.h"

namespace nexus_web_helper {

constexpr std::size_t kCursorEventHeaderBytes = 40;
constexpr int kCursorEventMaxDimension = 128;
constexpr std::uint32_t kCursorEventFlagCustomBitmap = 1U;

inline void AppendCursorUint16(std::string* output, std::uint16_t value) {
  output->push_back(static_cast<char>(value & 0xFFU));
  output->push_back(static_cast<char>((value >> 8U) & 0xFFU));
}

inline void AppendCursorUint32(std::string* output, std::uint32_t value) {
  output->push_back(static_cast<char>(value & 0xFFU));
  output->push_back(static_cast<char>((value >> 8U) & 0xFFU));
  output->push_back(static_cast<char>((value >> 16U) & 0xFFU));
  output->push_back(static_cast<char>((value >> 24U) & 0xFFU));
}

inline void AppendCursorInt32(std::string* output, std::int32_t value) {
  AppendCursorUint32(output, static_cast<std::uint32_t>(value));
}

inline void AppendCursorFloat32(std::string* output, float value) {
  std::uint32_t bits = 0;
  static_assert(sizeof(bits) == sizeof(value), "float32 size mismatch");
  std::memcpy(&bits, &value, sizeof(bits));
  AppendCursorUint32(output, bits);
}

inline std::string EncodeCursorEvent(cef_cursor_type_t requested_type,
                                     const CefCursorInfo* custom_info) {
  cef_cursor_type_t type = requested_type;
  std::uint32_t flags = 0;
  std::int32_t hotspot_x = 0;
  std::int32_t hotspot_y = 0;
  float image_scale_factor = 1.0F;
  std::uint16_t width = 0;
  std::uint16_t height = 0;
  std::uint32_t payload_bytes = 0;
  const char* payload = nullptr;

  if (type < CT_POINTER || type >= CT_NUM_VALUES) {
    type = CT_POINTER;
  }
  if (type == CT_CUSTOM) {
    const int candidate_width = custom_info ? custom_info->size.width : 0;
    const int candidate_height = custom_info ? custom_info->size.height : 0;
    const int candidate_hotspot_x =
        custom_info ? custom_info->hotspot.x : -1;
    const int candidate_hotspot_y =
        custom_info ? custom_info->hotspot.y : -1;
    const float candidate_scale =
        custom_info ? custom_info->image_scale_factor : 0.0F;
    const bool valid =
        custom_info && custom_info->buffer && candidate_width > 0 &&
        candidate_height > 0 &&
        candidate_width <= kCursorEventMaxDimension &&
        candidate_height <= kCursorEventMaxDimension &&
        candidate_hotspot_x >= 0 && candidate_hotspot_x < candidate_width &&
        candidate_hotspot_y >= 0 && candidate_hotspot_y < candidate_height &&
        std::isfinite(candidate_scale) && candidate_scale > 0.0F;
    if (valid) {
      const std::size_t byte_count =
          static_cast<std::size_t>(candidate_width) *
          static_cast<std::size_t>(candidate_height) * 4U;
      if (byte_count <= std::numeric_limits<std::uint32_t>::max()) {
        flags = kCursorEventFlagCustomBitmap;
        hotspot_x = candidate_hotspot_x;
        hotspot_y = candidate_hotspot_y;
        image_scale_factor = candidate_scale;
        width = static_cast<std::uint16_t>(candidate_width);
        height = static_cast<std::uint16_t>(candidate_height);
        payload_bytes = static_cast<std::uint32_t>(byte_count);
        payload = static_cast<const char*>(custom_info->buffer);
      } else {
        type = CT_POINTER;
      }
    } else {
      type = CT_POINTER;
    }
  }

  std::string output;
  output.reserve(kCursorEventHeaderBytes + payload_bytes);
  output.append("NXCU", 4);
  AppendCursorUint16(&output, 1);
  AppendCursorUint16(
      &output, static_cast<std::uint16_t>(kCursorEventHeaderBytes));
  AppendCursorInt32(&output, static_cast<std::int32_t>(type));
  AppendCursorUint32(&output, flags);
  AppendCursorInt32(&output, hotspot_x);
  AppendCursorInt32(&output, hotspot_y);
  AppendCursorFloat32(&output, image_scale_factor);
  AppendCursorUint16(&output, width);
  AppendCursorUint16(&output, height);
  AppendCursorUint32(&output, payload_bytes);
  AppendCursorUint32(&output, 0);
  if (payload && payload_bytes > 0) {
    output.append(payload, payload_bytes);
  }
  return output;
}

inline std::string EncodeDefaultCursorEvent() {
  return EncodeCursorEvent(CT_POINTER, nullptr);
}

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_UI_RUNTIME_CURSOR_EVENT_PROTOCOL_H_
