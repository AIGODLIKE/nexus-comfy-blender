#include "nexus_web_bridge_windows_internal.h"
#include "nexus_web_bridge_windows_raii.h"

#include <bcrypt.h>

#include <cstdint>

namespace {

using nexus_web::windows::UniqueWinHandle;

class ScopedMappedView {
 public:
  ScopedMappedView() = default;
  explicit ScopedMappedView(void* view) : view_(view) {}
  ~ScopedMappedView() {
    if (view_ != nullptr) {
      UnmapViewOfFile(view_);
    }
  }
  ScopedMappedView(const ScopedMappedView&) = delete;
  ScopedMappedView& operator=(const ScopedMappedView&) = delete;

  void* Get() const { return view_; }
  void* Release() {
    void* view = view_;
    view_ = nullptr;
    return view;
  }

 private:
  void* view_ = nullptr;
};

class ScopedBcryptHash {
 public:
  ScopedBcryptHash() = default;
  ~ScopedBcryptHash() {
    if (value_ != nullptr) {
      BCryptDestroyHash(value_);
    }
  }
  ScopedBcryptHash(const ScopedBcryptHash&) = delete;
  ScopedBcryptHash& operator=(const ScopedBcryptHash&) = delete;

  BCRYPT_HASH_HANDLE Get() const { return value_; }
  BCRYPT_HASH_HANDLE* Out() { return &value_; }

 private:
  BCRYPT_HASH_HANDLE value_ = nullptr;
};

int CreateSharedFrameChannel(const wchar_t* mapping_name,
                             HANDLE* out_mapping,
                             void** out_view) {
  if (out_mapping == nullptr || out_view == nullptr) {
    return 0;
  }
  *out_mapping = nullptr;
  *out_view = nullptr;
  if (mapping_name == nullptr) {
    return 0;
  }

  UniqueWinHandle mapping(CreateFileMappingW(
      INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0,
      static_cast<DWORD>(sizeof(NexusWebWindowsFrameSharedMemory)),
      mapping_name));
  if (!mapping.IsValid()) {
    return 0;
  }
  ScopedMappedView view(MapViewOfFile(
      mapping.Get(), FILE_MAP_READ | FILE_MAP_WRITE, 0, 0,
      sizeof(NexusWebWindowsFrameSharedMemory)));
  if (view.Get() == nullptr) {
    return 0;
  }
  *out_mapping = mapping.Release();
  *out_view = view.Release();
  return 1;
}

int HmacSha256Digest(BCRYPT_ALG_HANDLE algorithm,
                     const std::uint8_t* key,
                     std::uint32_t key_len,
                     const char* message,
                     std::uint32_t message_len,
                     std::uint8_t* digest,
                     std::uint32_t digest_size) {
  if (algorithm == nullptr || message == nullptr || digest == nullptr ||
      digest_size != 32u || (key_len != 0u && key == nullptr)) {
    return 0;
  }
  ScopedBcryptHash hash;
  unsigned char empty_key = 0;
  PUCHAR key_pointer = key_len == 0u
                           ? &empty_key
                           : const_cast<PUCHAR>(key);
  if (BCryptCreateHash(algorithm, hash.Out(), nullptr, 0, key_pointer,
                       static_cast<ULONG>(key_len), 0) != 0) {
    return 0;
  }
  if (BCryptHashData(
          hash.Get(),
          reinterpret_cast<PUCHAR>(const_cast<char*>(message)),
          static_cast<ULONG>(message_len), 0) != 0) {
    return 0;
  }
  return BCryptFinishHash(hash.Get(), digest,
                          static_cast<ULONG>(digest_size), 0) == 0;
}

std::uint64_t FileTimeValue(const FILETIME& value) {
  ULARGE_INTEGER integer{};
  integer.LowPart = value.dwLowDateTime;
  integer.HighPart = value.dwHighDateTime;
  return integer.QuadPart;
}

struct FrameSourceIdentity {
  std::uint32_t helper_pid = 0;
  std::uint32_t helper_session_id = 0;
  std::uint32_t host_pid = 0;
  std::uint64_t helper_creation_time = 0;
  std::uint64_t token_sequence = 0;
  std::uint64_t helper_handle = 0;
};

bool ParseFrameSourceIdentity(const char* frame_text,
                              FrameSourceIdentity* identity,
                              char* message,
                              std::uint32_t message_size) {
  if (frame_text == nullptr || identity == nullptr ||
      !nexus_bridge_parse_u32_auto(
          nexus_bridge_find_value(frame_text, "helper_pid"),
          &identity->helper_pid) ||
      !nexus_bridge_parse_u32_auto(
          nexus_bridge_find_value(frame_text, "helper_session_id"),
          &identity->helper_session_id) ||
      !nexus_bridge_parse_u32_auto(
          nexus_bridge_find_value(frame_text, "host_pid"),
          &identity->host_pid)) {
    nexus_bridge_copy_message(message, message_size,
                              "windows frame source identity missing");
    return false;
  }
  identity->helper_creation_time = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "helper_creation_time"));
  identity->token_sequence = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "token_sequence"));
  identity->helper_handle = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "helper_source_handle"));
  if (identity->helper_pid == 0 || identity->helper_creation_time == 0 ||
      identity->token_sequence == 0 || identity->helper_handle == 0 ||
      identity->host_pid != GetCurrentProcessId()) {
    nexus_bridge_copy_message(message, message_size,
                              "windows frame source identity invalid");
    return false;
  }
  return true;
}

