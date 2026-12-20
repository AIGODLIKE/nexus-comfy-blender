import { delay } from 'es-toolkit'
import { z } from 'zod'

import { t } from '@/i18n'
import { desktopHostUser } from '@/platform/auth/desktopHost/desktopHostSession'

import {
  createReadQueue,
  resourceRefSchema,
  runBridgeOperation
} from './bridge'
import { isNexusHost } from './environment'
import {
  cloudCapabilities,
  refreshCloudSession,
  responseMessage,
  resourceSessionKey
} from './cloudSession'
import {
  outputConnected,
  outputIdentity,
  outputAuthMode
} from './outputSession'

const replySchema = z.object({
  pending: z.boolean().optional(),
  queued: z.boolean().optional(),
  error: z.string().optional(),
  account: z.string().optional(),
  status: z.number().int().min(200).max(599).optional(),
  mime: z.string().optional(),
  ref: resourceRefSchema.optional(),
  session: z.string().optional()
})
type Failure = { ok: false; message: string; status?: number }
type MediaResult = { ok: true; url: string } | Failure

const foregroundReads = createReadQueue(2)
const mediaReads = createReadQueue(2)
const blueprintReads = createReadQueue(2)
const sharedResponses = new Map<string, Promise<Response>>()

function readQueue(route: string) {
  const path = route.split('?')[0]
  if (path.startsWith('/api/global_subgraphs')) return blueprintReads
  if (
    path === '/api/view' ||
    /^\/api\/assets\/[\w-]+\/(content|preview|thumbnail)$/.test(path)
  )
    return mediaReads
  return foregroundReads
}

function failure(error: unknown, status?: number): Failure {
  return {
    ok: false,
    ...(status ? { status } : {}),
    message: error instanceof Error ? error.message : String(error)
  }
}

async function requestCloudResource(
  route: string,
  signal?: AbortSignal,
  refresh = false
) {
  const session = resourceSessionKey()
  const queuedSince = Date.now()
  let activeSince: number | undefined
  let pollDelay = 250
  let refreshedSession = false
  try {
    const bridge = window.acquireNexusWebUI()
    for (;;) {
      signal?.throwIfAborted()
      if (session !== resourceSessionKey())
        return failure(t('nexus.nodeAccountChanged'))
      const reply = replySchema.parse(
        await runBridgeOperation(() => {
          signal?.throwIfAborted()
          if (session !== resourceSessionKey())
            return Promise.resolve({ error: t('nexus.nodeAccountChanged') })
          return bridge.action.call('plugin.nexus_comfy.cloud_resource', {
            route,
            ...(cloudCapabilities.value
              ? { session: cloudCapabilities.value.revision }
              : {}),
            ...(refresh ? { refresh: true } : {})
          })
        })
      )
      if (reply.pending) {
        if (!reply.queued) {
          refresh = false
          activeSince ??= Date.now()
        }
        if (Date.now() - (activeSince ?? queuedSince) >= 60_000)
          return failure(
            t(
              activeSince === undefined
                ? 'nexus.resourceQueueTimeout'
                : 'nexus.resourceTimeout'
            )
          )
        await delay(pollDelay, { signal })
        pollDelay = Math.min(pollDelay * 2, 1000)
        continue
      }
      if (
        (reply.status === 409 ||
          (reply.session &&
            cloudCapabilities.value &&
            reply.session !== cloudCapabilities.value.revision)) &&
        !refreshedSession
      ) {
        refreshedSession = true
        await refreshCloudSession()
        continue
      }
      if (reply.error) return failure(reply.error, reply.status)
      if (
        reply.session &&
        cloudCapabilities.value &&
        reply.session !== cloudCapabilities.value.revision
      )
        return failure(t('nexus.nodeAccountChanged'))
      if (!reply.ref || !reply.mime || !reply.status || !reply.account)
        return failure(t('nexus.resourceReplyInvalid'))
      const user = desktopHostUser.value
      const apiAccount =
        outputAuthMode.value === 'api' && outputConnected.value
          ? outputIdentity.value
          : null
      if (
        session !== resourceSessionKey() ||
        (apiAccount
          ? reply.account !== apiAccount
          : user &&
            reply.account !== JSON.stringify([user.id, user.workspaceId ?? '']))
      )
        return failure(t('nexus.nodeAccountChanged'))
      signal?.throwIfAborted()
      return {
        ok: true as const,
        ref: reply.ref,
        mime: reply.mime,
        status: reply.status
      }
    }
  } catch (error) {
    signal?.throwIfAborted()
    return failure(error)
  }
}

