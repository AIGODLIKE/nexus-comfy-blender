#include "contract/scale_geometry.h"

#include <algorithm>
#include <cmath>

double NormalizeScaleFactor(double scale_factor) {
  if (!std::isfinite(scale_factor) || scale_factor <= 0.0) {
    return 1.0;
  }
  return scale_factor;
}

bool ScaleFactorChanged(double previous, double next) {
  return std::fabs(NormalizeScaleFactor(previous) - NormalizeScaleFactor(next)) >=
         0.001;
}

int ExpectedBackingDimension(int css_dimension, double scale_factor) {
  return std::max(
      1,
      static_cast<int>(std::lround(
          static_cast<double>(css_dimension) * NormalizeScaleFactor(scale_factor))));
}

int ExpectedViewFrameDimension(int css_dimension, double scale_factor) {
  // Chromium scales the view in float precision and rounds its extent up.
  const float pixels = static_cast<float>(css_dimension) *
                       static_cast<float>(NormalizeScaleFactor(scale_factor));
  return std::max(1, static_cast<int>(std::ceil(pixels)));
}
