import { reactive } from 'vue'
import { fetchTemplate } from '@/nexus/templateTransport'

interface CachedMedia {
  src: string
  blob?: Blob
  objectUrl?: string
  error?: boolean
  isLoading: boolean
  lastAccessed: number
}

interface MediaCacheOptions {
  maxSize?: number
  maxAge?: number // in milliseconds
  preloadDistance?: number // pixels from viewport
}

interface PendingMedia {
  controller: AbortController
  promise: Promise<CachedMedia>
}

class MediaCacheService {
  public cache = reactive(new Map<string, CachedMedia>())
  private readonly maxSize: number
  private readonly maxAge: number
  private cleanupInterval: number | null = null
  private urlRefCount = new Map<string, number>()
  private inFlight = new Map<string, PendingMedia>()
  private destroyed = false
  private readonly clearBeforeUnload = () => this.clearCache()

  constructor(options: MediaCacheOptions = {}) {
    this.maxSize = options.maxSize ?? 100
    this.maxAge = options.maxAge ?? 30 * 60 * 1000
    this.startCleanupInterval()
    window.addEventListener('beforeunload', this.clearBeforeUnload)
  }

  private startCleanupInterval() {
    // Clean up every 5 minutes
    this.cleanupInterval = window.setInterval(
      () => {
        this.cleanup()
      },
      5 * 60 * 1000
    )
  }

  private cleanup() {
    const now = Date.now()
    const keysToDelete: string[] = []

    // Find expired entries
    for (const [key, entry] of Array.from(this.cache.entries())) {
      if (now - entry.lastAccessed > this.maxAge) {
        // Only revoke object URL if no components are using it
        if (entry.objectUrl) {
          const refCount = this.urlRefCount.get(entry.objectUrl) || 0
          if (refCount === 0) {
            URL.revokeObjectURL(entry.objectUrl)
            this.urlRefCount.delete(entry.objectUrl)
            keysToDelete.push(key)
          }
          // Don't delete cache entry if URL is still in use
        } else {
          keysToDelete.push(key)
        }
      }
    }

    // Remove expired entries
    keysToDelete.forEach((key) => this.cache.delete(key))

    // If still over size limit, remove oldest entries that aren't in use
    if (this.cache.size > this.maxSize) {
      const entries = Array.from(this.cache.entries())
      entries.sort((a, b) => a[1].lastAccessed - b[1].lastAccessed)

      let removedCount = 0
      const targetRemoveCount = this.cache.size - this.maxSize

      for (const [key, entry] of entries) {
        if (removedCount >= targetRemoveCount) break

        if (entry.objectUrl) {
          const refCount = this.urlRefCount.get(entry.objectUrl) || 0
          if (refCount === 0) {
            URL.revokeObjectURL(entry.objectUrl)
            this.urlRefCount.delete(entry.objectUrl)
            this.cache.delete(key)
            removedCount++
          }
        } else {
          this.cache.delete(key)
          removedCount++
        }
      }
    }
  }

  getCachedMedia(src: string): Promise<CachedMedia> {
    if (this.destroyed)
      return Promise.resolve({
        src,
        error: true,
        isLoading: false,
        lastAccessed: Date.now()
      })
    const pending = this.inFlight.get(src)
    if (pending) return pending.promise

    const entry = this.cache.get(src)
    if (entry && !entry.error) {
      entry.lastAccessed = Date.now()
      return Promise.resolve(entry)
    }

    const controller = new AbortController()
    const request = this.loadMedia(src, controller.signal).finally(() => {
      if (this.inFlight.get(src)?.promise === request) this.inFlight.delete(src)
    })
    this.inFlight.set(src, { controller, promise: request })
    return request
  }

  private async loadMedia(
    src: string,
    signal: AbortSignal
  ): Promise<CachedMedia> {
    const failed: CachedMedia = {
      src,
      error: true,
      isLoading: false,
      lastAccessed: Date.now()
    }
    this.cache.set(src, {
      src,
      isLoading: true,
      lastAccessed: Date.now()
    })

    try {
      const url = new URL(src, document.baseURI)
      const response =
        url.origin === 'https://cloud.comfy.org' &&
        url.pathname.startsWith('/templates/')
          ? await fetchTemplate(url.pathname, signal)
          : await fetch(src, { cache: 'force-cache', signal })
      if (signal.aborted) return failed
      if (!response.ok) {
        console.error(`Failed to fetch: ${response.status}`)
        this.cache.set(src, failed)
        return failed
      }

      const blob = await response.blob()
      if (signal.aborted) return failed
      const objectUrl = URL.createObjectURL(blob)

      const updatedEntry: CachedMedia = {
        src,
        blob,
        objectUrl,
        isLoading: false,
        lastAccessed: Date.now()
      }

      this.cache.set(src, updatedEntry)
      return updatedEntry
    } catch (error) {
      if (!signal.aborted) {
        console.warn('Failed to cache media:', src, error)
        this.cache.set(src, failed)
      }
      return failed
    }
  }

  acquireUrl(src: string): string | undefined {
    const entry = this.cache.get(src)
    if (entry?.objectUrl) {
      const currentCount = this.urlRefCount.get(entry.objectUrl) || 0
      this.urlRefCount.set(entry.objectUrl, currentCount + 1)
      return entry.objectUrl
    }
    return undefined
  }

  releaseUrl(url: string): void {
    const count = this.urlRefCount.get(url)
    if (count === undefined) return
    if (count > 1) {
      this.urlRefCount.set(url, count - 1)
      return
    }
    this.urlRefCount.delete(url)
    if (
      !Array.from(this.cache.values()).some((entry) => entry.objectUrl === url)
    )
      URL.revokeObjectURL(url)
  }

  invalidateUrl(src: string, url: string): void {
    if (this.cache.get(src)?.objectUrl !== url) return
    this.cache.delete(src)
    if (!this.urlRefCount.has(url)) URL.revokeObjectURL(url)
  }

  clearCache() {
    for (const pending of this.inFlight.values()) pending.controller.abort()
    this.inFlight.clear()
    const urls = new Set(this.urlRefCount.keys())
    for (const entry of this.cache.values()) {
      if (entry.objectUrl) urls.add(entry.objectUrl)
    }
    urls.forEach((url) => URL.revokeObjectURL(url))
    this.cache.clear()
    this.urlRefCount.clear()
  }

  destroy() {
    this.destroyed = true
    window.removeEventListener('beforeunload', this.clearBeforeUnload)
    if (this.cleanupInterval) {
      clearInterval(this.cleanupInterval)
      this.cleanupInterval = null
    }
    this.clearCache()
  }
}

let mediaCacheInstance: MediaCacheService | null = null

/** Destroys the shared media cache, releasing its unload listener and cleanup interval. */
export function disposeMediaCache() {
  mediaCacheInstance?.destroy()
  mediaCacheInstance = null
}

import.meta.hot?.dispose(disposeMediaCache)

export function useMediaCache(options?: MediaCacheOptions) {
  if (!mediaCacheInstance) {
    mediaCacheInstance = new MediaCacheService(options)
  }

  const instance = mediaCacheInstance
  const getCachedMedia = (src: string) => instance.getCachedMedia(src)
  const clearCache = () => instance.clearCache()
  const acquireUrl = (src: string) => instance.acquireUrl(src)
  const releaseUrl = (url: string) => instance.releaseUrl(url)
  const invalidateUrl = (src: string, url: string) =>
    instance.invalidateUrl(src, url)

  return {
    getCachedMedia,
    clearCache,
    acquireUrl,
    releaseUrl,
    invalidateUrl,
    cache: instance.cache
  }
}
