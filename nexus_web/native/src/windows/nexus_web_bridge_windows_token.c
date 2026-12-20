#include "nexus_web_bridge_windows_internal.h"

#include <string.h>

static int nexus_bridge_frame_token_identity_matches(
    const NexusWebWindowsFrameHandleToken* observed,
    const NexusWebWindowsFrameHandleToken* expected) {
  return observed != NULL && expected != NULL &&
         observed->helper_pid == expected->helper_pid &&
         observed->helper_session_id == expected->helper_session_id &&
         observed->host_pid == expected->host_pid &&
         observed->ring_slot == expected->ring_slot &&
         observed->helper_creation_time == expected->helper_creation_time &&
         observed->generation == expected->generation &&
         observed->token_sequence == expected->token_sequence &&
         observed->helper_handle == expected->helper_handle;
}

int nexus_bridge_finalize_claimed_frame_token(
    NexusWebWindowsFrameHandleToken* token,
    const NexusWebWindowsFrameHandleToken* expected,
    NexusWebWindowsFrameHandleToken* out_claimed,
    int* out_reoffered) {
  LONG rollback_state;
  if (out_claimed != NULL) {
    memset(out_claimed, 0, sizeof(*out_claimed));
  }
  if (out_reoffered != NULL) {
    *out_reoffered = 0;
  }
  if (token == NULL || expected == NULL || out_claimed == NULL) {
    return 0;
  }
  /* The successful OFFERED -> CLAIMED CAS performed by the caller freezes all
     identity fields. Acquire them only after that transition. */
  MemoryBarrier();
  *out_claimed = *token;
  if (nexus_bridge_frame_token_identity_matches(out_claimed, expected)) {
    return 1;
  }
  /* No remote-handle operation has happened on a mismatch. Return the token we
     accidentally claimed to OFFERED so its real descriptor can consume it. */
  rollback_state = InterlockedCompareExchange(
      (volatile LONG*)&token->state,
      NEXUS_WEB_WINDOWS_FRAME_TOKEN_OFFERED,
      NEXUS_WEB_WINDOWS_FRAME_TOKEN_CLAIMED);
  if (out_reoffered != NULL) {
    *out_reoffered =
        rollback_state == NEXUS_WEB_WINDOWS_FRAME_TOKEN_CLAIMED;
  }
  return 0;
}
