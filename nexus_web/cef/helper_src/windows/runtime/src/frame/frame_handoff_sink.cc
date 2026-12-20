#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "frame/frame_handoff_sink.h"

#include <cstring>
#include <sstream>

#include "win/hmac.h"

namespace {

LONG LoadTokenState(const NexusWebWindowsFrameHandleToken* token) {
  return InterlockedCompareExchange(
      reinterpret_cast<volatile LONG*>(
          const_cast<volatile std::int32_t*>(&token->state)),
      0, 0);
}

bool TokenIdentityMatches(const NexusWebWindowsFrameHandleToken& token,
                          const FrameDescriptor& descriptor) {
  return token.helper_pid == descriptor.helper_pid &&
         token.helper_session_id == descriptor.helper_session_id &&
         token.host_pid == static_cast<std::uint32_t>(descriptor.host_pid) &&
         token.ring_slot == descriptor.ring_slot &&
         token.helper_creation_time == descriptor.helper_creation_time &&
         token.generation == descriptor.generation &&
         token.token_sequence == descriptor.token_sequence &&
         token.helper_handle == reinterpret_cast<std::uintptr_t>(
                                    descriptor.helper_shared_handle);
}

bool PrepareTokenOffer(NexusWebWindowsFrameSharedMemory* shared,
                       const FrameDescriptor& descriptor) {
  if (descriptor.ring_slot >= NEXUS_WEB_WINDOWS_FRAME_TOKEN_CAPACITY ||
      descriptor.helper_shared_handle == nullptr || descriptor.helper_pid == 0 ||
      descriptor.helper_creation_time == 0 || descriptor.token_sequence == 0 ||
      descriptor.generation == 0) {
    return false;
  }
  NexusWebWindowsFrameHandleToken* token =
      &shared->tokens[descriptor.ring_slot];
  const LONG state = LoadTokenState(token);
  if (TokenIdentityMatches(*token, descriptor) &&
      (state == NEXUS_WEB_WINDOWS_FRAME_TOKEN_OFFERED ||
       state == NEXUS_WEB_WINDOWS_FRAME_TOKEN_CLAIMED ||
       state == NEXUS_WEB_WINDOWS_FRAME_TOKEN_CONSUMED)) {
    return true;
  }
  if (state == NEXUS_WEB_WINDOWS_FRAME_TOKEN_OFFERED ||
      state == NEXUS_WEB_WINDOWS_FRAME_TOKEN_CLAIMED) {
    return false;
  }
  if (state != NEXUS_WEB_WINDOWS_FRAME_TOKEN_EMPTY &&
      state != NEXUS_WEB_WINDOWS_FRAME_TOKEN_CONSUMED &&
      state != NEXUS_WEB_WINDOWS_FRAME_TOKEN_REVOKED) {
    return false;
  }
  InterlockedExchange(reinterpret_cast<volatile LONG*>(&token->state),
                      NEXUS_WEB_WINDOWS_FRAME_TOKEN_PREPARED);
  token->helper_pid = descriptor.helper_pid;
  token->helper_session_id = descriptor.helper_session_id;
  token->host_pid = static_cast<std::uint32_t>(descriptor.host_pid);
  token->ring_slot = descriptor.ring_slot;
  token->reserved = 0;
  token->helper_creation_time = descriptor.helper_creation_time;
  token->generation = descriptor.generation;
  token->token_sequence = descriptor.token_sequence;
  token->helper_handle = reinterpret_cast<std::uintptr_t>(
      descriptor.helper_shared_handle);
  MemoryBarrier();
  InterlockedExchange(reinterpret_cast<volatile LONG*>(&token->state),
                      NEXUS_WEB_WINDOWS_FRAME_TOKEN_OFFERED);
  return true;
}

bool WriteSharedFrameDescriptor(NexusWebWindowsFrameSharedMemory* shared,
                                const std::string& text,
                                std::uint64_t sequence,
                                const FrameDescriptor& descriptor) {
  if (shared == nullptr || text.empty() ||
      text.size() >= NEXUS_WEB_WINDOWS_FRAME_SHARED_TEXT_CAPACITY ||
      sequence == 0) {
    return false;
  }
  shared->magic = NEXUS_WEB_WINDOWS_FRAME_SHARED_MAGIC;
  shared->version = NEXUS_WEB_WINDOWS_FRAME_SHARED_VERSION;
  shared->state = NEXUS_WEB_WINDOWS_FRAME_SHARED_STATE_WRITING;
  MemoryBarrier();
  if (!PrepareTokenOffer(shared, descriptor)) {
    shared->state = NEXUS_WEB_WINDOWS_FRAME_SHARED_STATE_EMPTY;
    return false;
  }
  std::memcpy(shared->text, text.data(), text.size());
  shared->text[text.size()] = '\0';
  shared->text_length = static_cast<std::uint32_t>(text.size());
  shared->sequence = sequence;
  MemoryBarrier();
  shared->state = NEXUS_WEB_WINDOWS_FRAME_SHARED_STATE_READY;
  return true;
}

}  // namespace

