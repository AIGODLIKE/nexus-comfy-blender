// SPDX-FileCopyrightText: 2026 ACGGIT
// SPDX-License-Identifier: Apache-2.0

#include "nexus_web_frame_broker_authorization.h"
#include "nexus_web_macos_resource.h"

#include <dispatch/dispatch.h>
#include <mach/mach.h>
#include <algorithm>
#include <cerrno>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <unistd.h>
#include <xpc/xpc.h>

#include <map>
#include <string>
#include <utility>

namespace {

constexpr const char* kMachServiceName = "io.nexuswebui.framebroker.v1";
constexpr const char* kCommandKey = "command";
constexpr const char* kCommandRegisterSlot = "register_slot";
constexpr const char* kCommandUnregisterSlot = "unregister_slot";
constexpr const char* kCommandResolveSlot = "resolve_slot";
constexpr const char* kChannelIdKey = "channel_id";
constexpr const char* kAuthTokenKey = "auth_token";
constexpr const char* kRuntimeIdKey = "runtime_id";
constexpr const char* kHelperKeyKey = "helper_key";
constexpr const char* kSessionIdKey = "session_id";
// Legacy XPC key; payload value is the Web surface slot index, not an IOSurface id.
constexpr const char* kSurfaceSlotIndexKey = "surface_id";
constexpr const char* kSlotIndexKey = "slot_index";
constexpr const char* kPortKey = "port";
constexpr const char* kOkKey = "ok";
constexpr const char* kErrorCodeKey = "error_code";
constexpr const char* kMessageKey = "message";
constexpr const char* kRuntimeIdPrefix = "web_runtime_";
constexpr int64_t kIdleExitDelayNanoseconds = 60LL * NSEC_PER_SEC;

struct PeerRecord {
  bool transaction_open = false;
};

struct SlotRecord {
  xpc_connection_t owner = nullptr;
  nexus_web::macos::MachSendRight port;
  std::string auth_token;
  std::string runtime_id;
  std::string helper_key;
  std::string session_id;
  uint64_t surface_slot_index = 0;
  uint64_t slot_index = 0;

  SlotRecord() = default;
  SlotRecord(xpc_connection_t owner_value,
             nexus_web::macos::MachSendRight port_value,
             std::string auth_token_value,
             std::string runtime_id_value,
             std::string helper_key_value,
             std::string session_id_value,
             uint64_t surface_slot_index_value,
             uint64_t slot_index_value)
      : owner(owner_value),
        port(std::move(port_value)),
        auth_token(std::move(auth_token_value)),
        runtime_id(std::move(runtime_id_value)),
        helper_key(std::move(helper_key_value)),
        session_id(std::move(session_id_value)),
        surface_slot_index(surface_slot_index_value),
        slot_index(slot_index_value) {}

  SlotRecord(SlotRecord&&) noexcept = default;
  SlotRecord& operator=(SlotRecord&&) noexcept = default;
  SlotRecord(const SlotRecord&) = delete;
  SlotRecord& operator=(const SlotRecord&) = delete;

  void Swap(SlotRecord& other) noexcept {
    std::swap(owner, other.owner);
    port.Swap(other.port);
    auth_token.swap(other.auth_token);
    runtime_id.swap(other.runtime_id);
    helper_key.swap(other.helper_key);
    session_id.swap(other.session_id);
    std::swap(surface_slot_index, other.surface_slot_index);
    std::swap(slot_index, other.slot_index);
  }
};

std::map<std::string, SlotRecord> g_slots;
std::map<xpc_connection_t, PeerRecord> g_peers;
uint64_t g_peer_generation = 0;
dispatch_queue_t g_state_queue = nullptr;
bool g_idle_transaction_open = false;

class XpcObjectOwner {
 public:
  explicit XpcObjectOwner(xpc_object_t value = nullptr) noexcept
      : value_(value) {}
  ~XpcObjectOwner() {
    if (value_) {
      xpc_release(value_);
    }
  }
  XpcObjectOwner(const XpcObjectOwner&) = delete;
  XpcObjectOwner& operator=(const XpcObjectOwner&) = delete;
  XpcObjectOwner(XpcObjectOwner&& other) noexcept
      : value_(other.Release()) {}
  XpcObjectOwner& operator=(XpcObjectOwner&& other) noexcept {
    if (this != &other) {
      if (value_) {
        xpc_release(value_);
      }
      value_ = other.Release();
    }
    return *this;
  }
  xpc_object_t get() const noexcept { return value_; }
  xpc_object_t Release() noexcept {
    xpc_object_t value = value_;
    value_ = nullptr;
    return value;
  }

