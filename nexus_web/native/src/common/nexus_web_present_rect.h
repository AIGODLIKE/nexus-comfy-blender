#ifndef NEXUS_WEB_PRESENT_RECT_H_
#define NEXUS_WEB_PRESENT_RECT_H_

#include <stdint.h>
#include <stdlib.h>

typedef struct NexusPresentAxis {
  int32_t start, length;
  int32_t texture_length, display_length;
  int anchor_end;
} NexusPresentAxis;

typedef struct NexusPresentRect {
  NexusPresentAxis axis[2];
} NexusPresentRect;

/* Keep a complete texture attached to the stationary edge while the renderer
   catches up. Translation moves both edges equally and preserves the anchor.
   One extra CEF pixel is normal when the host rounds a fractional scale. */
static inline void nexus_present_rect(NexusPresentRect* state, int32_t rect[4],
                                      int32_t texture_width, int32_t texture_height) {
  const int32_t texture[2] = {texture_width, texture_height};
  for (int i = 0; i < 2; ++i) {
    NexusPresentAxis* axis = &state->axis[i];
    const int32_t start = rect[i], length = rect[i + 2];
    if (axis->length > 0 && length != axis->length) {
      const int64_t delta = (int64_t)start - axis->start;
      axis->anchor_end = llabs(delta + length - axis->length) < llabs(delta);
    }
    axis->start = start;
    axis->length = length;
    if (texture[i] == length || (int64_t)texture[i] == (int64_t)length + 1) {
      axis->display_length = length;
    } else if (texture[i] != axis->texture_length) {
      axis->display_length = texture[i];
    }
    axis->texture_length = texture[i];
    const int64_t edge = (int64_t)start + length - axis->display_length;
    if (axis->anchor_end && edge >= INT32_MIN && edge <= INT32_MAX) {
      rect[i] = (int32_t)edge;
    }
    rect[i + 2] = axis->display_length;
  }
}

#endif  /* NEXUS_WEB_PRESENT_RECT_H_ */
