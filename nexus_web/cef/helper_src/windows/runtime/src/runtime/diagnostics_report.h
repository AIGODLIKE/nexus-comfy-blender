#ifndef NEXUS_WEB_UI_RUNTIME_DIAGNOSTICS_REPORT_H_
#define NEXUS_WEB_UI_RUNTIME_DIAGNOSTICS_REPORT_H_

#include <cstdint>
#include <string>

#include "frame/windows_frame_service.h"

struct DiagnosticsReport {
  std::wstring result_dir;
  FrameDiagnostics frame_diagnostics;
  std::string status = "not_finished";
  bool ok = false;
  int width = 0;
  int height = 0;
  double scale_factor = 1.0;
  int load_end_count = 0;
  int load_error_count = 0;
  int last_http_status = 0;
  int paint_count = 0;
  int accelerated_count = 0;
  bool saw_shared_handle = false;
  int copy_success_count = 0;
  int copy_fail_count = 0;
  int frame_publish_success_count = 0;
  int frame_publish_fail_count = 0;
  double frame_publish_p50_ms = -1.0;
  double frame_publish_p95_ms = -1.0;
  double frame_publish_max_ms = -1.0;
  int last_cef_format = 0;
  int last_dirty_rect_count = 0;
  std::uint64_t last_capture_counter = 0;
  std::string last_error;
  std::string log_text;
};

void WriteDiagnosticsReport(const DiagnosticsReport& report);

#endif  // NEXUS_WEB_UI_RUNTIME_DIAGNOSTICS_REPORT_H_
