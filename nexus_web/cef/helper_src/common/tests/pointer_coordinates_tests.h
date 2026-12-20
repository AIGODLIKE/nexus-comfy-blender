#ifndef NEXUS_WEB_HELPER_TEST_POINTER_COORDINATES_H_
#define NEXUS_WEB_HELPER_TEST_POINTER_COORDINATES_H_

#include "common/contract/pointer_coordinates.h"
#include <initializer_list>

namespace nexus_web_helper::tests {

inline void TestCapturedPointerCoordinates(void (*expect)(bool, const char*)) {
  int start = 0;
  int end = 0;
  for (const int display : {240, 360, 480}) {
    expect(ToViewportCoordinate(display / 2, display, 240, start) &&
               ToViewportCoordinate(display / 2 + 30, display, 240, end) &&
               start == 120 && end - start == 30 * 240 / display,
           "captured movement must use the displayed extent");
  }
  expect(ToViewportCoordinate(201, 480, 240, start) && start == 100 &&
             ToViewportCoordinate(203, 480, 240, end) && end == 102,
         "half-pixel anchors must match host ties-to-even rounding");
  expect(ToViewportCoordinate(-3, 480, 240, start) && start == -2 &&
             ToViewportCoordinate(482, 480, 240, end) && end == 241,
         "capture must retain positions beyond both edges");
  expect(!ToViewportCoordinate(10, 0, 240, start) &&
             !ToViewportCoordinate(10, 480, 0, end),
         "sampling requires valid display and viewport extents");
}

}  // namespace nexus_web_helper::tests

#endif  // NEXUS_WEB_HELPER_TEST_POINTER_COORDINATES_H_