FrameHandoffResult WriteFrameDescriptor(
    const FrameDescriptor& descriptor,
    const std::vector<std::uint8_t>& frame_key) {
  FrameHandoffResult result;
  if (descriptor.host_pid <= 0 || descriptor.shared_memory == nullptr) {
    return result;
  }
  if (descriptor.helper_shared_handle == nullptr || descriptor.helper_pid == 0 ||
      descriptor.helper_creation_time == 0 || descriptor.token_sequence == 0) {
    result.status = FrameHandoffStatus::kFailed;
    result.log_line = "frame_handoff: no_helper_source_token";
    return result;
  }

  std::ostringstream payload;
  payload << "status=ready\n";
  payload << "surface_id=" << descriptor.surface_id << "\n";
  payload << "frame=" << descriptor.frame << "\n";
  payload << "host_pid=" << descriptor.host_pid << "\n";
  payload << "helper_pid=" << descriptor.helper_pid << "\n";
  payload << "helper_session_id=" << descriptor.helper_session_id << "\n";
  payload << "helper_creation_time=0x" << std::hex
          << descriptor.helper_creation_time << "\n";
  payload << "helper_source_handle=0x"
          << reinterpret_cast<std::uintptr_t>(descriptor.helper_shared_handle)
          << "\n";
  payload << "token_sequence=0x" << descriptor.token_sequence << std::dec
          << "\n";
  payload << "width=" << descriptor.width << "\n";
  payload << "height=" << descriptor.height << "\n";
  payload << "format=" << descriptor.format << "\n";
  payload << "adapter_luid_low=0x" << std::hex << descriptor.adapter_luid.LowPart
          << "\n";
  payload << "adapter_luid_high=0x"
          << static_cast<std::uint32_t>(descriptor.adapter_luid.HighPart)
          << std::dec << "\n";
  payload << "capture_counter=" << descriptor.capture_counter << "\n";
  // The producer ring identity: a monotonic per-surface generation and the index
  // inside the reused shared-texture ring. The native importer imports each
  // (generation, ring) once and reuses it; a new generation forces a re-import.
  payload << "texture_generation=" << descriptor.generation << "\n";
  payload << "ring_slot=" << descriptor.ring_slot << "\n";
  // Authenticate the descriptor: HMAC the whole body with the per-surface frame
  // key and append it as the final line. The native consumer recomputes the mac
  // over the identical byte range and rejects anything that does not match, so a
  // forged or tampered descriptor cannot drive an import. The key is empty only
  // for probe/diagnostic helpers that never hand frames to the native bridge.
  if (!frame_key.empty()) {
    const std::string frame_mac = HmacSha256Hex(frame_key, payload.str());
    if (frame_mac.empty()) {
      result.status = FrameHandoffStatus::kFailed;
      result.log_line = "frame_handoff: frame_mac_failed";
      return result;
    }
    payload << "frame_mac=" << frame_mac << "\n";
  }
  if (!WriteSharedFrameDescriptor(descriptor.shared_memory,
                                  payload.str(),
                                  descriptor.frame,
                                  descriptor)) {
    result.status = FrameHandoffStatus::kFailed;
    result.log_line = "frame_handoff: shared_memory_publish_failed";
    return result;
  }

  result.status = FrameHandoffStatus::kPublished;
  return result;
}
