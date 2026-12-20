#ifndef NEXUS_WEB_HELPER_COMMON_CONTRACT_POINTER_COORDINATES_H_
#define NEXUS_WEB_HELPER_COMMON_CONTRACT_POINTER_COORDINATES_H_

#include <cmath>
#include <limits>

namespace nexus_web_helper {

// Match host pointer commands: top-left coordinates, ties to even, no clipping.
inline bool ToViewportCoordinate(double position, double display_size,
                                 int viewport_size, int& result) {
  if (display_size <= 0 || viewport_size <= 0) return false;
  const double rounded = std::nearbyint(position * viewport_size / display_size);
  if (!std::isfinite(rounded) || rounded < std::numeric_limits<int>::min() ||
      rounded > std::numeric_limits<int>::max()) return false;
  result = static_cast<int>(rounded);
  return true;
}

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_HELPER_COMMON_CONTRACT_POINTER_COORDINATES_H_
