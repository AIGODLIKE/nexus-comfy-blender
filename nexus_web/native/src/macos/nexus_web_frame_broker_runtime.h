#pragma once

#include "../../include/nexus_web_frame_broker_client.h"

#include <mach/mach.h>
#include <stdint.h>

#include <string>

namespace nexus_web::macos {

struct FrameBrokerSlotState {
  std::string broker_service;
  std::string channel_id;
  std::string auth_token;
  std::string runtime_id;
  std::string helper_key;
  std::string session_id;
  uint32_t surface_slot_index = 0;
  uint32_t slot_index = 0;
  bool operation_pending = false;
  bool operation_terminal = false;
  bool registered = false;
  bool stopping = false;
  uint64_t runtime_generation = 0;

  bool HasIdentity() const noexcept;
  void Clear() noexcept;
  void Swap(FrameBrokerSlotState& other) noexcept;
  NexusWebFrameBrokerSlotIdentity Identity() const noexcept;
};

class FrameBrokerRuntime {
 public:
  FrameBrokerRuntime() = default;
  ~FrameBrokerRuntime();

  FrameBrokerRuntime(const FrameBrokerRuntime&) = delete;
  FrameBrokerRuntime& operator=(const FrameBrokerRuntime&) = delete;

  int Register(FrameBrokerSlotState& slot,
               mach_port_t receive_port,
               char* message,
               uint32_t message_size);
  int BeginUnregister(FrameBrokerSlotState& slot,
                      char* message,
                      uint32_t message_size);
  int Poll(FrameBrokerSlotState& slot,
           char* message,
           uint32_t message_size);
  bool IsHealthyForSlot(const FrameBrokerSlotState& slot,
                        char* message,
                        uint32_t message_size) const;
  void Reset() noexcept;

 private:
  int EnsureOpen(const FrameBrokerSlotState& slot,
                 char* message,
                 uint32_t message_size);

  NexusWebFrameBrokerRuntime runtime_ = nullptr;
  std::string service_;
  std::string runtime_id_;
  uint64_t generation_ = 0;
};

}  // namespace nexus_web::macos