bool FrameTokenMatches(const NexusWebWindowsFrameHandleToken& token,
                       const FrameSourceIdentity& identity,
                       std::uint64_t generation,
                       std::uint32_t ring_slot) {
  return token.helper_pid == identity.helper_pid &&
         token.helper_session_id == identity.helper_session_id &&
         token.host_pid == identity.host_pid && token.ring_slot == ring_slot &&
         token.helper_creation_time == identity.helper_creation_time &&
         token.generation == generation &&
         token.token_sequence == identity.token_sequence &&
         token.helper_handle == identity.helper_handle;
}

bool OpenVerifiedHelperProcess(const FrameSourceIdentity& identity,
                               UniqueWinHandle* process,
                               char* message,
                               std::uint32_t message_size) {
  *process->Put() = OpenProcess(
      PROCESS_DUP_HANDLE | PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE,
      FALSE, identity.helper_pid);
  if (!process->IsValid()) {
    nexus_bridge_copy_message(message, message_size,
                              "windows frame helper process unavailable");
    return false;
  }
  FILETIME created{};
  FILETIME exited{};
  FILETIME kernel{};
  FILETIME user{};
  DWORD observed_session = 0;
  if (!GetProcessTimes(process->Get(), &created, &exited, &kernel, &user) ||
      !ProcessIdToSessionId(identity.helper_pid, &observed_session) ||
      FileTimeValue(created) != identity.helper_creation_time ||
      observed_session != identity.helper_session_id) {
    nexus_bridge_copy_message(message, message_size,
                              "windows frame helper process identity mismatch");
    return false;
  }
  return true;
}

