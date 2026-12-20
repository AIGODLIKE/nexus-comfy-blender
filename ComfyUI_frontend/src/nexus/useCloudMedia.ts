import {
  computed,
  onScopeDispose,
  ref,
  shallowReactive,
  toValue,
  watch
} from 'vue'
import type { MaybeRefOrGetter } from 'vue'

import { reportError } from '@/platform/telemetry/reportError'

import { cloudMediaRoute, resolveCloudMedia } from './resourceTransport'
import { resourceSessionKey } from './cloudSession'

export function useCloudMedia(source: MaybeRefOrGetter<string | undefined>) {
  return useCloudMediaState(source).url
}

export function useCloudMediaState(
  source: MaybeRefOrGetter<string | undefined>
) {
  const resolved = ref('')
  const failed = ref(false)
  const retryCount = ref(0)
  const isCloudMedia = computed(() => !!cloudMediaRoute(toValue(source) ?? ''))
  watch(
    [() => toValue(source), resourceSessionKey, retryCount],
    async (
      [url, session, attempt],
      [previousUrl, previousSession, previousAttempt],
      onCleanup
    ) => {
      const controller = new AbortController()
      onCleanup(() => controller.abort())
      resolved.value = ''
      failed.value = false
      if (!url || !isCloudMedia.value) return
      const refresh =
        attempt !== previousAttempt &&
        url === previousUrl &&
        session === previousSession
      const reportFailure = (error: unknown) => {
        if (controller.signal.aborted) return
        failed.value = true
        reportError(error, {
          surface: 'assets',
          errorType: 'error_loading_asset'
        })
      }
      try {
        const result = await resolveCloudMedia(url, controller.signal, {
          refresh
        })
        if (controller.signal.aborted) return
        if (result.ok) resolved.value = result.url
        else reportFailure(new Error(result.message))
      } catch (error) {
        reportFailure(error)
      }
    },
    { immediate: true }
  )
  return {
    url: computed(() =>
      isCloudMedia.value ? resolved.value : (toValue(source) ?? '')
    ),
    isCloudMedia,
    failed,
    retry: () => {
      retryCount.value++
    }
  }
}

export function useCloudMediaList(source: MaybeRefOrGetter<readonly string[]>) {
  const reads = shallowReactive(
    new Map<string, { url: string; controller: AbortController }>()
  )
  const session = ref<string>()

  function clear() {
    for (const read of reads.values()) read.controller.abort()
    reads.clear()
  }

  onScopeDispose(clear)
  watch(
    [() => [...toValue(source)], resourceSessionKey],
    ([urls, nextSession]) => {
      if (session.value !== nextSession) {
        clear()
        session.value = nextSession
      }
      const requested = new Set(urls.filter((url) => cloudMediaRoute(url)))
      for (const [url, read] of reads) {
        if (requested.has(url)) continue
        read.controller.abort()
        reads.delete(url)
      }
      for (const url of requested) {
        if (reads.has(url)) continue
        const controller = new AbortController()
        reads.set(url, { url: '', controller })
        const fail = (error: unknown) => {
          if (controller.signal.aborted) return
          reads.delete(url)
          reportError(error, {
            surface: 'assets',
            errorType: 'error_loading_asset'
          })
        }
        void resolveCloudMedia(url, controller.signal).then((result) => {
          if (controller.signal.aborted) return
          if (result.ok) reads.set(url, { url: result.url, controller })
          else fail(new Error(result.message))
        }, fail)
      }
    },
    { immediate: true }
  )
  return computed(() =>
    toValue(source).map((url) =>
      cloudMediaRoute(url)
        ? session.value === resourceSessionKey()
          ? (reads.get(url)?.url ?? '')
          : ''
        : url
    )
  )
}
