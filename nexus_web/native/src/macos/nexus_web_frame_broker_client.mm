#include "../../include/nexus_web_frame_broker_client.h"
#include "nexus_web_macos_resource.h"

#include <dispatch/dispatch.h>
#include <xpc/xpc.h>

#include <cstdint>
#include <map>
#include <memory>
#include <mutex>
#include <string>

#include <stdio.h>

namespace {

constexpr const char* kCommandKey = "command";
constexpr const char* kCommandRegisterSlot = "register_slot";
constexpr const char* kCommandUnregisterSlot = "unregister_slot";
constexpr const char* kCommandResolveSlot = "resolve_slot";
constexpr const char* kBrokerServiceKey = "broker_service";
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
  xpc_object_t get() const noexcept { return value_; }

 private:
  xpc_object_t value_ = nullptr;
};

void WriteMessage(char* target, uint32_t target_size, const char* message) {
  if (!target || target_size == 0) {
    return;
  }
  snprintf(target, target_size, "%s", message ? message : "");
}

bool StringPresent(const char* value) {
  return value && value[0] != '\0';
}

const char* StringOrEmpty(const char* value) {
  return value ? value : "";
}

bool ValidateIdentity(const NexusWebFrameBrokerSlotIdentity* identity,
                      bool needs_token,
                      bool needs_context,
                      char* message,
                      uint32_t message_size) {
  if (!identity) {
    WriteMessage(message, message_size, "missing_frame_channel_identity");
    return false;
  }
  if (!StringPresent(identity->broker_service)) {
    WriteMessage(message, message_size, "missing_frame_broker_service");
    return false;
  }
  if (!StringPresent(identity->channel_id)) {
    WriteMessage(message, message_size, "missing_frame_channel_id");
    return false;
  }
  if (needs_token && !StringPresent(identity->auth_token)) {
    WriteMessage(message, message_size, "missing_frame_auth_token");
    return false;
  }
  if (needs_context &&
      (!StringPresent(identity->runtime_id) ||
       !StringPresent(identity->helper_key) ||
       !StringPresent(identity->session_id))) {
    WriteMessage(message, message_size, "missing_frame_channel_context");
    return false;
  }
  return true;
}

xpc_object_t CreateRequest(const char* command,
                           const NexusWebFrameBrokerSlotIdentity* identity) {
  xpc_object_t request = xpc_dictionary_create(nullptr, nullptr, 0);
  if (!request) {
    return nullptr;
  }
  xpc_dictionary_set_string(request, kCommandKey, command);
  xpc_dictionary_set_string(request, kBrokerServiceKey, identity->broker_service);
  xpc_dictionary_set_string(request, kChannelIdKey, identity->channel_id);
  xpc_dictionary_set_string(request, kAuthTokenKey,
                            StringOrEmpty(identity->auth_token));
  xpc_dictionary_set_string(request, kRuntimeIdKey,
                            StringOrEmpty(identity->runtime_id));
  xpc_dictionary_set_string(request, kHelperKeyKey,
                            StringOrEmpty(identity->helper_key));
  xpc_dictionary_set_string(request, kSessionIdKey,
                            StringOrEmpty(identity->session_id));
  xpc_dictionary_set_uint64(request, kSurfaceSlotIndexKey,
                            identity->surface_slot_index);
  xpc_dictionary_set_uint64(request, kSlotIndexKey, identity->slot_index);
  return request;
}

struct ReplyResult {
  bool ok = false;
  std::string message = "frame_broker_no_reply";
};

ReplyResult ParseReply(xpc_object_t reply) {
  ReplyResult result;
  if (!reply) {
    return result;
  }
  if (xpc_get_type(reply) == XPC_TYPE_ERROR) {
    const char* error =
        xpc_dictionary_get_string(reply, XPC_ERROR_KEY_DESCRIPTION);
    result.message = error ? error : "frame_broker_xpc_error";
    return result;
  }
  result.ok = xpc_dictionary_get_bool(reply, kOkKey);
  const char* reply_message = xpc_dictionary_get_string(reply, kMessageKey);
  const char* error_code = xpc_dictionary_get_string(reply, kErrorCodeKey);
  if (result.ok) {
    result.message = reply_message ? reply_message : "ok";
  } else if (error_code && error_code[0] != '\0') {
    result.message = error_code;
  } else {
    result.message = reply_message ? reply_message : "frame_broker_failed";
  }
  return result;
}