function errorResponse(message: string, status = 503): Response {
  return new Response(JSON.stringify({ error: message }), {
    status,
    headers: { 'Content-Type': 'application/json' }
  })
}

async function readCloudResponse(
  route: string,
  signal?: AbortSignal,
  { refresh = false }: { refresh?: boolean } = {}
): Promise<Response> {
  const session = resourceSessionKey()
  const reply = await requestCloudResource(route, signal, refresh)
  if (!reply.ok) return errorResponse(reply.message, reply.status)
  try {
    const bytes = await runBridgeOperation(() =>
      window.acquireNexusWebUI().resource.arrayBuffer(reply.ref)
    )
    signal?.throwIfAborted()
    if (session !== resourceSessionKey())
      return errorResponse(t('nexus.nodeAccountChanged'))
    return new Response(bytes, {
      status: reply.status,
      headers: { 'Content-Type': reply.mime }
    })
  } catch (error) {
    signal?.throwIfAborted()
    return errorResponse(failure(error).message)
  }
}

export async function cloudResourceRequest(
  route: string,
  signal?: AbortSignal,
  { refresh = false }: { refresh?: boolean } = {}
): Promise<Response> {
  const session = resourceSessionKey()
  const load = () =>
    session === resourceSessionKey()
      ? readCloudResponse(route, signal, { refresh })
      : Promise.resolve(errorResponse(t('nexus.nodeAccountChanged'), 409))
  if (signal) return readQueue(route)(load, signal)
  const key = JSON.stringify([session, route, refresh])
  let pending = sharedResponses.get(key)
  if (!pending) {
    pending = readQueue(route)(load).finally(() => sharedResponses.delete(key))
    sharedResponses.set(key, pending)
  }
  return (await pending).clone()
}

