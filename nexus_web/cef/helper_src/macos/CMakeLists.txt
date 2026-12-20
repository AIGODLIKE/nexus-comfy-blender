# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

# Nexus UI Web macOS runtime.

cmake_minimum_required(VERSION 3.21)

set(CMAKE_CONFIGURATION_TYPES Debug Release)
set(NEXUS_MACOS_DEPLOYMENT_TARGET "13.0")
if(DEFINED CMAKE_OSX_DEPLOYMENT_TARGET AND NOT CMAKE_OSX_DEPLOYMENT_TARGET STREQUAL "")
  if(CMAKE_OSX_DEPLOYMENT_TARGET VERSION_LESS NEXUS_MACOS_DEPLOYMENT_TARGET)
    message(FATAL_ERROR "NexusWebUIFrameBroker requires macOS ${NEXUS_MACOS_DEPLOYMENT_TARGET} or newer.")
  endif()
else()
  set(CMAKE_OSX_DEPLOYMENT_TARGET "${NEXUS_MACOS_DEPLOYMENT_TARGET}" CACHE STRING "Minimum macOS deployment target.")
endif()

project(NexusWebUIRuntime LANGUAGES C CXX OBJCXX)

set_property(GLOBAL PROPERTY USE_FOLDERS ON)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_OBJCXX_STANDARD 20)
set(CMAKE_OBJCXX_STANDARD_REQUIRED ON)
set(CMAKE_OBJCXX_EXTENSIONS OFF)

if(NOT CEF_ROOT)
  message(FATAL_ERROR "CEF_ROOT is required.")
endif()

set(CMAKE_MODULE_PATH ${CMAKE_MODULE_PATH} "${CEF_ROOT}/cmake")
find_package(CEF REQUIRED)

