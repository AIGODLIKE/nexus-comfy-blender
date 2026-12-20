cmake_minimum_required(VERSION 3.21)

project(NexusWebUIRuntime LANGUAGES C CXX)

set(CMAKE_CONFIGURATION_TYPES Debug Release)
set(CMAKE_C_STANDARD 17)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

if(NOT CEF_ROOT)
  message(FATAL_ERROR "CEF_ROOT is required.")
endif()
set(CMAKE_MODULE_PATH ${CMAKE_MODULE_PATH} "${CEF_ROOT}/cmake")
find_package(CEF REQUIRED)
if(NOT USE_SANDBOX)
  message(FATAL_ERROR "The Windows runtime requires the CEF bootstrap sandbox.")
endif()

add_subdirectory("${CEF_LIBCEF_DLL_WRAPPER_PATH}" libcef_dll_wrapper)
target_compile_options(libcef_dll_wrapper PRIVATE /utf-8 /wd4819)
add_subdirectory("${CMAKE_CURRENT_SOURCE_DIR}/../../common" helper_common)

ADD_LOGICAL_TARGET("libcef_lib" "${CEF_LIB_DEBUG}" "${CEF_LIB_RELEASE}")

set(NEXUS_NATIVE_INCLUDE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../../../../native/include")
set(CEF_TARGET "NexusWebUIRuntime")
SET_CEF_TARGET_OUT_DIR()

set(NEXUS_WEB_UI_RUNTIME_SOURCES
  src/app/cef_app.cc
  src/app/command_line_config.cc
  src/contract/scale_geometry.cc
  src/frame/frame_handoff_sink.cc
  src/frame/windows_frame_service.cc
  src/frame/windows_frame_service_d3d11.cc
  src/frame/windows_frame_service_device.cc
  src/frame/windows_frame_channel_id.cc
  src/frame/windows_frame_service_token.cc
  src/runtime/browser_state_store.cc
  src/runtime/control_pipe_reader.cc
  src/runtime/control_wait_registration.cc
  src/runtime/diagnostics_report.cc
  src/runtime/helper_runtime.cc
  src/runtime/helper_runtime_callbacks.cc
  src/runtime/helper_runtime_control.cc
  src/runtime/helper_runtime_frame_rate.cc
  src/runtime/helper_runtime_webui.cc
  src/runtime/helper_runtime_events.cc
  src/runtime/helper_runtime_surface.cc
  src/runtime/high_res_tick_timer.cc
  src/runtime/host_lease.cc
  src/runtime/interactive_timer_resolution.cc
  src/runtime/pointer_sampler.cc
  src/runtime/resource_digest.cc
  src/runtime/resource_reject_throttle.cc
  src/runtime/resource_scheme_fs.cc
  src/runtime/upstream_event_sink.cc
  src/runtime/webui_event_outbox.cc
  src/surface/cef_surface_client.cc
  src/surface/input_dispatcher.cc
  src/win/file_io.cc
  src/win/hmac.cc
  src/win/path.cc
  src/win/power_throttling.cc
  src/win/secret_channel.cc
  src/win/security.cc
  src/win/utf8.cc
  src/nexus_web_ui_runtime_windows.cpp
)

add_library(${CEF_TARGET} SHARED
  ${NEXUS_WEB_UI_RUNTIME_SOURCES}
)

SET_LIBRARY_TARGET_PROPERTIES(${CEF_TARGET})
COPY_SINGLE_FILE(${CEF_TARGET} "${CEF_BINARY_DIR}/bootstrap.exe" "${CEF_TARGET_OUT_DIR}/${CEF_TARGET}.exe")
target_compile_options(${CEF_TARGET} PRIVATE /utf-8 /EHsc)
if(MSVC)
  get_filename_component(NEXUS_REPO_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../../../../.." ABSOLUTE)
  file(TO_NATIVE_PATH "${NEXUS_REPO_ROOT}" NEXUS_REPO_ROOT_NATIVE)
  set(NEXUS_SOURCE_PATH_MAP "/pathmap:${NEXUS_REPO_ROOT_NATIVE}=.")
  target_compile_options(libcef_dll_wrapper PRIVATE /experimental:deterministic "${NEXUS_SOURCE_PATH_MAP}")
  target_compile_options(NexusWebHelperCommon PRIVATE /experimental:deterministic "${NEXUS_SOURCE_PATH_MAP}")
  target_compile_options(${CEF_TARGET} PRIVATE /experimental:deterministic "${NEXUS_SOURCE_PATH_MAP}")
endif()
target_include_directories(${CEF_TARGET} PRIVATE
  src
  "${NEXUS_NATIVE_INCLUDE_DIR}"
)
target_link_libraries(${CEF_TARGET}
  NexusWebHelperCommon
  libcef_lib
  libcef_dll_wrapper
  ${CEF_STANDARD_LIBS}
  d3d11.lib
  dxgi.lib
  advapi32.lib
  bcrypt.lib
  winmm.lib
)

COPY_FILES("${CEF_TARGET}" "${CEF_BINARY_FILES}" "${CEF_BINARY_DIR}" "${CEF_TARGET_OUT_DIR}")
COPY_FILES("${CEF_TARGET}" "${CEF_RESOURCE_FILES}" "${CEF_RESOURCE_DIR}" "${CEF_TARGET_OUT_DIR}")
SET_LPAC_ACLS("${CEF_TARGET}")

PRINT_CEF_CONFIG()
