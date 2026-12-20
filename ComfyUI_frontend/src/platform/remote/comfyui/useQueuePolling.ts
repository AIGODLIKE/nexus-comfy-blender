import { useTimeoutFn } from '@vueuse/core'
import { ref, watch } from 'vue'

import { useQueueStore } from '@/stores/queueStore'
import { isNexusHost } from '@/nexus/environment'
import { resourceAccountKey, resourceSessionKey } from '@/nexus/cloudSession'

const BASE_INTERVAL_MS = 8_000
const MAX_INTERVAL_MS = 32_000
const BACKOFF_MULTIPLIER = 1.5

export function useQueuePolling() {
  const queueStore = useQueueStore()
  const delay = ref(BASE_INTERVAL_MS)
  const shouldPoll = () =>
    isNexusHost()
      ? Boolean(resourceAccountKey())
      : queueStore.activeJobsCount === 1

  const { start, stop } = useTimeoutFn(
    () => {
      if (!shouldPoll() || queueStore.isLoading) return
      delay.value = Math.min(delay.value * BACKOFF_MULTIPLIER, MAX_INTERVAL_MS)
      void queueStore.update()
    },
    delay,
    { immediate: false }
  )

  function scheduleNextPoll() {
    if (shouldPoll() && !queueStore.isLoading) start()
    else stop()
  }

  watch(
    [
      () => queueStore.activeJobsCount,
      () => (isNexusHost() ? resourceSessionKey() : undefined)
    ],
    ([, session], [, previousSession]) => {
      delay.value = BASE_INTERVAL_MS
      if (session !== previousSession && resourceAccountKey())
        void queueStore.update()
      scheduleNextPoll()
    },
    { immediate: true }
  )

  // Reschedule after any update completes (whether from polling or
  // WebSocket events) to avoid redundant requests.
  watch(
    () => queueStore.isLoading,
    (loading, wasLoading) => {
      if (wasLoading && !loading) scheduleNextPoll()
    },
    { flush: 'sync' }
  )
}