struct SlotOperation {
  enum class Kind {
    kRegister,
    kUnregister,
  };

  uint64_t sequence = 0;
  int status = NEXUS_WEB_FRAME_BROKER_PENDING;
  std::string message = "frame_broker_operation_pending";
  Kind kind = Kind::kRegister;
};

class RuntimeState : public std::enable_shared_from_this<RuntimeState> {
 public:
  explicit RuntimeState(std::string service)
      : service_(std::move(service)),
        queue_(dispatch_queue_create(
            "io.nexuswebui.framebroker.client", DISPATCH_QUEUE_SERIAL)) {}

  ~RuntimeState() {
    Close();
    if (queue_) {
      dispatch_release(queue_);
      queue_ = nullptr;
    }
  }

  bool Open(char* message, uint32_t message_size) {
    connection_ = xpc_connection_create_mach_service(
        service_.c_str(), queue_, 0);
    if (!connection_) {
      WriteMessage(message, message_size,
                   "frame_broker_connection_create_failed");
      return false;
    }
    std::shared_ptr<RuntimeState> self = shared_from_this();
    xpc_connection_set_event_handler(connection_, ^(xpc_object_t event) {
      self->HandleConnectionEvent(event);
    });
    xpc_connection_resume(connection_);
    WriteMessage(message, message_size, "frame_broker_connection_opening");
    return true;
  }

  int Register(const NexusWebFrameBrokerSlotIdentity* identity,
               mach_port_t receive_port,
               char* message,
               uint32_t message_size) {
    XpcObjectOwner request(CreateRequest(kCommandRegisterSlot, identity));
    if (!request.get()) {
      WriteMessage(message, message_size,
                   "frame_broker_request_create_failed");
      return NEXUS_WEB_FRAME_BROKER_TERMINAL;
    }
    xpc_dictionary_set_mach_send(request.get(), kPortKey, receive_port);
    return Send(identity->channel_id, SlotOperation::Kind::kRegister,
                request.get(), message, message_size);
  }

  int Unregister(const NexusWebFrameBrokerSlotIdentity* identity,
                 char* message,
                 uint32_t message_size) {
    XpcObjectOwner request(CreateRequest(kCommandUnregisterSlot, identity));
    if (!request.get()) {
      WriteMessage(message, message_size,
                   "frame_broker_request_create_failed");
      return NEXUS_WEB_FRAME_BROKER_TERMINAL;
    }
    return Send(identity->channel_id, SlotOperation::Kind::kUnregister,
                request.get(), message, message_size);
  }

  int Poll(const char* channel_id,
           char* message,
           uint32_t message_size) {
    std::lock_guard<std::mutex> guard(lock_);
    auto found = operations_.find(channel_id ? channel_id : "");
    if (found == operations_.end()) {
      WriteMessage(message, message_size,
                   "frame_broker_operation_not_found");
      return NEXUS_WEB_FRAME_BROKER_TERMINAL;
    }
    const int status = found->second.status;
    WriteMessage(message, message_size, found->second.message.c_str());
    if (status != NEXUS_WEB_FRAME_BROKER_PENDING) {
      operations_.erase(found);
    }
    return status;
  }

  int Status(char* message, uint32_t message_size) const {
    std::lock_guard<std::mutex> guard(lock_);
    WriteMessage(message, message_size,
                 invalid_ ? invalid_message_.c_str() : "ok");
    return invalid_ ? NEXUS_WEB_FRAME_BROKER_TERMINAL
                    : NEXUS_WEB_FRAME_BROKER_COMPLETE;
  }

  void Close() {
    xpc_connection_t connection = nullptr;
    {
      std::lock_guard<std::mutex> guard(lock_);
      if (closed_) {
        return;
      }
      closed_ = true;
      for (auto& item : operations_) {
        if (item.second.status == NEXUS_WEB_FRAME_BROKER_PENDING) {
          item.second.status = NEXUS_WEB_FRAME_BROKER_TERMINAL;
          item.second.message = "frame_broker_connection_closed";
        }
      }
      connection = connection_;
      connection_ = nullptr;
    }
    if (connection) {
      xpc_connection_set_event_handler(connection, ^(xpc_object_t) {});
      xpc_connection_cancel(connection);
      xpc_release(connection);
    }
  }

