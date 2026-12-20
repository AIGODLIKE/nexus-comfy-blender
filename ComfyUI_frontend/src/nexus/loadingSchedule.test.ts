import { afterEach, assert, beforeEach, expect, it, vi } from 'vitest'

import { api } from '@/scripts/api'
import type { ResourceRef } from './bridge'
import { editorRequest } from './editorTransport'
import { cloudResourceRequest, resolveCloudMedia } from './resourceTransport'
import { fetchTemplate } from './templateTransport'
import {
  outputAuthMode,
  outputConnected,
  outputIdentity
} from './outputSession'

vi.mock(import('@/i18n'), () => ({ t: (key: string) => key }))

let ready = false
let admitted: Map<string, number>
let calls: string[]
let pending: Promise<unknown>[]
let previous: readonly [typeof outputAuthMode.value, boolean, string | null]

const catalog = Object.fromEntries(
  Array.from({ length: 100 }, (_, i) => [
    `blueprint-${i}`,
    { name: `Blueprint ${i}`, info: { node_pack: 'essentials' } }
  ])
)

function reference(resourceId: string, mime = 'application/json'): ResourceRef {
  return { resourceId, mime, kind: 'binary', byteLength: 10, revision: 1 }
}

beforeEach(() => {
  vi.useFakeTimers()
  ready = false
  admitted = new Map()
  calls = []
  pending = []
  previous = [outputAuthMode.value, outputConnected.value, outputIdentity.value]
  outputAuthMode.value = 'api'
  outputConnected.value = true
  outputIdentity.value = 'loading-test'
  const bridge: ReturnType<Window['acquireNexusWebUI']> = {
    ready: vi.fn(async () => ({})),
    action: {
      call: vi.fn(async (name, payload) => {
        const route = String(payload?.route ?? payload?.name ?? '')
        if (payload?.release) return {}
        calls.push(route)
        const blueprint = route.startsWith('/api/global_subgraphs/')
        const preview = route.endsWith('.png')
        const latency = blueprint ? 5000 : preview ? 1000 : 0
        if (!admitted.has(route)) admitted.set(route, Date.now())
        if (!ready && Date.now() - admitted.get(route)! < latency)
          return { pending: true }
        if (name === 'plugin.nexus_comfy.template')
          return {
            ready: true,
            ref: reference(route, preview ? 'image/png' : 'application/json')
          }
        return {
          account: 'loading-test',
          status: 200,
          mime: 'application/json',
          ref: reference(route)
        }
      }),
      callWithResource: vi.fn(async () => ({}))
    },
    resource: {
      arrayBuffer: vi.fn(
        async (ref) =>
          new TextEncoder().encode(
            JSON.stringify(
              ref.resourceId === '/api/global_subgraphs'
                ? catalog
                : ref.resourceId.startsWith('/api/global_subgraphs/')
                  ? { data: '{"nodes":[]}' }
                  : { loaded: ref.resourceId }
            )
          ).buffer
      ),
      url: vi.fn(async (ref) => ({
        url: ref.resourceId.startsWith('/')
          ? 'nexus-resource://thumbnail'
          : 'https://nexus.invalid/' + encodeURIComponent(ref.resourceId),
        expiresAtUnix: Date.now() / 1000 + 3600
      })),
      reportImport: vi.fn(async () => ({}))
    },
    event: { on: vi.fn(async () => ({ release: async () => ({}) })) },
    resourceIO: { onImport: vi.fn(async () => ({ release: async () => ({}) })) }
  }
  vi.stubGlobal('acquireNexusWebUI', () => bridge)
  vi.mocked(fetch).mockImplementation(async (input) => {
    const url = new URL(String(input))
    if (url.origin !== 'https://nexus.invalid')
      throw new Error('Unexpected origin')
    return Response.json({ loaded: decodeURIComponent(url.pathname.slice(1)) })
  })
  vi.spyOn(api, 'fetchApi').mockImplementation(editorRequest)
})

afterEach(async () => {
  ready = true
  await vi.runAllTimersAsync()
  await Promise.allSettled(pending)
  ;[outputAuthMode.value, outputConnected.value, outputIdentity.value] =
    previous
})