get_filename_component(NEXUS_REPO_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../../../.." REALPATH)
get_filename_component(NEXUS_CEF_SOURCE_ROOT "${CEF_ROOT}" REALPATH)
set(NEXUS_LOCAL_PATH_PREFIX_MAP_FLAGS
  "-ffile-prefix-map=${NEXUS_REPO_ROOT}=nexus-ui-web"
  "-fdebug-prefix-map=${NEXUS_REPO_ROOT}=nexus-ui-web"
  "-fmacro-prefix-map=${NEXUS_REPO_ROOT}=nexus-ui-web"
  "-ffile-prefix-map=${NEXUS_CEF_SOURCE_ROOT}=cef"
  "-fdebug-prefix-map=${NEXUS_CEF_SOURCE_ROOT}=cef"
  "-fmacro-prefix-map=${NEXUS_CEF_SOURCE_ROOT}=cef"
  )
add_compile_options(${NEXUS_LOCAL_PATH_PREFIX_MAP_FLAGS})

if(NOT OS_MAC)
  message(FATAL_ERROR "The Nexus UI Web macOS runtime can only be built on macOS.")
endif()

add_subdirectory("${CEF_LIBCEF_DLL_WRAPPER_PATH}" libcef_dll_wrapper)
add_subdirectory("${CMAKE_CURRENT_SOURCE_DIR}/../common" helper_common)

set(NEXUS_NATIVE_INCLUDE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../../../native/include")
set(NEXUS_NATIVE_MACOS_INCLUDE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../../../native/src/macos")
set(NEXUS_RUNTIME_ICON_NAME "nexus-web-macos-icon.icns")
set(NEXUS_RUNTIME_ICON_FILE "${CMAKE_CURRENT_SOURCE_DIR}/../../../../assets/brand/${NEXUS_RUNTIME_ICON_NAME}")
set(NEXUS_FRAME_BROKER_CLIENT_SOURCE
  "${CMAKE_CURRENT_SOURCE_DIR}/../../../native/src/macos/nexus_web_frame_broker_client.mm"
  )
set(NEXUS_FRAME_BROKER_SOURCE
  "${CMAKE_CURRENT_SOURCE_DIR}/../../../native/src/macos/nexus_web_frame_broker.mm"
  )
set(NEXUS_FRAME_BROKER_AUTHORIZATION_SOURCE
  "${CMAKE_CURRENT_SOURCE_DIR}/../../../native/src/macos/nexus_web_frame_broker_authorization.mm"
  )

set(NEXUS_CEF_COMMON_SRCS
  app/command_line_config.cc
  app/command_line_config.h
  contract/event_protocol.cc
  contract/event_protocol.h
  contract/frame_protocol.h
  contract/helper_config.h
  probe_app.cc
  probe_app.h
  runtime/helper_runtime_begin_frame.cc
  runtime/helper_runtime.cc
  runtime/helper_runtime_control.cc
  runtime/helper_runtime_webui.cc
  runtime/helper_runtime.h
  runtime/helper_runtime_native_select.cc
  runtime/macos_display_link.h
  runtime/macos_display_link.mm
  runtime/resource_reject_throttle.cc
  runtime/resource_reject_throttle.h
  runtime/status_json.cc
  runtime/status_json.h
  runtime/webui_event_outbox.cc
  runtime/webui_event_outbox.h
  runtime/windowless_parent_view.mm
  runtime/windowless_parent_view.h
  runtime/browser_state_store.cc
  runtime/browser_state_store.h
  runtime/control_server.cc
  runtime/control_server.h
  runtime/event_sink.cc
  runtime/event_sink.h
  runtime/resource_digest.cc
  runtime/resource_scheme_fs.cc
  runtime/resource_scheme_fs.h
  runtime/upstream_event_sink.cc
  runtime/upstream_event_sink.h
  surface/cef_surface_client.cc
  surface/cef_surface_client.h
  surface/captured_pointer_synchronizer.cc
  surface/captured_pointer_synchronizer.h
  surface/surface_client_context.cc
  surface/surface_client_context.h
  surface/surface_client_context_native_select.cc
  surface/surface_client_context_webui.cc
  surface/surface_resource_handler.cc
  surface/surface_resource_handler.h
  surface/surface_ui_handlers.cc
  surface/surface_ui_handlers.h
  surface/macos_frame_transport.cc
  surface/macos_frame_transport.h
  surface/input_dispatcher.cc
  surface/input_dispatcher.h
  surface/key_code_table.cc
  surface/key_code_table.h
  surface/macos_popup_compositor.mm
  surface/macos_popup_compositor.h
  surface/main_frame_script.cc
  surface/main_frame_script.h
  ${NEXUS_FRAME_BROKER_CLIENT_SOURCE}
  )

set(NEXUS_CEF_PROBE_SRCS
  ${NEXUS_CEF_COMMON_SRCS}
  probe_main_mac.mm
  )

set(NEXUS_CEF_PROBE_HELPER_SRCS
  ${NEXUS_CEF_COMMON_SRCS}
  process_helper_mac.cc
  )

set(NEXUS_HELPER_OBJCXX_COMMON_FLAGS
  -fno-strict-aliasing
  -fstack-protector
  -funwind-tables
  -fvisibility=hidden
  -Wall
  -Werror
  -Wextra
  -Wendif-labels
  -Wnewline-eof
  -Wno-missing-field-initializers
  -Wno-unused-parameter
  -mmacosx-version-min=${NEXUS_MACOS_DEPLOYMENT_TARGET}
  -fno-exceptions
  -fno-rtti
  -fno-threadsafe-statics
  -fobjc-call-cxx-cdtors
  -fvisibility-inlines-hidden
  -Wno-narrowing
  -Wsign-compare
  -Wno-undefined-var-template
  )

set_source_files_properties(
  runtime/windowless_parent_view.mm
  surface/macos_popup_compositor.mm
  runtime/macos_display_link.mm
  PROPERTIES COMPILE_OPTIONS "-fobjc-arc"
  )
set_source_files_properties(
  probe_main_mac.mm
  "${NEXUS_FRAME_BROKER_CLIENT_SOURCE}"
  PROPERTIES COMPILE_OPTIONS "-fno-objc-arc"
  )

set(NEXUS_CEF_PROBE_RESOURCES_MAC
  mac/Info.plist.in
  "${NEXUS_RUNTIME_ICON_FILE}"
  )

set(CEF_TARGET "NexusWebUIRuntime")
set(CEF_HELPER_TARGET "NexusWebUIRuntime_Helper")
set(CEF_HELPER_OUTPUT_NAME "NexusWebUIRuntime Helper")

SET_CEF_TARGET_OUT_DIR()

function(SET_NEXUS_HELPER_TARGET_PROPERTIES target)
  SET_EXECUTABLE_TARGET_PROPERTIES(${target})
  target_compile_definitions(${target} PRIVATE OS_MAC=1)
  target_include_directories(${target} PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}"
    "${NEXUS_NATIVE_INCLUDE_DIR}"
    "${NEXUS_NATIVE_MACOS_INCLUDE_DIR}"
    )
  target_compile_options(${target} PRIVATE -fblocks)
  target_link_options(${target} PRIVATE
    -mmacosx-version-min=${NEXUS_MACOS_DEPLOYMENT_TARGET}
    )
  foreach(_flag IN LISTS NEXUS_HELPER_OBJCXX_COMMON_FLAGS)
    target_compile_options(${target} PRIVATE
      "$<$<COMPILE_LANGUAGE:OBJCXX>:${_flag}>"
      )
  endforeach()
  set_target_properties(${target} PROPERTIES
    CXX_STANDARD 20
    CXX_STANDARD_REQUIRED ON
    CXX_EXTENSIONS OFF
    OBJCXX_STANDARD 20
    OBJCXX_STANDARD_REQUIRED ON
    OBJCXX_EXTENSIONS OFF
    XCODE_ATTRIBUTE_CLANG_CXX_LANGUAGE_STANDARD "gnu++20"
    )
endfunction()

set(CEF_APP "${CEF_TARGET_OUT_DIR}/${CEF_TARGET}.app")
set(EXECUTABLE_NAME "${CEF_TARGET}")
set(PRODUCT_NAME "${CEF_TARGET}")
include("${CMAKE_CURRENT_SOURCE_DIR}/contract/protocol_versions.cmake")
set(NEXUS_FRAME_BROKER_TARGET "NexusWebUIFrameBroker")

set_source_files_properties("${NEXUS_RUNTIME_ICON_FILE}" PROPERTIES
  MACOSX_PACKAGE_LOCATION Resources
  )

add_executable(${NEXUS_FRAME_BROKER_TARGET}
  ${NEXUS_FRAME_BROKER_SOURCE}
  ${NEXUS_FRAME_BROKER_AUTHORIZATION_SOURCE}
  )
target_compile_options(${NEXUS_FRAME_BROKER_TARGET} PRIVATE
  -fblocks
  -fexceptions
  -mmacosx-version-min=${NEXUS_MACOS_DEPLOYMENT_TARGET}
  -fno-objc-arc
  -fvisibility=hidden
  -Wall
  -Werror
  -Wextra
  -Wno-unused-parameter
  )
target_include_directories(${NEXUS_FRAME_BROKER_TARGET} PRIVATE
  "${NEXUS_NATIVE_MACOS_INCLUDE_DIR}"
  )
target_link_options(${NEXUS_FRAME_BROKER_TARGET} PRIVATE
  -mmacosx-version-min=${NEXUS_MACOS_DEPLOYMENT_TARGET}
  )
target_link_libraries(${NEXUS_FRAME_BROKER_TARGET}
  "-framework CoreFoundation"
  "-framework Security"
  )
set_target_properties(${NEXUS_FRAME_BROKER_TARGET} PROPERTIES
  CXX_STANDARD 17
  CXX_STANDARD_REQUIRED ON
  CXX_EXTENSIONS OFF
  RUNTIME_OUTPUT_DIRECTORY "${CEF_TARGET_OUT_DIR}"
  )

add_executable(${CEF_TARGET} MACOSX_BUNDLE
  ${NEXUS_CEF_PROBE_RESOURCES_MAC}
  ${NEXUS_CEF_PROBE_SRCS}
  )
SET_NEXUS_HELPER_TARGET_PROPERTIES(${CEF_TARGET})
add_dependencies(${CEF_TARGET} libcef_dll_wrapper)
add_dependencies(${CEF_TARGET} ${NEXUS_FRAME_BROKER_TARGET})
target_link_libraries(${CEF_TARGET}
  NexusWebHelperCommon
  libcef_dll_wrapper
  ${CEF_STANDARD_LIBS}
  "-framework IOSurface"
  "-framework Metal"
  "-framework CoreGraphics"
  "-framework CoreVideo"
  )
set_target_properties(${CEF_TARGET} PROPERTIES
  MACOSX_BUNDLE_INFO_PLIST ${CMAKE_CURRENT_SOURCE_DIR}/mac/Info.plist.in
  MACOSX_BUNDLE_ICON_FILE ${NEXUS_RUNTIME_ICON_NAME}
  )

# CEF's framework macro recreates symlinks with `ln -sf`. On macOS, repeating
# that command follows an existing directory symlink and nests a new symlink
# inside the framework. Recreate this generated directory before every copy.
add_custom_command(
  TARGET ${CEF_TARGET}
  POST_BUILD
  COMMAND ${CMAKE_COMMAND} -E rm -rf
          "${CEF_APP}/Contents/Frameworks/Chromium Embedded Framework.framework"
  VERBATIM
  )
COPY_MAC_FRAMEWORK("${CEF_TARGET}" "${CEF_BINARY_DIR}" "${CEF_APP}")

set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
  "${CMAKE_CURRENT_SOURCE_DIR}/mac/helper-Info.plist.in")

add_custom_command(
  TARGET ${CEF_TARGET}
  POST_BUILD
  COMMAND ${CMAKE_COMMAND} -E make_directory
          "${CEF_APP}/Contents/MacOS"
  COMMAND ${CMAKE_COMMAND} -E copy
          "$<TARGET_FILE:${NEXUS_FRAME_BROKER_TARGET}>"
          "${CEF_APP}/Contents/MacOS/${NEXUS_FRAME_BROKER_TARGET}"
  VERBATIM
  )

foreach(_suffix_list ${CEF_HELPER_APP_SUFFIXES})
  string(REPLACE ":" ";" _suffix_list ${_suffix_list})
  list(GET _suffix_list 0 _name_suffix)
  list(GET _suffix_list 1 _target_suffix)
  list(GET _suffix_list 2 _plist_suffix)

  set(_helper_target "${CEF_HELPER_TARGET}${_target_suffix}")
  set(_helper_output_name "${CEF_HELPER_OUTPUT_NAME}${_name_suffix}")

  set(_helper_info_plist "${CMAKE_CURRENT_BINARY_DIR}/helper-Info${_target_suffix}.plist")
  file(READ "${CMAKE_CURRENT_SOURCE_DIR}/mac/helper-Info.plist.in" _plist_contents)
  string(REPLACE "\${EXECUTABLE_NAME}" "${_helper_output_name}" _plist_contents ${_plist_contents})
  string(REPLACE "\${PRODUCT_NAME}" "${_helper_output_name}" _plist_contents ${_plist_contents})
  string(REPLACE "\${BUNDLE_ID_SUFFIX}" "${_plist_suffix}" _plist_contents ${_plist_contents})
  string(REPLACE "\${NEXUS_MACOS_DEPLOYMENT_TARGET}" "${NEXUS_MACOS_DEPLOYMENT_TARGET}" _plist_contents ${_plist_contents})
  file(WRITE ${_helper_info_plist} ${_plist_contents})

  add_executable(${_helper_target} MACOSX_BUNDLE ${NEXUS_CEF_PROBE_HELPER_SRCS})
  SET_NEXUS_HELPER_TARGET_PROPERTIES(${_helper_target})
  add_dependencies(${_helper_target} libcef_dll_wrapper)
  target_link_libraries(${_helper_target}
    NexusWebHelperCommon
    libcef_dll_wrapper
    ${CEF_STANDARD_LIBS}
    "-framework IOSurface"
    "-framework Metal"
    "-framework CoreGraphics"
    "-framework CoreVideo"
    )
  set_target_properties(${_helper_target} PROPERTIES
    MACOSX_BUNDLE_INFO_PLIST ${_helper_info_plist}
    OUTPUT_NAME ${_helper_output_name}
    )

  add_dependencies(${CEF_TARGET} "${_helper_target}")

  add_custom_command(
    TARGET ${_helper_target}
    POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E make_directory
            "${CEF_APP}/Contents/Frameworks"
    COMMAND ${CMAKE_COMMAND} -E rm -rf
            "${CEF_APP}/Contents/Frameworks/${_helper_output_name}.app"
    COMMAND ${CMAKE_COMMAND} -E copy_directory
            "${CEF_TARGET_OUT_DIR}/${_helper_output_name}.app"
            "${CEF_APP}/Contents/Frameworks/${_helper_output_name}.app"
    VERBATIM
    )
endforeach()

PRINT_CEF_CONFIG()