 private:
  int Send(const char* channel_id,
           SlotOperation::Kind kind,
           xpc_object_t request,
           char* message,
           uint32_t message_size) {
    const std::string key = channel_id ? channel_id : "";
    uint64_t sequence = 0;
    xpc_connection_t connection = nullptr;
    {
      std::lock_guard<std::mutex> guard(lock_);
      if (closed_ || !connection_) {
        WriteMessage(message, message_size,
                     "frame_broker_connection_not_open");
        return NEXUS_WEB_FRAME_BROKER_TERMINAL;
      }
      if (invalid_) {
        WriteMessage(message, message_size, invalid_message_.c_str());
        return kind == SlotOperation::Kind::kUnregister
                   ? NEXUS_WEB_FRAME_BROKER_COMPLETE
                   : NEXUS_WEB_FRAME_BROKER_TERMINAL;
      }
      SlotOperation& operation = operations_[key];
      operation.sequence += 1;
      operation.status = NEXUS_WEB_FRAME_BROKER_PENDING;
      operation.message = "frame_broker_operation_pending";
      operation.kind = kind;
      sequence = operation.sequence;
      connection = connection_;
    }
    std::shared_ptr<RuntimeState> self = shared_from_this();
    xpc_connection_send_message_with_reply(
        connection, request, queue_, ^(xpc_object_t reply) {
          self->Complete(key, sequence, reply);
        });
    WriteMessage(message, message_size, "frame_broker_operation_pending");
    return NEXUS_WEB_FRAME_BROKER_PENDING;
  }

  void Complete(const std::string& channel_id,
                uint64_t sequence,
                xpc_object_t reply) {
    const ReplyResult result = ParseReply(reply);
    std::lock_guard<std::mutex> guard(lock_);
    auto found = operations_.find(channel_id);
    if (closed_ || found == operations_.end() ||
        found->second.sequence != sequence) {
      return;
    }
    found->second.status = result.ok ? NEXUS_WEB_FRAME_BROKER_COMPLETE
                                     : NEXUS_WEB_FRAME_BROKER_TERMINAL;
    found->second.message = result.message;
  }

  void HandleConnectionEvent(xpc_object_t event) {
    if (xpc_get_type(event) != XPC_TYPE_ERROR) {
      return;
    }
    const char* description =
        xpc_dictionary_get_string(event, XPC_ERROR_KEY_DESCRIPTION);
    const std::string message =
        description ? description : "frame_broker_connection_invalid";
    std::lock_guard<std::mutex> guard(lock_);
    if (closed_) {
      return;
    }
    invalid_ = true;
    invalid_message_ = message;
    for (auto& item : operations_) {
      item.second.status =
          item.second.kind == SlotOperation::Kind::kUnregister
              ? NEXUS_WEB_FRAME_BROKER_COMPLETE
              : NEXUS_WEB_FRAME_BROKER_TERMINAL;
      item.second.message = message;
    }
  }

  std::string service_;
  dispatch_queue_t queue_ = nullptr;
  mutable std::mutex lock_;
  xpc_connection_t connection_ = nullptr;
  std::map<std::string, SlotOperation> operations_;
  std::string invalid_message_ = "frame_broker_connection_invalid";
  bool closed_ = false;
  bool invalid_ = false;
};

struct RuntimeHandle {
  std::shared_ptr<RuntimeState> state;
};

class ResolverState : public std::enable_shared_from_this<ResolverState> {
 public:
  explicit ResolverState(std::string service)
      : service_(std::move(service)),
        queue_(dispatch_queue_create(
            "io.nexuswebui.framebroker.resolver", DISPATCH_QUEUE_SERIAL)) {}

  ~ResolverState() {
    Close();
    if (queue_) {
      dispatch_release(queue_);
      queue_ = nullptr;
    }
  }

