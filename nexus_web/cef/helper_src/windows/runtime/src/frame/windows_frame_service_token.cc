#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "frame/windows_frame_service.h"

bool WindowsFrameService::RevokeFrameToken(SurfaceRing* ring,
                                           std::size_t ring_slot,
                                           OwnedRingTexture* entry) {
  if (ring == nullptr || entry == nullptr || ring->shared_memory == nullptr ||
      ring_slot >= NEXUS_WEB_WINDOWS_FRAME_TOKEN_CAPACITY) {
    return true;
  }
  NexusWebWindowsFrameHandleToken* token =
      &ring->shared_memory->tokens[ring_slot];
  const bool identity_matches =
      token->helper_pid == ring->helper_pid &&
      token->helper_session_id == ring->helper_session_id &&
      token->host_pid == static_cast<std::uint32_t>(ring->host_pid) &&
      token->ring_slot == ring_slot &&
      token->helper_creation_time == ring->helper_creation_time &&
      token->generation == ring->generation &&
      token->token_sequence == entry->token_sequence &&
      token->helper_handle == reinterpret_cast<std::uintptr_t>(
                                  entry->shared_handle.Get());
  if (!identity_matches) {
    return true;
  }
  for (;;) {
    const LONG state = InterlockedCompareExchange(
        reinterpret_cast<volatile LONG*>(&token->state), 0, 0);
    if (state == NEXUS_WEB_WINDOWS_FRAME_TOKEN_EMPTY ||
        state == NEXUS_WEB_WINDOWS_FRAME_TOKEN_CONSUMED ||
        state == NEXUS_WEB_WINDOWS_FRAME_TOKEN_REVOKED) {
      return true;
    }
    if (state == NEXUS_WEB_WINDOWS_FRAME_TOKEN_PREPARED ||
        state == NEXUS_WEB_WINDOWS_FRAME_TOKEN_OFFERED) {
      if (InterlockedCompareExchange(
              reinterpret_cast<volatile LONG*>(&token->state),
              NEXUS_WEB_WINDOWS_FRAME_TOKEN_REVOKED, state) == state) {
        return true;
      }
      continue;
    }
    if (state != NEXUS_WEB_WINDOWS_FRAME_TOKEN_CLAIMED) {
      return false;
    }
    if (ring->host_process.IsValid() &&
        WaitForSingleObject(ring->host_process.Get(), 0) == WAIT_OBJECT_0) {
      return true;
    }
    /* Never block the CEF UI thread on an in-progress host claim. Retaining the
       dependency graph is safe; a later token offer can proceed after the host
       finishes the CLAIMED -> CONSUMED transition. */
    return false;
  }
}

bool WindowsFrameService::ReleaseSurfaceRing(SurfaceRing* ring) {
  if (ring == nullptr) {
    return true;
  }
  std::size_t unresolved_release_count = 0;
  for (std::size_t index = 0; index < ring->entries.size(); ++index) {
    OwnedRingTexture& entry = ring->entries[index];
    const bool token_resolved = RevokeFrameToken(ring, index, &entry);
    if (!token_resolved) {
      return false;
    }
    if (entry.release_ownership_unresolved) {
      ++unresolved_release_count;
    }
  }
  if (quarantined_entries_.size() > kMaxQuarantinedEntries ||
      unresolved_release_count >
          kMaxQuarantinedEntries - quarantined_entries_.size()) {
    terminal_ = true;
    return false;
  }
  for (OwnedRingTexture& entry : ring->entries) {
    if (entry.release_ownership_unresolved) {
      quarantined_entries_.push_back(std::move(entry));
      continue;
    }
    entry.shared_handle.Reset();
    entry.mutex.Reset();
    entry.texture.Reset();
    entry.token_sequence = 0;
    entry.unusable = false;
    entry.release_ownership_unresolved = false;
  }
  ring->entries.clear();
  ring->host_process.Reset();
  ring->width = 0;
  ring->height = 0;
  ring->format = DXGI_FORMAT_UNKNOWN;
  ring->named = false;
  ring->next_index = 0;
  ring->helper_pid = 0;
  ring->helper_session_id = 0;
  ring->helper_creation_time = 0;
  ring->host_pid = 0;
  /* generation stays monotonic so a later rebuild cannot alias an imported
     generation that the native side has already observed. */
  return true;
}

void WindowsFrameService::CommitSurfaceRingReplacement(SurfaceRing* ring) {
  if (ring == nullptr || !ring->pending_replacement.has_value()) {
    return;
  }
  RingReplacement replacement = std::move(*ring->pending_replacement);
  ring->pending_replacement.reset();
  ring->entries = std::move(replacement.entries);
  ring->host_process = std::move(replacement.host_process);
  ring->width = replacement.width;
  ring->height = replacement.height;
  ring->format = replacement.format;
  ring->named = replacement.named;
  ring->generation = replacement.generation;
  ring->next_index = 0;
  ring->helper_pid = replacement.helper_pid;
  ring->helper_session_id = replacement.helper_session_id;
  ring->helper_creation_time = replacement.helper_creation_time;
  ring->host_pid = replacement.host_pid;
}

void WindowsFrameService::DiscardSurfaceRingReplacement(SurfaceRing* ring) {
  if (ring != nullptr) {
    ring->pending_replacement.reset();
  }
}
