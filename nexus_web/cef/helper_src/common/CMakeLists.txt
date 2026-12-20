# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS surface/page_translation.js)
file(READ "${CMAKE_CURRENT_SOURCE_DIR}/surface/page_translation.js" PAGE_TRANSLATION_SCRIPT)
configure_file(surface/page_translation_script.h.in page_translation_script.h @ONLY)

set(NEXUS_WEB_HELPER_COMMON_SOURCES
  contract/base64.cc
  contract/browser_state_key.cc
  contract/control_protocol.cc
  contract/control_buffer.cc
  contract/event_payload.cc
  contract/standard_output_encoding.cc
  contract/upstream_event_ring.cc
  contract/page_faults.cc
  contract/page_data.cc
  runtime/page_ring_credits.cc
  runtime/page_downstream_queue.cc
  contract/page_message.cc
  contract/page_upstream.cc
  runtime/low_latency_demands.cc
  runtime/browser_state_store.cc
  runtime/local_origin_registry.cc
  runtime/local_page_handler.cc
  runtime/local_page_mime.cc
  runtime/local_page_protocol.cc
  runtime/preload_resources.cc
  runtime/resource_read_stream.cc
  runtime/resource_budget.cc
  runtime/resource_identity_registry.cc
  runtime/resource_manifest.cc
  runtime/resource_reject_policy.cc
  runtime/resource_scheme.cc
  runtime/resource_store.cc
  runtime/webui_event_queue.cc
  runtime/page_upstream_queue.cc
  surface/browser_state_tracker.cc
  surface/cef_input.cc
  surface/framework_local_url.cc
  surface/framework_permission_policy.cc
  surface/local_document_resource.cc
  surface/page_translation.cc
  surface/page_initialization.cc
  surface/popup_browser.cc
  surface/webui_context.cc
  surface/webui_renderer_context.cc
  surface/webui_page_delivery.cc
  surface/webui_upstream.cc
  surface/browser_upstreams.cc
  surface/browser_downstreams.cc
)

add_library(NexusWebHelperCommon STATIC
  ${NEXUS_WEB_HELPER_COMMON_SOURCES}
)
SET_LIBRARY_TARGET_PROPERTIES(NexusWebHelperCommon)

target_include_directories(NexusWebHelperCommon
  PUBLIC
    "${CMAKE_CURRENT_SOURCE_DIR}/.."
  PRIVATE
    "${CMAKE_CURRENT_BINARY_DIR}"
  SYSTEM PRIVATE
    "${CEF_ROOT}"
)

set_target_properties(NexusWebHelperCommon PROPERTIES
  CXX_STANDARD 20
  CXX_STANDARD_REQUIRED ON
  CXX_EXTENSIONS OFF
)

if(MSVC)
  target_compile_definitions(NexusWebHelperCommon PRIVATE OS_WIN=1)
  target_compile_options(NexusWebHelperCommon PRIVATE
    /EHsc
    /utf-8
    /W4
    /WX
  )
elseif(APPLE)
  target_compile_definitions(NexusWebHelperCommon PRIVATE OS_MAC=1)
  target_compile_options(NexusWebHelperCommon PRIVATE
    -Wall
    -Werror
    -Wextra
    -Wno-unused-parameter
    -fno-exceptions
    -fno-rtti
    -fvisibility=hidden
  )
endif()

add_executable(NexusWebHelperCommonTests
  tests/common_behavior_tests.cc
  tests/framework_permission_policy_tests.cc
  tests/local_page_protocol_tests.cc
  tests/preload_resources_tests.cc
  tests/page_faults_tests.cc
  tests/page_data_tests.cc
  tests/upstream_transport_tests.cc
  tests/page_upstream_tests.cc
  tests/page_ring_tests.cc
  tests/page_downstream_tests.cc
  ../../../native/src/common/nexus_web_page_fault.c
)
SET_EXECUTABLE_TARGET_PROPERTIES(NexusWebHelperCommonTests)
# The tests exercise webui_context.h, whose declarations reference CEF types.
target_include_directories(NexusWebHelperCommonTests
  SYSTEM PRIVATE
    "${CEF_ROOT}"
)
target_link_libraries(NexusWebHelperCommonTests PRIVATE
  NexusWebHelperCommon
)

add_custom_target(NexusWebHelperCommonCheck
  COMMAND $<TARGET_FILE:NexusWebHelperCommonTests>
  DEPENDS NexusWebHelperCommonTests
  VERBATIM
)

if(WIN32)
  target_sources(NexusWebHelperCommonTests PRIVATE
    ../windows/runtime/src/runtime/resource_digest.cc)
  target_include_directories(NexusWebHelperCommonTests PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}/../windows/runtime/src")
  target_link_libraries(NexusWebHelperCommonTests PRIVATE bcrypt)
elseif(APPLE)
  target_sources(NexusWebHelperCommonTests PRIVATE ../macos/runtime/resource_digest.cc)
endif()