it('loads templates and thumbnails while a hundred blueprint details are pending', async () => {
  const metadata = await api.getGlobalSubgraphs({ metadataOnly: true })
  expect(admitted.size).toBe(1)
  let finished = 0
  const blueprints = Object.keys(metadata).map((id) =>
    api.getGlobalSubgraphData(id).then((data) => {
      finished++
      return data
    })
  )
  const previews = Array.from({ length: 40 }, (_, i) =>
    fetchTemplate(`/templates/card-${i}.png`)
  )
  const directory = fetchTemplate('/templates/index.zh.json')
  const thumbnail = resolveCloudMedia(
    new URL('/api/view?filename=cloud.png', location.href).href
  )
  pending.push(...blueprints, ...previews, directory, thumbnail)

  await vi.advanceTimersByTimeAsync(2000)

  expect(finished).toBe(0)
  expect(await (await directory).json()).toEqual({ loaded: 'index.zh.json' })
  expect((await previews[0]).headers.get('Content-Type')).toBe('image/png')
  expect(await thumbnail).toMatchObject({
    ok: true,
    url: 'nexus-resource://thumbnail'
  })
  expect(
    calls.filter((route) => route.startsWith('/api/global_subgraphs/')).length
  ).toBeLessThanOrEqual(10)
  expect(
    [...admitted.keys()].filter((route) =>
      route.startsWith('/api/global_subgraphs/')
    )
  ).toHaveLength(2)
})

it('keeps the directory and thumbnail responsive when bridge calls take a frame to process', async () => {
  const bridge = window.acquireNexusWebUI()
  const invoke = vi.mocked(bridge.action.call).getMockImplementation()
  assert.exists(invoke)
  vi.mocked(bridge.action.call).mockImplementation(async (name, payload) => {
    await new Promise((resolve) => setTimeout(resolve, 20))
    return invoke(name, payload)
  })
  const blueprints = Array.from({ length: 100 }, (_, i) =>
    cloudResourceRequest(`/api/global_subgraphs/frame-${i}`)
  )
  let directoryLoaded = false
  let thumbnailLoaded = false
  const directory = fetchTemplate('/templates/index.zh.json').then(
    (response) => {
      directoryLoaded = response.ok
      return response
    }
  )
  const thumbnail = resolveCloudMedia(
    new URL('/api/view?filename=responsive.png', location.href).href
  ).then((result) => {
    thumbnailLoaded = result.ok
    return result
  })
  pending.push(...blueprints, directory, thumbnail)

  await vi.advanceTimersByTimeAsync(200)

  expect(directoryLoaded).toBe(true)
  expect(thumbnailLoaded).toBe(true)
})

it('does not time out blueprints that wait over a minute for local admission', async () => {
  const start = Date.now()
  const blueprints = Array.from({ length: 100 }, (_, i) =>
    cloudResourceRequest(`/api/global_subgraphs/slow-${i}`)
  )
  pending.push(...blueprints)

  await vi.advanceTimersByTimeAsync(600_000)

  expect(
    (await Promise.all(blueprints)).map((response) => response.status)
  ).toEqual(Array(100).fill(200))
  expect(
    admitted.get('/api/global_subgraphs/slow-99')! - start
  ).toBeGreaterThan(60_000)
})

it('coalesces identical concurrent reads while giving each caller its own response', async () => {
  const reads = Array.from({ length: 20 }, () =>
    cloudResourceRequest('/api/assets')
  )
  pending.push(...reads)
  const replies = await Promise.all(reads)

  expect(await Promise.all(replies.map((response) => response.json()))).toEqual(
    Array(20).fill({ loaded: '/api/assets' })
  )
  expect(calls.filter((route) => route === '/api/assets')).toHaveLength(1)
})

it('drops a cancelled preview before it is admitted without delaying the catalog', async () => {
  const controller = new AbortController()
  const previews = Array.from({ length: 10 }, (_, i) =>
    fetchTemplate(
      `/templates/cancel-${i}.png`,
      i === 9 ? controller.signal : undefined
    )
  )
  pending.push(...previews)
  await vi.advanceTimersByTimeAsync(0)
  await Promise.all([
    expect(previews[9]).rejects.toMatchObject({ name: 'AbortError' }),
    Promise.resolve().then(() => controller.abort())
  ])
  const directory = fetchTemplate('/templates/index.zh.json')
  pending.push(directory)
  expect((await directory).ok).toBe(true)
  expect(admitted.has('cancel-9.png')).toBe(false)
})

it('does not send queued reads with a replacement identity', async () => {
  const first = cloudResourceRequest('/api/global_subgraphs/old-first')
  const other = cloudResourceRequest('/api/global_subgraphs/old-other')
  const queued = cloudResourceRequest('/api/global_subgraphs/old-second')
  pending.push(first, other, queued)
  await vi.advanceTimersByTimeAsync(0)
  outputIdentity.value = 'replacement'
  await vi.advanceTimersByTimeAsync(1000)

  expect((await queued).status).toBe(409)
  expect(admitted.has('/api/global_subgraphs/old-second')).toBe(false)
})