export function cloudMediaRoute(
  url: string,
  { preview = true }: { preview?: boolean } = {}
): string | undefined {
  if (!isNexusHost() || !url) return
  let parsed: URL
  try {
    parsed = new URL(url, document.baseURI)
  } catch {
    return
  }
  if (
    parsed.origin !== location.origin &&
    parsed.origin !== 'https://cloud.comfy.org'
  )
    return
  const path = parsed.pathname.replace(/^\/api\//, '/')
  if (
    path !== '/view' &&
    !/^\/assets\/[\w-]+\/(content|preview|thumbnail)$/.test(path)
  )
    return
  if (path === '/view') {
    const asset =
      parsed.searchParams.get('asset_id') ?? parsed.searchParams.get('id')
    if (asset && /^[\w-]+$/.test(asset)) {
      const filename = parsed.searchParams.get('filename') ?? ''
      if (!preview || !/^[a-f0-9]{64}\.(png|jpe?g|webp|gif)$/i.test(filename))
        return `/api/assets/${asset}/content`
      parsed.searchParams.delete('id')
      parsed.searchParams.set('asset_id', asset)
    }
    if (!parsed.searchParams.get('subfolder'))
      parsed.searchParams.delete('subfolder')
  }
  parsed.searchParams.delete('rand')
  parsed.searchParams.delete('t')
  parsed.searchParams.delete('preview')
  if (!preview) parsed.searchParams.delete('res')
  if (path === '/view' && preview) {
    const filename = parsed.searchParams.get('filename') ?? ''
    if (
      /\.(png|jpe?g|webp|gif)$/i.test(filename) &&
      !parsed.searchParams.has('res')
    )
      parsed.searchParams.set('res', '512')
  }
  parsed.searchParams.sort()
  return '/api' + path + parsed.search
}

const media = new Map<string, { url: string; expires: number }>()
type MediaRead = {
  controller: AbortController
  readers: number
  promise: Promise<MediaResult>
}
const pendingMedia = new Map<string, MediaRead>()
let mediaRevision = 0

function waitForMedia(
  promise: Promise<MediaResult>,
  signal?: AbortSignal
): Promise<MediaResult> {
  if (!signal) return promise
  let abort: () => void
  return new Promise<MediaResult>((resolve, reject) => {
    abort = () => reject(signal.reason)
    signal.addEventListener('abort', abort, { once: true })
    void promise.then(resolve, reject)
  }).finally(() => signal.removeEventListener('abort', abort))
}

export function cacheCloudMedia(
  source: string,
  resource: { url: string; expiresAtUnix: number }
): void {
  for (const preview of [true, false]) {
    const route = cloudMediaRoute(source, { preview })
    if (route)
      media.set(JSON.stringify([resourceSessionKey(), mediaRevision, route]), {
        url: resource.url,
        expires: resource.expiresAtUnix
      })
  }
}

export async function resolveCloudMedia(
  url: string,
  signal?: AbortSignal,
  {
    preview = true,
    refresh = false
  }: { preview?: boolean; refresh?: boolean } = {}
): Promise<MediaResult> {
  signal?.throwIfAborted()
  const route = cloudMediaRoute(url, { preview })
  if (!route) return { ok: true, url }
  const session = resourceSessionKey()
  const revision = mediaRevision
  const key = JSON.stringify([session, revision, route])
  const cached = media.get(key)
  if (!refresh && cached && cached.expires > Date.now() / 1000 + 30)
    return { ok: true, url: cached.url }
  const load = async (transfer: AbortSignal): Promise<MediaResult> => {
    try {
      if (session !== resourceSessionKey())
        return failure(t('nexus.nodeAccountChanged'))
      let reply = await requestCloudResource(route, transfer, refresh)
      if (
        preview &&
        route.startsWith('/api/view?') &&
        (reply.status === 404 || reply.status === 410)
      ) {
        const original = cloudMediaRoute(url, { preview: false })
        if (original?.startsWith('/api/assets/'))
          reply = await requestCloudResource(original, transfer, refresh)
      }
      if (!reply.ok) return reply
      if (reply.status !== 200) {
        const bytes = await runBridgeOperation(() => {
          transfer.throwIfAborted()
          return window.acquireNexusWebUI().resource.arrayBuffer(reply.ref)
        })
        const message = await responseMessage(
          new Response(bytes, { status: reply.status })
        )
        if (session !== resourceSessionKey())
          return failure(t('nexus.nodeAccountChanged'))
        return failure(message, reply.status)
      }
      const result = await runBridgeOperation(() => {
        transfer.throwIfAborted()
        return window.acquireNexusWebUI().resource.url(reply.ref)
      })
      transfer.throwIfAborted()
      if (session !== resourceSessionKey())
        return failure(t('nexus.nodeAccountChanged'))
      if (revision === mediaRevision)
        media.set(key, { url: result.url, expires: result.expiresAtUnix })
      return { ok: true, url: result.url }
    } catch (error) {
      transfer.throwIfAborted()
      return failure(error)
    }
  }
  let read = pendingMedia.get(key)
  if (!read) {
    const controller = new AbortController()
    const promise = readQueue(route)(
      () => load(controller.signal),
      controller.signal
    ).finally(() => {
      if (pendingMedia.get(key)?.controller === controller)
        pendingMedia.delete(key)
    })
    read = { controller, readers: 0, promise }
    pendingMedia.set(key, read)
  }
  read.readers++
  try {
    return await waitForMedia(read.promise, signal)
  } finally {
    read.readers--
    if (read.readers === 0 && pendingMedia.get(key) === read) {
      pendingMedia.delete(key)
      read.controller.abort()
    }
  }
}

export function clearCloudMedia(): void {
  mediaRevision++
  media.clear()
}
