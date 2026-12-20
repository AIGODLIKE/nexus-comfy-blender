#include "nexus_web_frame_broker_runtime.h"

#include <stdio.h>

#include <utility>

namespace nexus_web::macos {
namespace {

void WriteMessage(char* message, uint32_t message_size, const char* value) {
  if (message && message_size > 0) {
    snprintf(message, message_size, "%s", value ? value : "");
  }
}

}  // namespace

bool FrameBrokerSlotState::HasIdentity() const noexcept {
  return !channel_id.empty();
}

void FrameBrokerSlotState::Clear() noexcept {
  broker_service.clear();
  channel_id.clear();
  auth_token.clear();
  runtime_id.clear();
  helper_key.clear();
  session_id.clear();
  surface_slot_index = 0;
  slot_index = 0;
  operation_pending = false;
  operation_terminal = false;
  registered = false;
  stopping = false;
  runtime_generation = 0;
}

void FrameBrokerSlotState::Swap(FrameBrokerSlotState& other) noexcept {
  broker_service.swap(other.broker_service);
  channel_id.swap(other.channel_id);
  auth_token.swap(other.auth_token);
  runtime_id.swap(other.runtime_id);
  helper_key.swap(other.helper_key);
  session_id.swap(other.session_id);
  std::swap(surface_slot_index, other.surface_slot_index);
  std::swap(slot_index, other.slot_index);
  std::swap(operation_pending, other.operation_pending);
  std::swap(operation_terminal, other.operation_terminal);
  std::swap(registered, other.registered);
  std::swap(stopping, other.stopping);
  std::swap(runtime_generation, other.runtime_generation);
}

NexusWebFrameBrokerSlotIdentity FrameBrokerSlotState::Identity() const noexcept {
  NexusWebFrameBrokerSlotIdentity identity = {};
  identity.broker_service = broker_service.c_str();
  identity.channel_id = channel_id.c_str();
  identity.auth_token = auth_token.c_str();
  identity.runtime_id = runtime_id.c_str();
  identity.helper_key = helper_key.c_str();
  identity.session_id = session_id.c_str();
  identity.surface_slot_index = surface_slot_index;
  identity.slot_index = slot_index;
  return identity;
}

FrameBrokerRuntime::~FrameBrokerRuntime() { Reset(); }

int FrameBrokerRuntime::EnsureOpen(const FrameBrokerSlotState& slot,
                                   char* message,
                                   uint32_t message_size) {
  if (runtime_) {
    const int status = nexus_web_frame_broker_runtime_status(
        runtime_, message, message_size);
    if (status == NEXUS_WEB_FRAME_BROKER_COMPLETE) {
      if (service_ == slot.broker_service && runtime_id_ == slot.runtime_id) {
        return NEXUS_WEB_FRAME_BROKER_COMPLETE;
      }
      WriteMessage(message, message_size,
                   "frame_broker_runtime_identity_changed");
      return NEXUS_WEB_FRAME_BROKER_TERMINAL;
    }
    Reset();
  }
  const int status = nexus_web_frame_broker_runtime_open(
      slot.broker_service.c_str(), &runtime_, message, message_size);
  if (status != NEXUS_WEB_FRAME_BROKER_COMPLETE) {
    return NEXUS_WEB_FRAME_BROKER_TERMINAL;
  }
  service_ = slot.broker_service;
  runtime_id_ = slot.runtime_id;
  ++generation_;
  return NEXUS_WEB_FRAME_BROKER_COMPLETE;
}

int FrameBrokerRuntime::Register(FrameBrokerSlotState& slot,
                                 mach_port_t receive_port,
                                 char* message,
                                 uint32_t message_size) {
  if (EnsureOpen(slot, message, message_size) !=
      NEXUS_WEB_FRAME_BROKER_COMPLETE) {
    return NEXUS_WEB_FRAME_BROKER_TERMINAL;
  }
  const NexusWebFrameBrokerSlotIdentity identity = slot.Identity();
  const int status = nexus_web_frame_broker_register_slot_async(
      runtime_, &identity, receive_port, message, message_size);
  if (status == NEXUS_WEB_FRAME_BROKER_TERMINAL) {
    return status;
  }
  slot.operation_pending = status == NEXUS_WEB_FRAME_BROKER_PENDING;
  slot.operation_terminal = false;
  slot.registered = status == NEXUS_WEB_FRAME_BROKER_COMPLETE;
  slot.stopping = false;
  slot.runtime_generation = generation_;
  return status;
}

int FrameBrokerRuntime::BeginUnregister(FrameBrokerSlotState& slot,
                                        char* message,
                                        uint32_t message_size) {
  slot.stopping = true;
  slot.operation_terminal = false;
  if (!slot.HasIdentity()) {
    return NEXUS_WEB_FRAME_BROKER_COMPLETE;
  }
  if (!runtime_) {
    WriteMessage(message, message_size, "frame_broker_runtime_not_open");
    slot.operation_pending = false;
    slot.operation_terminal = true;
    slot.registered = false;
    return NEXUS_WEB_FRAME_BROKER_TERMINAL;
  }
  const NexusWebFrameBrokerSlotIdentity identity = slot.Identity();
  const int status = nexus_web_frame_broker_unregister_slot_async(
      runtime_, &identity, message, message_size);
  if (status == NEXUS_WEB_FRAME_BROKER_TERMINAL) {
    slot.operation_pending = false;
    slot.operation_terminal = true;
    slot.registered = false;
    return status;
  }
  slot.operation_pending = status == NEXUS_WEB_FRAME_BROKER_PENDING;
  slot.registered = false;
  if (!slot.operation_pending) {
    slot.Clear();
  }
  return status;
}

int FrameBrokerRuntime::Poll(FrameBrokerSlotState& slot,
                             char* message,
                             uint32_t message_size) {
  if (!slot.operation_pending) {
    if (slot.operation_terminal) {
      WriteMessage(message, message_size,
                   "frame_broker_operation_terminal");
      return NEXUS_WEB_FRAME_BROKER_TERMINAL;
    }
    WriteMessage(message, message_size,
                 slot.registered ? "ok" : "frame_broker_not_registered");
    return slot.registered ? NEXUS_WEB_FRAME_BROKER_COMPLETE
                           : NEXUS_WEB_FRAME_BROKER_TERMINAL;
  }
  if (!runtime_) {
    WriteMessage(message, message_size, "frame_broker_runtime_not_open");
    slot.operation_pending = false;
    slot.operation_terminal = true;
    slot.registered = false;
    return NEXUS_WEB_FRAME_BROKER_TERMINAL;
  }
  const NexusWebFrameBrokerSlotIdentity identity = slot.Identity();
  const int status = nexus_web_frame_broker_slot_operation_status(
      runtime_, &identity, message, message_size);
  if (status == NEXUS_WEB_FRAME_BROKER_PENDING) {
    return status;
  }
  slot.operation_pending = false;
  slot.operation_terminal = status == NEXUS_WEB_FRAME_BROKER_TERMINAL;
  if (slot.stopping) {
    slot.registered = false;
    if (status == NEXUS_WEB_FRAME_BROKER_COMPLETE) {
      slot.Clear();
    }
  } else {
    slot.registered = status == NEXUS_WEB_FRAME_BROKER_COMPLETE;
  }
  return status;
}

bool FrameBrokerRuntime::IsHealthyForSlot(
    const FrameBrokerSlotState& slot,
    char* message,
    uint32_t message_size) const {
  if (!runtime_) {
    WriteMessage(message, message_size, "frame_broker_runtime_not_open");
    return false;
  }
  if (slot.operation_terminal) {
    WriteMessage(message, message_size, "frame_broker_operation_terminal");
    return false;
  }
  const int status = nexus_web_frame_broker_runtime_status(
      runtime_, message, message_size);
  if (status != NEXUS_WEB_FRAME_BROKER_COMPLETE) {
    return false;
  }
  if (slot.runtime_generation != generation_) {
    WriteMessage(message, message_size,
                 "frame_broker_runtime_generation_changed");
    return false;
  }
  return true;
}

void FrameBrokerRuntime::Reset() noexcept {
  nexus_web_frame_broker_runtime_close(&runtime_);
  service_.clear();
  runtime_id_.clear();
}

}  // namespace nexus_web::macos
