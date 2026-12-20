#ifndef NEXUS_WEB_FRAME_BROKER_CLIENT_H_
#define NEXUS_WEB_FRAME_BROKER_CLIENT_H_

#include <mach/mach.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef void* NexusWebFrameBrokerRuntime;
typedef void* NexusWebFrameBrokerResolver;

enum NexusWebFrameBrokerOperationStatus {
  NEXUS_WEB_FRAME_BROKER_COMPLETE = 0,
  NEXUS_WEB_FRAME_BROKER_PENDING = 1,
  NEXUS_WEB_FRAME_BROKER_TERMINAL = 2,
};

typedef struct NexusWebFrameBrokerSlotIdentity {
  const char* broker_service;
  const char* channel_id;
  const char* auth_token;
  const char* runtime_id;
  const char* helper_key;
  const char* session_id;
  uint32_t surface_slot_index;
  uint32_t slot_index;
} NexusWebFrameBrokerSlotIdentity;

// Runtime connections are process-scoped and reused by every native slot.
// Opening and every operation below are non-blocking with respect to XPC.
int nexus_web_frame_broker_runtime_open(
    const char* broker_service,
    NexusWebFrameBrokerRuntime* runtime,
    char* message,
    uint32_t message_size);

int nexus_web_frame_broker_register_slot_async(
    NexusWebFrameBrokerRuntime runtime,
    const NexusWebFrameBrokerSlotIdentity* identity,
    mach_port_t receive_port,
    char* message,
    uint32_t message_size);

int nexus_web_frame_broker_unregister_slot_async(
    NexusWebFrameBrokerRuntime runtime,
    const NexusWebFrameBrokerSlotIdentity* identity,
    char* message,
    uint32_t message_size);

int nexus_web_frame_broker_slot_operation_status(
    NexusWebFrameBrokerRuntime runtime,
    const NexusWebFrameBrokerSlotIdentity* identity,
    char* message,
    uint32_t message_size);

int nexus_web_frame_broker_runtime_status(
    NexusWebFrameBrokerRuntime runtime,
    char* message,
    uint32_t message_size);

void nexus_web_frame_broker_runtime_close(NexusWebFrameBrokerRuntime* runtime);

// Helper-side port resolution uses a separate short-lived asynchronous handle.
int nexus_web_frame_broker_resolve_slot_async(
    const NexusWebFrameBrokerSlotIdentity* identity,
    NexusWebFrameBrokerResolver* resolver,
    char* message,
    uint32_t message_size);

int nexus_web_frame_broker_resolver_poll(
    NexusWebFrameBrokerResolver resolver,
    mach_port_t* receive_port,
    char* message,
    uint32_t message_size);

void nexus_web_frame_broker_resolver_close(
    NexusWebFrameBrokerResolver* resolver);

#ifdef __cplusplus
}  // extern "C"
#endif

#endif  // NEXUS_WEB_FRAME_BROKER_CLIENT_H_