  bool Begin(const NexusWebFrameBrokerSlotIdentity* identity,
             char* message,
             uint32_t message_size) {
    connection_ = xpc_connection_create_mach_service(
        service_.c_str(), queue_, 0);
    if (!connection_) {
      status_ = NEXUS_WEB_FRAME_BROKER_TERMINAL;
      result_message_ = "frame_broker_connection_create_failed";
      WriteMessage(message, message_size, result_message_.c_str());
      return false;
    }
    std::shared_ptr<ResolverState> self = shared_from_this();
    xpc_connection_set_event_handler(connection_, ^(xpc_object_t event) {
      self->HandleConnectionEvent(event);
    });
    xpc_connection_resume(connection_);
    XpcObjectOwner request(CreateRequest(kCommandResolveSlot, identity));
    if (!request.get()) {
      status_ = NEXUS_WEB_FRAME_BROKER_TERMINAL;
      result_message_ = "frame_broker_request_create_failed";
      WriteMessage(message, message_size, result_message_.c_str());
      return false;
    }
    xpc_connection_send_message_with_reply(
        connection_, request.get(), queue_, ^(xpc_object_t reply) {
          self->Complete(reply);
        });
    WriteMessage(message, message_size, "frame_broker_resolve_pending");
    return true;
  }

  int Poll(mach_port_t* receive_port,
           char* message,
           uint32_t message_size) {
    std::lock_guard<std::mutex> guard(lock_);
    WriteMessage(message, message_size, result_message_.c_str());
    if (status_ != NEXUS_WEB_FRAME_BROKER_COMPLETE) {
      return status_;
    }
    if (!port_) {
      WriteMessage(message, message_size, "frame_broker_missing_port");
      return NEXUS_WEB_FRAME_BROKER_TERMINAL;
    }
    *receive_port = port_.Release();
    return NEXUS_WEB_FRAME_BROKER_COMPLETE;
  }

  void Close() {
    xpc_connection_t connection = nullptr;
    {
      std::lock_guard<std::mutex> guard(lock_);
      if (closed_) {
        return;
      }
      closed_ = true;
      connection = connection_;
      connection_ = nullptr;
    }
    if (connection) {
      xpc_connection_set_event_handler(connection, ^(xpc_object_t) {});
      xpc_connection_cancel(connection);
      xpc_release(connection);
    }
  }

 private:
  void Complete(xpc_object_t reply) {
    const ReplyResult result = ParseReply(reply);
    nexus_web::macos::MachSendRight candidate;
    if (result.ok) {
      candidate.Reset(xpc_dictionary_copy_mach_send(reply, kPortKey));
    }
    std::lock_guard<std::mutex> guard(lock_);
    if (closed_) {
      return;
    }
    if (!result.ok || !candidate) {
      status_ = NEXUS_WEB_FRAME_BROKER_TERMINAL;
      result_message_ = result.ok ? "frame_broker_missing_port"
                                  : result.message;
      return;
    }
    port_ = std::move(candidate);
    status_ = NEXUS_WEB_FRAME_BROKER_COMPLETE;
    result_message_ = result.message;
  }

  void HandleConnectionEvent(xpc_object_t event) {
    if (xpc_get_type(event) != XPC_TYPE_ERROR) {
      return;
    }
    std::lock_guard<std::mutex> guard(lock_);
    if (closed_ || status_ != NEXUS_WEB_FRAME_BROKER_PENDING) {
      return;
    }
    const char* description =
        xpc_dictionary_get_string(event, XPC_ERROR_KEY_DESCRIPTION);
    status_ = NEXUS_WEB_FRAME_BROKER_TERMINAL;
    result_message_ = description ? description
                                  : "frame_broker_connection_invalid";
  }

  std::string service_;
  dispatch_queue_t queue_ = nullptr;
  std::mutex lock_;
  xpc_connection_t connection_ = nullptr;
  nexus_web::macos::MachSendRight port_;
  int status_ = NEXUS_WEB_FRAME_BROKER_PENDING;
  std::string result_message_ = "frame_broker_resolve_pending";
  bool closed_ = false;
};

struct ResolverHandle {
  std::shared_ptr<ResolverState> state;
};

}  // namespace

extern "C" int nexus_web_frame_broker_runtime_open(
    const char* broker_service,
    NexusWebFrameBrokerRuntime* runtime,
    char* message,
    uint32_t message_size) {
  WriteMessage(message, message_size, "");
  if (!runtime || !StringPresent(broker_service)) {
    WriteMessage(message, message_size, "invalid_frame_broker_runtime");
    return NEXUS_WEB_FRAME_BROKER_TERMINAL;
  }
  *runtime = nullptr;
  auto state = std::make_shared<RuntimeState>(broker_service);
  if (!state->Open(message, message_size)) {
    return NEXUS_WEB_FRAME_BROKER_TERMINAL;
  }
  RuntimeHandle* handle = new RuntimeHandle{state};
  *runtime = handle;
  return NEXUS_WEB_FRAME_BROKER_COMPLETE;
}

