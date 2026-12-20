#ifndef NEXUS_WEB_ACCELERATED_VIEW_H_
#define NEXUS_WEB_ACCELERATED_VIEW_H_

#include "include/cef_render_handler.h"

namespace nexus_web_helper {

inline bool ContainsFrameRect(const cef_rect_t& outer, const cef_rect_t& inner) {
  return outer.x >= 0 && outer.y >= 0 && inner.x >= outer.x &&
         inner.y >= outer.y && inner.width > 0 && inner.height > 0 &&
         inner.x - outer.x <= outer.width - inner.width &&
         inner.y - outer.y <= outer.height - inner.height;
}

inline bool IsLetterboxedView(const CefAcceleratedPaintInfo& info) {
  const auto& extra = info.extra;
  const cef_rect_t coded = {0, 0, extra.coded_size.width, extra.coded_size.height};
  const auto& visible = extra.visible_rect;
  const auto& content = extra.content_rect;
  return coded.width > 0 && coded.height > 0 &&
         ContainsFrameRect(coded, visible) && ContainsFrameRect(visible, content) &&
         (content.width != visible.width || content.height != visible.height);
}

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_ACCELERATED_VIEW_H_