 private:
  xpc_object_t value_ = nullptr;
};

void AssertStateQueue() {
  dispatch_assert_queue(g_state_queue);
}

void TrackPeer(xpc_connection_t peer) {
  AssertStateQueue();
  if (g_peers.emplace(peer, PeerRecord{}).second) {
    ++g_peer_generation;
  }
}

void BeginPeerTransactionIfNeeded(xpc_connection_t peer) {
  AssertStateQueue();
  auto found = g_peers.find(peer);
  if (found == g_peers.end() || found->second.transaction_open) {
    return;
  }
  xpc_transaction_begin();
  found->second.transaction_open = true;
}

void EndPeerTransactionIfNeeded(xpc_connection_t peer) {
  AssertStateQueue();
  auto found = g_peers.find(peer);
  if (found == g_peers.end() || !found->second.transaction_open) {
    return;
  }
  found->second.transaction_open = false;
  xpc_transaction_end();
}

bool PeerOwnsSlot(xpc_connection_t peer) {
  AssertStateQueue();
  for (const auto& item : g_slots) {
    if (item.second.owner == peer) {
      return true;
    }
  }
  return false;
}

void BeginIdleTransactionIfNeeded() {
  AssertStateQueue();
  if (g_idle_transaction_open) {
    return;
  }
  xpc_transaction_begin();
  g_idle_transaction_open = true;
}

void EndIdleTransactionIfNeeded() {
  AssertStateQueue();
  if (!g_idle_transaction_open) {
    return;
  }
  g_idle_transaction_open = false;
  xpc_transaction_end();
}

void ScheduleIdleExitIfNeeded() {
  AssertStateQueue();
  if (!g_slots.empty()) {
    return;
  }
  BeginIdleTransactionIfNeeded();
  const uint64_t generation = ++g_peer_generation;
  dispatch_after(
      dispatch_time(DISPATCH_TIME_NOW, kIdleExitDelayNanoseconds),
      g_state_queue, ^{
        AssertStateQueue();
        if (g_slots.empty() && g_peer_generation == generation) {
          for (auto& item : g_peers) {
            EndPeerTransactionIfNeeded(item.first);
          }
          EndIdleTransactionIfNeeded();
          std::exit(EXIT_SUCCESS);
        }
      });
}

std::string RequestString(xpc_object_t request, const char* key) {
  const char* value = xpc_dictionary_get_string(request, key);
  return value ? std::string(value) : std::string();
}

bool SameUser(xpc_connection_t peer) {
  return xpc_connection_get_euid(peer) == getuid();
}

bool ParseRuntimePid(const std::string& runtime_id, pid_t* pid) {
  if (!pid || runtime_id.rfind(kRuntimeIdPrefix, 0) != 0) {
    return false;
  }
  const size_t start = strlen(kRuntimeIdPrefix);
  const size_t end = runtime_id.find('_', start);
  if (end == std::string::npos || end == start) {
    return false;
  }
  const std::string pid_text = runtime_id.substr(start, end - start);
  char* parse_end = nullptr;
  errno = 0;
  const long parsed = strtol(pid_text.c_str(), &parse_end, 10);
  if (errno != 0 || parse_end != pid_text.c_str() + pid_text.size() ||
      parsed <= 0 || parsed > std::numeric_limits<pid_t>::max()) {
    return false;
  }
  *pid = static_cast<pid_t>(parsed);
  return true;
}

std::string RuntimeChannelPrefix(const std::string& runtime_id) {
  if (runtime_id.rfind(kRuntimeIdPrefix, 0) != 0) {
    return std::string();
  }
  std::string suffix = runtime_id.substr(strlen(kRuntimeIdPrefix));
  std::replace(suffix.begin(), suffix.end(), '_', '.');
  return "runtime." + suffix + ".";
}

bool ChannelMatchesRuntimeId(const std::string& channel_id,
                             const std::string& runtime_id) {
  const std::string prefix = RuntimeChannelPrefix(runtime_id);
  return !prefix.empty() && channel_id.rfind(prefix, 0) == 0;
}

bool RegisterPeerMatchesRuntime(xpc_connection_t peer,
                                const std::string& channel_id,
                                const std::string& runtime_id) {
  pid_t runtime_pid = 0;
  if (!ParseRuntimePid(runtime_id, &runtime_pid)) {
    return false;
  }
  if (xpc_connection_get_pid(peer) != runtime_pid) {
    return false;
  }
  return ChannelMatchesRuntimeId(channel_id, runtime_id);
}

bool SameSlotIdentity(const SlotRecord& record,
                      const std::string& auth_token,
                      const std::string& runtime_id,
                      const std::string& helper_key,
                      const std::string& session_id,
                      uint64_t surface_slot_index,
                      uint64_t slot_index) {
  return record.auth_token == auth_token && record.runtime_id == runtime_id &&
         record.helper_key == helper_key && record.session_id == session_id &&
         record.surface_slot_index == surface_slot_index && record.slot_index == slot_index;
}

xpc_object_t Reply(xpc_object_t request, bool ok, const char* code, const char* message) {
  xpc_object_t reply =
      request && xpc_get_type(request) == XPC_TYPE_DICTIONARY
          ? xpc_dictionary_create_reply(request)
          : nullptr;
  if (!reply) {
    reply = xpc_dictionary_create(nullptr, nullptr, 0);
  }
  xpc_dictionary_set_bool(reply, kOkKey, ok);
  xpc_dictionary_set_string(reply, kErrorCodeKey, code ? code : "");
  xpc_dictionary_set_string(reply, kMessageKey, message ? message : "");
  return reply;
}

void CleanupPeerSlots(xpc_connection_t peer) {
  AssertStateQueue();
  for (auto it = g_slots.begin(); it != g_slots.end();) {
    if (it->second.owner == peer) {
      it = g_slots.erase(it);
    } else {
      ++it;
    }
  }
  EndPeerTransactionIfNeeded(peer);
  if (g_peers.erase(peer) > 0) {
    ++g_peer_generation;
  }
  ScheduleIdleExitIfNeeded();
}

xpc_object_t RegisterSlot(xpc_connection_t peer, xpc_object_t request) {
  AssertStateQueue();
  if (!SameUser(peer)) {
    return Reply(request, false, "peer_user_mismatch", "peer user mismatch");
  }
  const std::string channel_id = RequestString(request, kChannelIdKey);
  const std::string auth_token = RequestString(request, kAuthTokenKey);
  const std::string runtime_id = RequestString(request, kRuntimeIdKey);
  const std::string helper_key = RequestString(request, kHelperKeyKey);
  const std::string session_id = RequestString(request, kSessionIdKey);
  if (channel_id.empty() || auth_token.empty() || runtime_id.empty() ||
      helper_key.empty() || session_id.empty()) {
    return Reply(request, false, "invalid_slot_identity", "invalid slot identity");
  }
  if (!RegisterPeerMatchesRuntime(peer, channel_id, runtime_id)) {
    return Reply(request, false, "peer_runtime_mismatch", "peer runtime mismatch");
  }
  nexus_web::macos::MachSendRight port(
      xpc_dictionary_copy_mach_send(request, kPortKey));
  if (!port) {
    return Reply(request, false, "missing_slot_port", "missing slot port");
  }
  const uint64_t surface_slot_index = xpc_dictionary_get_uint64(request, kSurfaceSlotIndexKey);
  const uint64_t slot_index = xpc_dictionary_get_uint64(request, kSlotIndexKey);
  auto existing = g_slots.find(channel_id);
  if (existing != g_slots.end()) {
    if (existing->second.owner != peer) {
      return Reply(request, false, "slot_owner_mismatch", "slot owner mismatch");
    }
    if (!SameSlotIdentity(existing->second, auth_token, runtime_id, helper_key,
                          session_id, surface_slot_index, slot_index)) {
      return Reply(request, false, "slot_identity_mismatch", "slot identity mismatch");
    }
  }
  SlotRecord candidate{
      peer,
      std::move(port),
      std::move(auth_token),
      std::move(runtime_id),
      std::move(helper_key),
      std::move(session_id),
      surface_slot_index,
      slot_index,
  };
  if (existing == g_slots.end()) {
    g_slots.emplace(channel_id, std::move(candidate));
  } else {
    existing->second.Swap(candidate);
  }
  ++g_peer_generation;
  EndIdleTransactionIfNeeded();
  BeginPeerTransactionIfNeeded(peer);
  return Reply(request, true, "", "ok");
}

xpc_object_t UnregisterSlot(xpc_connection_t peer, xpc_object_t request) {
  AssertStateQueue();
  const std::string channel_id = RequestString(request, kChannelIdKey);
  auto found = g_slots.find(channel_id);
  if (found == g_slots.end()) {
    return Reply(request, true, "", "ok");
  }
  if (found->second.owner != peer) {
    return Reply(request, false, "slot_owner_mismatch", "slot owner mismatch");
  }
  g_slots.erase(found);
  ++g_peer_generation;
  if (!PeerOwnsSlot(peer)) {
    EndPeerTransactionIfNeeded(peer);
  }
  ScheduleIdleExitIfNeeded();
  return Reply(request, true, "", "ok");
}

xpc_object_t ResolveSlot(xpc_connection_t peer, xpc_object_t request) {
  AssertStateQueue();
  if (!SameUser(peer)) {
    return Reply(request, false, "peer_user_mismatch", "peer user mismatch");
  }
  if (!nexus_web::frame_broker::AuthorizeResolverPeer(request)) {
    return Reply(request, false, "peer_code_requirement_failed",
                 "peer code requirement failed");
  }
  const std::string channel_id = RequestString(request, kChannelIdKey);
  const std::string auth_token = RequestString(request, kAuthTokenKey);
  auto found = g_slots.find(channel_id);
  if (found == g_slots.end()) {
    return Reply(request, false, "slot_not_registered", "slot not registered");
  }
  if (found->second.auth_token != auth_token) {
    return Reply(request, false, "slot_token_mismatch", "slot token mismatch");
  }
  xpc_object_t reply = Reply(request, true, "", "ok");
  xpc_dictionary_set_mach_send(reply, kPortKey, found->second.port.get());
  return reply;
}

void HandleRequest(xpc_connection_t peer, xpc_object_t request) {
  AssertStateQueue();
  if (xpc_get_type(request) == XPC_TYPE_ERROR) {
    if (request == XPC_ERROR_CONNECTION_INVALID ||
        request == XPC_ERROR_TERMINATION_IMMINENT) {
      CleanupPeerSlots(peer);
    }
    return;
  }
  if (xpc_get_type(request) != XPC_TYPE_DICTIONARY) {
    XpcObjectOwner reply(Reply(request, false, "invalid_request", "invalid request"));
    xpc_connection_send_message(peer, reply.get());
    return;
  }
  XpcObjectOwner reply;
  try {
    const std::string command = RequestString(request, kCommandKey);
    if (command == kCommandRegisterSlot) {
      reply = XpcObjectOwner(RegisterSlot(peer, request));
    } else if (command == kCommandUnregisterSlot) {
      reply = XpcObjectOwner(UnregisterSlot(peer, request));
    } else if (command == kCommandResolveSlot) {
      reply = XpcObjectOwner(ResolveSlot(peer, request));
    } else {
      reply = XpcObjectOwner(Reply(request, false, "unknown_command", "unknown command"));
    }
  } catch (...) {
    reply = XpcObjectOwner(Reply(request, false, "internal_error", "internal error"));
  }
  xpc_connection_send_message(peer, reply.get());
}

}  // namespace

int main() {
  g_state_queue =
      dispatch_queue_create("io.nexuswebui.framebroker", DISPATCH_QUEUE_SERIAL);
  xpc_connection_t service = xpc_connection_create_mach_service(
      kMachServiceName, g_state_queue, XPC_CONNECTION_MACH_SERVICE_LISTENER);
  if (!service) {
    return 2;
  }
  xpc_connection_set_event_handler(service, ^(xpc_object_t peer) {
    if (peer == XPC_ERROR_TERMINATION_IMMINENT) {
      for (auto it = g_peers.begin(); it != g_peers.end();) {
        xpc_connection_t connection = it->first;
        ++it;
        CleanupPeerSlots(connection);
      }
      return;
    }
    if (xpc_get_type(peer) != XPC_TYPE_CONNECTION) {
      return;
    }
    TrackPeer(peer);
    ScheduleIdleExitIfNeeded();
    xpc_connection_set_target_queue(peer, g_state_queue);
    xpc_connection_set_event_handler(peer, ^(xpc_object_t request) {
      HandleRequest(peer, request);
    });
    xpc_connection_resume(peer);
  });
  xpc_connection_resume(service);
  dispatch_main();
}
