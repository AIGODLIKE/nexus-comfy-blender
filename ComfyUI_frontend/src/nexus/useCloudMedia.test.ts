import { expect, it, vi } from 'vitest'
import { effectScope, nextTick, ref } from 'vue'

import { resourceSessionKey } from './cloudSession'
import { cloudMediaRoute, resolveCloudMedia } from './resourceTransport'
import { useCloudMediaList } from './useCloudMedia'

vi.mock(import('./cloudSession'), () => ({ resourceSessionKey: vi.fn() }))
vi.mock(import('./resourceTransport'))

it('keeps existing pictures visible on reorder and cancels only removed reads', async () => {
  const account = ref('first')
  vi.mocked(resourceSessionKey).mockImplementation(() => account.value)
  vi.mocked(cloudMediaRoute).mockImplementation((url) =>
    url.startsWith('/api/') ? url : undefined
  )
  const pending =
    Promise.withResolvers<Awaited<ReturnType<typeof resolveCloudMedia>>>()
  vi.mocked(resolveCloudMedia).mockImplementation(async (url) =>
    url.endsWith('slow')
      ? pending.promise
      : { ok: true, url: account.value + ':' + url }
  )
  const source = ref(['/api/a', '/api/b', '/api/slow'])
  const scope = effectScope()
  const pictures = scope.run(() => useCloudMediaList(source))!
  try {
    await vi.waitFor(() =>
      expect(pictures.value).toEqual(['first:/api/a', 'first:/api/b', ''])
    )
    const slowSignal = vi.mocked(resolveCloudMedia).mock.calls[2][1]
    source.value = ['/api/b', 'blob:local', '/api/a']
    await nextTick()
    expect(pictures.value).toEqual([
      'first:/api/b',
      'blob:local',
      'first:/api/a'
    ])
    expect(resolveCloudMedia).toHaveBeenCalledTimes(3)
    expect(slowSignal?.aborted).toBe(true)

    account.value = 'second'
    expect(pictures.value).toEqual(['', 'blob:local', ''])
    pending.resolve({ ok: true, url: 'first:obsolete' })
    await vi.waitFor(() =>
      expect(pictures.value).toEqual([
        'second:/api/b',
        'blob:local',
        'second:/api/a'
      ])
    )
  } finally {
    scope.stop()
  }
})