extern "C" int nexus_web_frame_broker_register_slot_async(
    NexusWebFrameBrokerRuntime runtime,
    const NexusWebFrameBrokerSlotIdentity* identity,
    mach_port_t receive_port,
    char* message,
    uint32_t message_size) {
  if (!runtime ||
      !ValidateIdentity(identity, true, true, message, message_size) ||
      receive_port == MACH_PORT_NULL) {
    return NEXUS_WEB_FRAME_BROKER_TERMINAL;
  }
  return static_cast<RuntimeHandle*>(runtime)->state->Register(
      identity, receive_port, message, message_size);
}

extern "C" int nexus_web_frame_broker_unregister_slot_async(
    NexusWebFrameBrokerRuntime runtime,
    const NexusWebFrameBrokerSlotIdentity* identity,
    char* message,
    uint32_t message_size) {
  if (!runtime ||
      !ValidateIdentity(identity, false, true, message, message_size)) {
    return NEXUS_WEB_FRAME_BROKER_TERMINAL;
  }
  return static_cast<RuntimeHandle*>(runtime)->state->Unregister(
      identity, message, message_size);
}

extern "C" int nexus_web_frame_broker_slot_operation_status(
    NexusWebFrameBrokerRuntime runtime,
    const NexusWebFrameBrokerSlotIdentity* identity,
    char* message,
    uint32_t message_size) {
  if (!runtime ||
      !ValidateIdentity(identity, false, true, message, message_size)) {
    return NEXUS_WEB_FRAME_BROKER_TERMINAL;
  }
  return static_cast<RuntimeHandle*>(runtime)->state->Poll(
      identity->channel_id, message, message_size);
}

extern "C" int nexus_web_frame_broker_runtime_status(
    NexusWebFrameBrokerRuntime runtime,
    char* message,
    uint32_t message_size) {
  if (!runtime) {
    WriteMessage(message, message_size, "frame_broker_runtime_not_open");
    return NEXUS_WEB_FRAME_BROKER_TERMINAL;
  }
  return static_cast<RuntimeHandle*>(runtime)->state->Status(
      message, message_size);
}

extern "C" void nexus_web_frame_broker_runtime_close(
    NexusWebFrameBrokerRuntime* runtime) {
  if (!runtime || !*runtime) {
    return;
  }
  std::unique_ptr<RuntimeHandle> handle(
      static_cast<RuntimeHandle*>(*runtime));
  *runtime = nullptr;
  handle->state->Close();
}

extern "C" int nexus_web_frame_broker_resolve_slot_async(
    const NexusWebFrameBrokerSlotIdentity* identity,
    NexusWebFrameBrokerResolver* resolver,
    char* message,
    uint32_t message_size) {
  if (!resolver ||
      !ValidateIdentity(identity, true, false, message, message_size)) {
    return NEXUS_WEB_FRAME_BROKER_TERMINAL;
  }
  *resolver = nullptr;
  auto state = std::make_shared<ResolverState>(identity->broker_service);
  if (!state->Begin(identity, message, message_size)) {
    state->Close();
    return NEXUS_WEB_FRAME_BROKER_TERMINAL;
  }
  ResolverHandle* handle = new ResolverHandle{state};
  *resolver = handle;
  return NEXUS_WEB_FRAME_BROKER_PENDING;
}

extern "C" int nexus_web_frame_broker_resolver_poll(
    NexusWebFrameBrokerResolver resolver,
    mach_port_t* receive_port,
    char* message,
    uint32_t message_size) {
  if (receive_port) {
    *receive_port = MACH_PORT_NULL;
  }
  if (!resolver || !receive_port) {
    WriteMessage(message, message_size, "invalid_frame_broker_resolver");
    return NEXUS_WEB_FRAME_BROKER_TERMINAL;
  }
  return static_cast<ResolverHandle*>(resolver)->state->Poll(
      receive_port, message, message_size);
}

extern "C" void nexus_web_frame_broker_resolver_close(
    NexusWebFrameBrokerResolver* resolver) {
  if (!resolver || !*resolver) {
    return;
  }
  std::unique_ptr<ResolverHandle> handle(
      static_cast<ResolverHandle*>(*resolver));
  *resolver = nullptr;
  handle->state->Close();
}