int ClaimFrameSourceHandle(NexusWindowsCefGpuSlot* slot,
                           const char* frame_text,
                           std::uint64_t generation,
                           std::uint32_t ring_slot,
                           HANDLE* out_handle,
                           char* message,
                           std::uint32_t message_size) {
  if (out_handle == nullptr) {
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  *out_handle = nullptr;
  if (slot == nullptr || slot->frame_shared_memory == nullptr ||
      frame_text == nullptr ||
      ring_slot >= NEXUS_WEB_WINDOWS_FRAME_TOKEN_CAPACITY) {
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  FrameSourceIdentity identity;
  if (!ParseFrameSourceIdentity(
          frame_text, &identity, message, message_size)) {
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  NexusWebWindowsFrameHandleToken* token =
      &slot->frame_shared_memory->tokens[ring_slot];
  MemoryBarrier();
  if (!FrameTokenMatches(*token, identity, generation, ring_slot)) {
    nexus_bridge_copy_message(message, message_size,
                              "windows frame source token mismatch");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }

  if (InterlockedCompareExchange(
          reinterpret_cast<volatile LONG*>(&token->state),
          NEXUS_WEB_WINDOWS_FRAME_TOKEN_CLAIMED,
          NEXUS_WEB_WINDOWS_FRAME_TOKEN_OFFERED) !=
      NEXUS_WEB_WINDOWS_FRAME_TOKEN_OFFERED) {
    nexus_bridge_copy_message(message, message_size,
                              "windows frame source token not offered");
    // A signed descriptor can outlive its offer while a new size is published.
    return NEXUS_WEB_WINDOWS_IMPORT_STATUS_GPU_COPY_PENDING;
  }

  /* OFFERED is only a readiness flag; it is not part of the token identity.
     The producer may revoke the descriptor token checked above and publish a
     newer token in the same ring slot before this CAS. CLAIMED freezes the
     fields, so validate the complete identity again before observing the remote
     handle. A mismatch means that we claimed the newer token by mistake. In
     that case no remote operation has occurred and returning it to OFFERED is
     safe: the producer never mutates a CLAIMED token owned by a live host. */
  NexusWebWindowsFrameHandleToken expected_token{};
  expected_token.helper_pid = identity.helper_pid;
  expected_token.helper_session_id = identity.helper_session_id;
  expected_token.host_pid = identity.host_pid;
  expected_token.ring_slot = ring_slot;
  expected_token.helper_creation_time = identity.helper_creation_time;
  expected_token.generation = generation;
  expected_token.token_sequence = identity.token_sequence;
  expected_token.helper_handle = identity.helper_handle;
  NexusWebWindowsFrameHandleToken claimed_token{};
  int reoffered = 0;
  if (!nexus_bridge_finalize_claimed_frame_token(
          token, &expected_token, &claimed_token, &reoffered)) {
    nexus_bridge_copy_message(
        message, message_size,
        reoffered != 0
            ? "windows frame source token changed before claim"
            : "windows frame source token claim ownership lost");
    return reoffered != 0 ? NEXUS_WEB_WINDOWS_IMPORT_STATUS_GPU_COPY_PENDING
                         : NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }

  UniqueWinHandle helper_process;
  if (!OpenVerifiedHelperProcess(
          identity, &helper_process, message, message_size)) {
    const LONG rollback_state = InterlockedCompareExchange(
        reinterpret_cast<volatile LONG*>(&token->state),
        NEXUS_WEB_WINDOWS_FRAME_TOKEN_OFFERED,
        NEXUS_WEB_WINDOWS_FRAME_TOKEN_CLAIMED);
    if (rollback_state != NEXUS_WEB_WINDOWS_FRAME_TOKEN_CLAIMED) {
      slot->source_token_terminal = 1u;
      nexus_bridge_copy_message(
          message, message_size,
          "windows frame source token rollback lost; surface rebuild required");
    }
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }

  UniqueWinHandle local_handle;
  const BOOL duplicated = DuplicateHandle(
      helper_process.Get(), reinterpret_cast<HANDLE>(
                               static_cast<std::uintptr_t>(
                                   claimed_token.helper_handle)),
      GetCurrentProcess(), local_handle.Put(), 0, FALSE,
      DUPLICATE_SAME_ACCESS);
  InterlockedExchange(reinterpret_cast<volatile LONG*>(&token->state),
                      NEXUS_WEB_WINDOWS_FRAME_TOKEN_CONSUMED);
  if (!duplicated || !local_handle.IsValid()) {
    slot->source_token_terminal = 1u;
    nexus_bridge_copy_message(message, message_size,
                              "windows frame source duplication failed; surface rebuild required");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  *out_handle = local_handle.Release();
  return NEXUS_WEB_BRIDGE_STATUS_OK;
}

}  // namespace

extern "C" int nexus_bridge_create_shared_frame_channel_candidate(
    const wchar_t* mapping_name,
    HANDLE* out_mapping,
    void** out_view) {
  try {
    return CreateSharedFrameChannel(mapping_name, out_mapping, out_view);
  } catch (...) {
    return 0;
  }
}

extern "C" int nexus_bridge_hmac_sha256_digest(
    void* algorithm,
    const std::uint8_t* key,
    std::uint32_t key_len,
    const char* message,
    std::uint32_t message_len,
    std::uint8_t* digest,
    std::uint32_t digest_size) {
  try {
    return HmacSha256Digest(
        static_cast<BCRYPT_ALG_HANDLE>(algorithm), key, key_len, message,
        message_len, digest, digest_size);
  } catch (...) {
    return 0;
  }
}

extern "C" int nexus_bridge_claim_frame_source_handle(
    NexusWindowsCefGpuSlot* slot,
    const char* frame_text,
    std::uint64_t generation,
    std::uint32_t ring_slot,
    HANDLE* out_handle,
    char* message,
    std::uint32_t message_size) {
  try {
    return ClaimFrameSourceHandle(slot, frame_text, generation, ring_slot,
                                  out_handle, message, message_size);
  } catch (...) {
    if (out_handle != nullptr) {
      *out_handle = nullptr;
    }
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
}
