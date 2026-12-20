#include "runtime/diagnostics_report.h"

#include <cstdint>
#include <iomanip>
#include <sstream>

#include "common/contract/event_payload.h"
#include "contract/scale_geometry.h"
#include "win/file_io.h"

namespace {

std::string Hex32(std::uint32_t value) {
  std::ostringstream stream;
  stream << "0x" << std::uppercase << std::hex << std::setw(8)
         << std::setfill('0') << value;
  return stream.str();
}

std::string HResultHex(HRESULT value) {
  return Hex32(static_cast<std::uint32_t>(value));
}

}  // namespace

void WriteDiagnosticsReport(const DiagnosticsReport& report) {
  const FrameDiagnostics& frame_diagnostics = report.frame_diagnostics;
  const std::wstring log_path =
      report.result_dir + L"\\nexus_web_ui_runtime.log";
  const std::wstring json_path =
      report.result_dir + L"\\nexus_web_ui_runtime.json";

  std::ostringstream text;
  text << "Nexus UI Web Windows runtime\n";
  text << "status: " << report.status << "\n";
  text << "ok: " << (report.ok ? "true" : "false") << "\n";
  text << "requested_size: " << report.width << "x" << report.height << "\n";
  text << "scale_factor: " << report.scale_factor << "\n";
  text << "expected_texture_size: "
       << ExpectedViewFrameDimension(report.width, report.scale_factor) << "x"
       << ExpectedViewFrameDimension(report.height, report.scale_factor) << "\n";
  text << "load_end_count: " << report.load_end_count << "\n";
  text << "load_error_count: " << report.load_error_count << "\n";
  text << "last_http_status: " << report.last_http_status << "\n";
  text << "paint_count: " << report.paint_count << "\n";
  text << "cef_accelerated_count: " << report.accelerated_count << "\n";
  text << "saw_shared_handle: "
       << (report.saw_shared_handle ? "true" : "false") << "\n";
  text << "copy_success_count: " << report.copy_success_count << "\n";
  text << "copy_fail_count: " << report.copy_fail_count << "\n";
  text << "frame_publish_success_count: "
       << report.frame_publish_success_count << "\n";
  text << "frame_publish_fail_count: " << report.frame_publish_fail_count
       << "\n";
  text << "frame_publish_p50_ms: " << report.frame_publish_p50_ms << "\n";
  text << "frame_publish_p95_ms: " << report.frame_publish_p95_ms << "\n";
  text << "frame_publish_max_ms: " << report.frame_publish_max_ms << "\n";
  text << "adapter_name: " << frame_diagnostics.adapter_name << "\n";
  text << "last_texture_size: " << frame_diagnostics.last_texture_width << "x"
       << frame_diagnostics.last_texture_height << "\n";
  text << "last_texture_format: " << frame_diagnostics.last_texture_format
       << "\n";
  text << "last_cef_format: " << report.last_cef_format << "\n";
  text << "last_dirty_rect_count: " << report.last_dirty_rect_count << "\n";
  text << "last_capture_counter: " << report.last_capture_counter << "\n";
  text << "last_d3d_device_hr: "
       << HResultHex(frame_diagnostics.last_d3d_device_hr) << "\n";
  text << "last_open_cef_hr: "
       << HResultHex(frame_diagnostics.last_open_cef_hr) << "\n";
  text << "last_create_owned_hr: "
       << HResultHex(frame_diagnostics.last_create_owned_hr) << "\n";
  text << "last_owned_mutex_query_hr: "
       << HResultHex(frame_diagnostics.last_owned_mutex_query_hr) << "\n";
  text << "last_owned_mutex_acquire_hr: "
       << HResultHex(frame_diagnostics.last_owned_mutex_acquire_hr) << "\n";
  text << "last_owned_mutex_release_hr: "
       << HResultHex(frame_diagnostics.last_owned_mutex_release_hr) << "\n";
  text << "last_query_resource_hr: "
       << HResultHex(frame_diagnostics.last_query_resource_hr) << "\n";
  text << "last_create_owned_handle_hr: "
       << HResultHex(frame_diagnostics.last_create_owned_handle_hr) << "\n";
  text << "last_error: " << report.last_error << "\n\n";
  text << report.log_text;
  WriteTextFile(log_path, text.str());

  std::ostringstream json;
  json << "{\n";
  json << "  \"status\": \"" << JsonEscape(report.status) << "\",\n";
  json << "  \"ok\": " << (report.ok ? "true" : "false") << ",\n";
  json << "  \"width\": " << report.width << ",\n";
  json << "  \"height\": " << report.height << ",\n";
  json << "  \"scale_factor\": " << report.scale_factor << ",\n";
  json << "  \"expected_texture_width\": "
       << ExpectedViewFrameDimension(report.width, report.scale_factor)
       << ",\n";
  json << "  \"expected_texture_height\": "
       << ExpectedViewFrameDimension(report.height, report.scale_factor)
       << ",\n";
  json << "  \"load_end_count\": " << report.load_end_count << ",\n";
  json << "  \"load_error_count\": " << report.load_error_count << ",\n";
  json << "  \"last_http_status\": " << report.last_http_status << ",\n";
  json << "  \"paint_count\": " << report.paint_count << ",\n";
  json << "  \"cef_accelerated_count\": " << report.accelerated_count << ",\n";
  json << "  \"saw_shared_handle\": "
       << (report.saw_shared_handle ? "true" : "false") << ",\n";
  json << "  \"copy_success_count\": " << report.copy_success_count << ",\n";
  json << "  \"copy_fail_count\": " << report.copy_fail_count << ",\n";
  json << "  \"frame_publish_success_count\": "
       << report.frame_publish_success_count << ",\n";
  json << "  \"frame_publish_fail_count\": "
       << report.frame_publish_fail_count << ",\n";
  json << "  \"frame_publish_p50_ms\": " << report.frame_publish_p50_ms
       << ",\n";
  json << "  \"frame_publish_p95_ms\": " << report.frame_publish_p95_ms
       << ",\n";
  json << "  \"frame_publish_max_ms\": " << report.frame_publish_max_ms
       << ",\n";
  json << "  \"adapter_name\": \""
       << JsonEscape(frame_diagnostics.adapter_name) << "\",\n";
  json << "  \"last_texture_width\": "
       << frame_diagnostics.last_texture_width << ",\n";
  json << "  \"last_texture_height\": "
       << frame_diagnostics.last_texture_height << ",\n";
  json << "  \"last_texture_format\": "
       << frame_diagnostics.last_texture_format << ",\n";
  json << "  \"last_cef_format\": " << report.last_cef_format << ",\n";
  json << "  \"last_dirty_rect_count\": " << report.last_dirty_rect_count
       << ",\n";
  json << "  \"last_capture_counter\": " << report.last_capture_counter
       << ",\n";
  json << "  \"last_d3d_device_hr\": \""
       << HResultHex(frame_diagnostics.last_d3d_device_hr) << "\",\n";
  json << "  \"last_open_cef_hr\": \""
       << HResultHex(frame_diagnostics.last_open_cef_hr) << "\",\n";
  json << "  \"last_create_owned_hr\": \""
       << HResultHex(frame_diagnostics.last_create_owned_hr) << "\",\n";
  json << "  \"last_owned_mutex_query_hr\": \""
       << HResultHex(frame_diagnostics.last_owned_mutex_query_hr) << "\",\n";
  json << "  \"last_owned_mutex_acquire_hr\": \""
       << HResultHex(frame_diagnostics.last_owned_mutex_acquire_hr) << "\",\n";
  json << "  \"last_owned_mutex_release_hr\": \""
       << HResultHex(frame_diagnostics.last_owned_mutex_release_hr) << "\",\n";
  json << "  \"last_query_resource_hr\": \""
       << HResultHex(frame_diagnostics.last_query_resource_hr) << "\",\n";
  json << "  \"last_create_owned_handle_hr\": \""
       << HResultHex(frame_diagnostics.last_create_owned_handle_hr) << "\",\n";
  json << "  \"last_error\": \"" << JsonEscape(report.last_error) << "\"\n";
  json << "}\n";
  WriteTextFile(json_path, json.str());
}
