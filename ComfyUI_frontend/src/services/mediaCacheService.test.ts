import { afterEach, describe, expect, it, vi } from 'vitest'
import { fetchTemplate } from '@/nexus/templateTransport'

import { disposeMediaCache, useMediaCache } from './mediaCacheService'

vi.hoisted(() => vi.spyOn(window, 'addEventListener'))
vi.mock(import('@/nexus/templateTransport'))

function unloadCalls(calls: unknown[][]) {
  return calls.filter(([type]) => type === 'beforeunload')
}

const unloadListenersAddedAtImport = unloadCalls(
  vi.mocked(window.addEventListener).mock.calls
).length

describe('mediaCacheService', () => {
  afterEach(() => disposeMediaCache())

  it('loads official template previews through the plugin download channel', async () => {
    vi.mocked(fetchTemplate).mockResolvedValue(new Response('preview bytes'))
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:template-preview')
    const media = await useMediaCache().getCachedMedia(
      'https://cloud.comfy.org/templates/example-1.webp'
    )
    expect(media.error).toBeUndefined()
    expect(await media.blob?.text()).toBe('preview bytes')
    expect(media.objectUrl).toBe('blob:template-preview')
  })

  it('waits for one shared download before completing concurrent preview requests', async () => {
    let finish!: (response: Response) => void
    vi.mocked(fetchTemplate).mockReturnValue(
      new Promise((resolve) => {
        finish = resolve
      })
    )
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:shared-preview')
    const cache = useMediaCache()
    const src = 'https://cloud.comfy.org/templates/shared-1.webp'
    const first = cache.getCachedMedia(src)
    let completed = false
    const second = cache.getCachedMedia(src).then((media) => {
      completed = true
      return media
    })

    await Promise.resolve()
    expect(completed).toBe(false)
    finish(new Response('preview bytes'))
    const results = await Promise.all([first, second])
    expect(results.map((media) => media.objectUrl)).toEqual([
      'blob:shared-preview',
      'blob:shared-preview'
    ])
    expect(fetchTemplate).toHaveBeenCalledTimes(1)
  })

  it('can load an available preview after an earlier request failed', async () => {
    vi.mocked(fetchTemplate)
      .mockResolvedValueOnce(new Response('', { status: 503 }))
      .mockResolvedValueOnce(new Response('recovered preview'))
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:recovered-preview')
    const cache = useMediaCache()
    const src = 'https://cloud.comfy.org/templates/recovered-1.webp'

    expect((await cache.getCachedMedia(src)).error).toBe(true)
    const recovered = await cache.getCachedMedia(src)
    expect(recovered.error).toBeUndefined()
    expect(await recovered.blob?.text()).toBe('recovered preview')
    expect(fetchTemplate).toHaveBeenCalledTimes(2)
  })

  it('keeps a downloaded preview reusable when it scrolls out of view', async () => {
    vi.mocked(fetchTemplate).mockResolvedValue(new Response('preview bytes'))
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:reusable-preview')
    const revoke = vi.spyOn(URL, 'revokeObjectURL')
    const cache = useMediaCache()
    const src = 'https://cloud.comfy.org/templates/reusable-1.webp'

    await cache.getCachedMedia(src)
    cache.acquireUrl(src)
    cache.releaseUrl('blob:reusable-preview')
    expect(revoke).not.toHaveBeenCalled()
    expect((await cache.getCachedMedia(src)).objectUrl).toBe(
      'blob:reusable-preview'
    )
    expect(fetchTemplate).toHaveBeenCalledTimes(1)
    cache.clearCache()
    expect(revoke).toHaveBeenCalledWith('blob:reusable-preview')
  })

  it('discards a cleared download without interrupting a replacement download', async () => {
    let finishOld!: (response: Response) => void
    let finishCurrent!: (response: Response) => void
    vi.mocked(fetchTemplate)
      .mockReturnValueOnce(
        new Promise((resolve) => {
          finishOld = resolve
        })
      )
      .mockReturnValueOnce(
        new Promise((resolve) => {
          finishCurrent = resolve
        })
      )
    const createUrl = vi
      .spyOn(URL, 'createObjectURL')
      .mockReturnValue('blob:current')
    const cache = useMediaCache()
    const src = 'https://cloud.comfy.org/templates/cleared-1.webp'
    const old = cache.getCachedMedia(src)
    const signal = vi.mocked(fetchTemplate).mock.calls[0][1]
    cache.clearCache()
    const current = cache.getCachedMedia(src)

    expect(signal?.aborted).toBe(true)
    finishOld(new Response('obsolete preview'))
    expect((await old).error).toBe(true)
    const shared = cache.getCachedMedia(src)
    finishCurrent(new Response('current preview'))
    const results = await Promise.all([current, shared])
    expect(results.map((media) => media.objectUrl)).toEqual([
      'blob:current',
      'blob:current'
    ])
    expect(fetchTemplate).toHaveBeenCalledTimes(2)
    expect(createUrl).toHaveBeenCalledTimes(1)
    expect(cache.cache.get(src)?.objectUrl).toBe('blob:current')
  })

  it('keeps retired cache handles separate from the replacement cache', async () => {
    vi.mocked(fetchTemplate)
      .mockResolvedValueOnce(new Response('old preview'))
      .mockResolvedValueOnce(new Response('current preview'))
    vi.spyOn(URL, 'createObjectURL')
      .mockReturnValueOnce('blob:old')
      .mockReturnValueOnce('blob:current')
    const src = 'https://cloud.comfy.org/templates/lifecycle-1.webp'
    const old = useMediaCache()
    await old.getCachedMedia(src)
    old.acquireUrl(src)
    disposeMediaCache()
    const current = useMediaCache()
    await current.getCachedMedia(src)
    current.acquireUrl(src)

    old.clearCache()
    old.releaseUrl('blob:old')
    expect((await old.getCachedMedia(src)).error).toBe(true)
    expect(current.cache.get(src)?.objectUrl).toBe('blob:current')
    expect(fetchTemplate).toHaveBeenCalledTimes(2)
  })

  it('does not publish an image cleared while its response body is being read', async () => {
    let finish!: () => void
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        finish = () => {
          controller.enqueue(new TextEncoder().encode('preview bytes'))
          controller.close()
        }
      }
    })
    vi.mocked(fetchTemplate).mockResolvedValue(new Response(body))
    const createUrl = vi.spyOn(URL, 'createObjectURL')
    const cache = useMediaCache()
    const src = 'https://cloud.comfy.org/templates/streamed-1.webp'
    const pending = cache.getCachedMedia(src)
    await Promise.resolve()

    cache.clearCache()
    finish()
    expect((await pending).error).toBe(true)
    expect(createUrl).not.toHaveBeenCalled()
    expect(cache.cache.size).toBe(0)
  })

  it('retires a failed image without revoking another consumer or its replacement', async () => {
    vi.mocked(fetchTemplate)
      .mockResolvedValueOnce(new Response('failed image'))
      .mockResolvedValueOnce(new Response('replacement image'))
    vi.spyOn(URL, 'createObjectURL')
      .mockReturnValueOnce('blob:failed')
      .mockReturnValueOnce('blob:replacement')
    const revoke = vi.spyOn(URL, 'revokeObjectURL')
    const src = 'https://cloud.comfy.org/templates/decoded-1.webp'
    const cache = useMediaCache()
    await cache.getCachedMedia(src)
    cache.acquireUrl(src)
    cache.acquireUrl(src)

    cache.invalidateUrl(src, 'blob:failed')
    cache.releaseUrl('blob:failed')
    expect(revoke).not.toHaveBeenCalled()
    await cache.getCachedMedia(src)
    cache.acquireUrl(src)
    cache.invalidateUrl(src, 'blob:failed')
    cache.releaseUrl('blob:failed')
    expect(revoke.mock.calls).toEqual([['blob:failed']])
    expect(cache.cache.get(src)?.objectUrl).toBe('blob:replacement')
    cache.releaseUrl('blob:replacement')
    cache.clearCache()
    expect(revoke.mock.calls).toEqual([['blob:failed'], ['blob:replacement']])
  })

  it('retains an expired visible image until it is released and cache cleanup runs', async () => {
    vi.mocked(fetchTemplate).mockResolvedValue(new Response('preview bytes'))
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:visible')
    const revoke = vi.spyOn(URL, 'revokeObjectURL')
    const src = 'https://cloud.comfy.org/templates/visible-1.webp'
    const cache = useMediaCache({ maxAge: 1000 })
    await cache.getCachedMedia(src)
    cache.acquireUrl(src)

    await vi.advanceTimersByTimeAsync(5 * 60 * 1000)
    expect(revoke).not.toHaveBeenCalled()
    cache.releaseUrl('blob:visible')
    await vi.advanceTimersByTimeAsync(5 * 60 * 1000)
    expect(revoke).toHaveBeenCalledWith('blob:visible')
    expect(cache.cache.has(src)).toBe(false)
  })

  describe('lifecycle', () => {
    it('can load previews after a pending window close is cancelled', async () => {
      vi.mocked(fetchTemplate)
        .mockResolvedValueOnce(new Response('before close'))
        .mockResolvedValueOnce(new Response('after cancelled close'))
      vi.spyOn(URL, 'createObjectURL')
        .mockReturnValueOnce('blob:before-close')
        .mockReturnValueOnce('blob:after-cancel')
      const src = 'https://cloud.comfy.org/templates/cancelled-1.webp'
      const cache = useMediaCache()
      await cache.getCachedMedia(src)

      const close = new Event('beforeunload', { cancelable: true })
      close.preventDefault()
      window.dispatchEvent(close)
      const preview = await cache.getCachedMedia(src)
      expect(preview.error).toBeUndefined()
      expect(preview.objectUrl).toBe('blob:after-cancel')
    })

    it('registers no unload listener at import', () => {
      expect(unloadListenersAddedAtImport).toBe(0)
    })

    it('owns its unload listener and cleanup interval from creation until disposal', () => {
      vi.useFakeTimers()
      const addListener = vi.spyOn(window, 'addEventListener')
      const removeListener = vi.spyOn(window, 'removeEventListener')

      useMediaCache()
      useMediaCache()
      expect(unloadCalls(addListener.mock.calls)).toHaveLength(1)
      expect(vi.getTimerCount()).toBe(1)

      disposeMediaCache()
      expect(unloadCalls(removeListener.mock.calls)).toEqual([
        ['beforeunload', unloadCalls(addListener.mock.calls)[0][1]]
      ])
      expect(vi.getTimerCount()).toBe(0)
    })
  })

  describe('URL reference counting', () => {
    it('should handle URL acquisition for non-existent cache entry', () => {
      const { acquireUrl } = useMediaCache()

      const url = acquireUrl('non-existent.jpg')
      expect(url).toBeUndefined()
    })

    it('should handle URL release for non-existent cache entry', () => {
      const { releaseUrl } = useMediaCache()

      // Should not throw error
      expect(() => releaseUrl('non-existent.jpg')).not.toThrow()
    })
  })
})
