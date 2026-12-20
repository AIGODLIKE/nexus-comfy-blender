#ifndef NEXUS_WEB_UI_RUNTIME_SCALE_GEOMETRY_H_
#define NEXUS_WEB_UI_RUNTIME_SCALE_GEOMETRY_H_

double NormalizeScaleFactor(double scale_factor);
bool ScaleFactorChanged(double previous, double next);
int ExpectedViewFrameDimension(int css_dimension, double scale_factor);
int ExpectedBackingDimension(int css_dimension, double scale_factor);

#endif  // NEXUS_WEB_UI_RUNTIME_SCALE_GEOMETRY_H_
