import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import { fromPartial } from '@total-typescript/shoehorn'
import {
  startDesktopHostSession,
  stopDesktopHostSession
} from '@/platform/auth/desktopHost/desktopHostSession'
import type { DesktopHostAuthBridge } from '@/platform/auth/desktopHost/desktopHostAuthBridge'

const mocks = {
  call: vi.fn(),
  bytes: vi.fn(),
  url: vi.fn<ReturnType<Window['acquireNexusWebUI']>['resource']['url']>()
}
vi.mock(import('@/i18n'), () => ({ t: (key: string) => key }))

async function signIn(id: string) {
  await startDesktopHostSession(
    fromPartial<DesktopHostAuthBridge>({
      onChanged: () => () => undefined,
      getState: async () => ({ status: 'signed_in', userId: id })
    })
  )
}

afterEach(stopDesktopHostSession)

import {
  clearCloudMedia,
  cloudMediaRoute,
  cloudResourceRequest,
  resolveCloudMedia
} from './resourceTransport'
import {
  outputAuthMode,
  outputConnected,
  outputIdentity
} from './outputSession'

const reference = {
  resourceId: 'resource',
  revision: 1,
  byteLength: 10,
  mime: 'image/jpeg',
  kind: 'image'
}

beforeEach(() => {
  clearCloudMedia()
  stopDesktopHostSession()
  outputAuthMode.value = null
  outputConnected.value = false
  outputIdentity.value = null
  vi.stubGlobal('acquireNexusWebUI', () => ({
    action: { call: mocks.call },
    resource: { arrayBuffer: mocks.bytes, url: mocks.url }
  }))
  mocks.call.mockResolvedValue({
    account: 'account',
    ref: reference,
    status: 200,
    mime: 'image/jpeg'
  })
  mocks.url.mockResolvedValue({
    url: 'nexus-resource://image',
    expiresAtUnix: Date.now() / 1000 + 300
  })
})

it('leaves unrelated media alone and only bridges the official resource routes', async () => {
  expect(
    cloudMediaRoute('https://unrelated.example/api/view?filename=a.png')
  ).toBeUndefined()
  expect(cloudMediaRoute('https://cloud.comfy.org/oauth/token')).toBeUndefined()
  expect(await resolveCloudMedia('blob:local')).toEqual({
    ok: true,
    url: 'blob:local'
  })
  expect(mocks.call).not.toHaveBeenCalled()
})

it('downloads original media without thumbnail conversion parameters', () => {
  const url = new URL(
    '/api/view?filename=a.png&type=input&preview=webp&res=512',
    location.href
  ).href
  expect(cloudMediaRoute(url, { preview: false })).toBe(
    '/api/view?filename=a.png&type=input'
  )
})

it.for(['asset_id', 'id'])(
  'uses the saved asset identity in %s instead of display metadata',
  (field) => {
    const url = `/api/view?filename=hash.png&type=temp&${field}=asset-1&metadata=ignored`
    expect(cloudMediaRoute(url)).toBe('/api/assets/asset-1/content')
    expect(cloudMediaRoute(url, { preview: false })).toBe(
      '/api/assets/asset-1/content'
    )
    expect(
      cloudMediaRoute('/api/view?filename=hash.png&type=temp&subfolder=')
    ).toBe(cloudMediaRoute('/api/view?filename=hash.png&type=temp'))
  }
)

it('uses the official reduced image route for a content hash and falls back to the asset if it is missing', async () => {
  const filename = 'a'.repeat(64) + '.png'
  const source = `/api/view?filename=${filename}&id=asset-1&workspace_id=workspace`
  const thumbnail = `/api/view?asset_id=asset-1&filename=${filename}&res=512&workspace_id=workspace`
  expect(cloudMediaRoute(source)).toBe(thumbnail)
  expect(cloudMediaRoute(source, { preview: false })).toBe(
    '/api/assets/asset-1/content'
  )
  mocks.call.mockResolvedValueOnce({
    account: 'account',
    ref: reference,
    status: 404,
    mime: 'application/json'
  })
  expect(await resolveCloudMedia(source)).toMatchObject({ ok: true })
  expect(mocks.call.mock.calls.map(([, payload]) => payload.route)).toEqual([
    thumbnail,
    '/api/assets/asset-1/content'
  ])
  expect(mocks.bytes).not.toHaveBeenCalled()
})

it('uses the same bounded thumbnail for duplicate canvas requests without exposing credentials', async () => {
  const url = new URL(
    '/api/view?filename=a.png&type=input&rand=1',
    location.href
  ).href
  const first = await resolveCloudMedia(url)
  const second = await resolveCloudMedia(url.replace('rand=1', 'rand=2'))
  expect(first).toEqual({ ok: true, url: 'nexus-resource://image' })
  expect(second).toEqual(first)
  expect(mocks.call).toHaveBeenCalledOnce()
  expect(mocks.call).toHaveBeenCalledWith('plugin.nexus_comfy.cloud_resource', {
    route: '/api/view?filename=a.png&res=512&type=input'
  })
})

it('returns real HTTP failures and their message to API callers', async () => {
  mocks.call.mockResolvedValue({
    account: 'account',
    ref: reference,
    status: 403,
    mime: 'application/json'
  })
  mocks.bytes.mockResolvedValue(
    new TextEncoder().encode('{"error":"not authorized"}').buffer
  )
  const response = await cloudResourceRequest('/api/assets')
  expect(response.status).toBe(403)
  expect(await response.json()).toEqual({ error: 'not authorized' })
})

it.for([
  { status: 404, message: 'The requested image does not exist' },
  {
    status: 403,
    message: 'This image is not accessible to the current account'
  }
])(
  'preserves the actual media failure for HTTP $status',
  async ({ status, message }) => {
    mocks.call.mockResolvedValue({
      account: 'account',
      ref: reference,
      status,
      mime: 'application/json'
    })
    mocks.bytes.mockResolvedValue(
      new TextEncoder().encode(JSON.stringify({ error: message })).buffer
    )

    expect(await resolveCloudMedia('/api/view?filename=missing.jpg')).toEqual({
      ok: false,
      status,
      message
    })
    expect(mocks.url).not.toHaveBeenCalled()
  }
)

it('distinguishes a local admission timeout from an active cloud download timeout', async () => {
  vi.useFakeTimers()
  mocks.call.mockResolvedValue({ pending: true, queued: true })
  const pending = cloudResourceRequest('/api/assets')
  try {
    await vi.advanceTimersByTimeAsync(61_000)
    expect(await (await pending).json()).toEqual({
      error: 'nexus.resourceQueueTimeout'
    })
    expect(mocks.bytes).not.toHaveBeenCalled()
  } finally {
    await pending
    vi.useRealTimers()
  }
})

it('reads connection data while both preview slots are waiting for the cloud', async () => {
  vi.useFakeTimers()
  let waiting = true
  mocks.call.mockImplementation(async (_action, { route }) =>
    route.startsWith('/api/view') && waiting
      ? { pending: true }
      : { account: 'account', ref: reference, status: 200, mime: 'image/jpeg' }
  )
  mocks.bytes.mockResolvedValue(new TextEncoder().encode('{}').buffer)
  const previews = [
    resolveCloudMedia('/api/view?filename=a.png'),
    resolveCloudMedia('/api/view?filename=b.png')
  ]
  let features: Promise<Response> | undefined
  try {
    await vi.advanceTimersByTimeAsync(0)
    features = cloudResourceRequest('/api/features')
    await vi.advanceTimersByTimeAsync(0)
    expect(mocks.call).toHaveBeenCalledWith('plugin.nexus_comfy.cloud_resource', {
      route: '/api/features'
    })
    expect((await features).ok).toBe(true)
  } finally {
    waiting = false
    await vi.advanceTimersByTimeAsync(250)
    await Promise.all([...previews, features])
    vi.useRealTimers()
  }
})

it('keeps a preview refresh requested while it waits for a read slot', async () => {
  vi.useFakeTimers()
  mocks.call
    .mockResolvedValueOnce({ pending: true, queued: true })
    .mockResolvedValueOnce({ pending: true })
  try {
    const preview = resolveCloudMedia(
      '/api/view?filename=fresh.png',
      undefined,
      {
        refresh: true
      }
    )
    await vi.advanceTimersByTimeAsync(1000)

    expect(await preview).toMatchObject({ ok: true })
    expect(mocks.call.mock.calls.map(([, payload]) => payload.refresh)).toEqual(
      [true, true, undefined]
    )
  } finally {
    vi.useRealTimers()
  }
})

it('skips abandoned previews and frees an active slot only after its last viewer leaves', async () => {
  vi.useFakeTimers()
  let waiting = true
  const active = new AbortController()
  const otherViewer = new AbortController()
  const abandoned = new AbortController()
  mocks.call.mockImplementation(async (_action, { route }) =>
    waiting && /filename=[ab]\.png/.test(route)
      ? { pending: true }
      : { account: 'account', ref: reference, status: 200, mime: 'image/jpeg' }
  )
  const first = resolveCloudMedia('/api/view?filename=a.png', active.signal)
  const shared = resolveCloudMedia(
    '/api/view?filename=a.png',
    otherViewer.signal
  )
  const second = resolveCloudMedia('/api/view?filename=b.png')
  const skipped = resolveCloudMedia(
    '/api/view?filename=obsolete.png',
    abandoned.signal
  )
  const visible = resolveCloudMedia('/api/view?filename=visible.png')
  const settled = Promise.allSettled([first, shared, second, skipped, visible])
  const requested = () =>
    mocks.call.mock.calls.map(([, payload]) => payload.route)
  try {
    await vi.advanceTimersByTimeAsync(0)
    expect(requested()).toHaveLength(2)
    abandoned.abort()
    active.abort()
    await vi.advanceTimersByTimeAsync(0)
    expect(requested()).toHaveLength(2)

    otherViewer.abort()
    await vi.advanceTimersByTimeAsync(0)
    expect(requested()).toHaveLength(3)
    expect(requested()[2]).toContain('filename=visible.png')
    expect(await visible).toMatchObject({ ok: true })
  } finally {
    waiting = false
    await vi.advanceTimersByTimeAsync(250)
    await settled
    vi.useRealTimers()
  }
})

it('rejects account changes during resource transfer', async () => {
  await signIn('first')
  mocks.call.mockResolvedValue({
    account: '["first",""]',
    ref: reference,
    status: 200,
    mime: 'application/json'
  })
  mocks.bytes.mockImplementation(async () => {
    await signIn('second')
    return new TextEncoder().encode('{"private":"first"}').buffer
  })
  const response = await cloudResourceRequest('/api/assets')
  expect(response.status).toBe(503)
  expect(await response.json()).toEqual({ error: 'nexus.nodeAccountChanged' })
})

it('keeps model reads valid when cloud execution connects for the same signed-in account', async () => {
  await signIn('first')
  mocks.call.mockResolvedValue({
    account: '["first",""]',
    ref: reference,
    status: 200,
    mime: 'application/json'
  })
  mocks.bytes.mockImplementation(async () => {
    outputIdentity.value = '["first",""]'
    outputAuthMode.value = 'account'
    outputConnected.value = true
    return new TextEncoder().encode('[{"name":"checkpoints"}]').buffer
  })
  const response = await cloudResourceRequest('/api/experiment/models')
  expect(response.status).toBe(200)
  expect(await response.json()).toEqual([{ name: 'checkpoints' }])
})

it('rejects an API credential change while private resource bytes are being read', async () => {
  outputAuthMode.value = 'api'
  outputConnected.value = true
  outputIdentity.value = 'api:first'
  mocks.call.mockResolvedValue({
    account: 'api:first',
    ref: reference,
    status: 200,
    mime: 'application/json'
  })
  mocks.bytes.mockImplementation(async () => {
    outputIdentity.value = 'api:second'
    return new TextEncoder().encode('{"private":"first"}').buffer
  })
  const response = await cloudResourceRequest('/api/assets')
  expect(response.status).toBe(503)
  expect(await response.json()).toEqual({ error: 'nexus.nodeAccountChanged' })
})

it('renews expired image references and does not cache a failed response', async () => {
  const url = new URL('/api/view?filename=a.png', location.href).href
  mocks.url.mockResolvedValueOnce({ url: 'old', expiresAtUnix: 1 })
  expect((await resolveCloudMedia(url)).ok).toBe(true)
  expect(await resolveCloudMedia(url)).toEqual({
    ok: true,
    url: 'nexus-resource://image'
  })
  expect(mocks.call).toHaveBeenCalledTimes(2)
  clearCloudMedia()
  mocks.call.mockResolvedValueOnce({ error: 'offline' })
  expect(await resolveCloudMedia(url)).toEqual({
    ok: false,
    message: 'offline'
  })
  expect(await resolveCloudMedia(url)).toEqual({
    ok: true,
    url: 'nexus-resource://image'
  })
})

it('does not repopulate an invalidated preview cache with an earlier transfer', async () => {
  let finishTransfer!: (result: Awaited<ReturnType<typeof mocks.url>>) => void
  const transfer = new Promise<Awaited<ReturnType<typeof mocks.url>>>(
    (resolve) => {
      finishTransfer = resolve
    }
  )
  mocks.url.mockReturnValueOnce(transfer)
  const previous = resolveCloudMedia('/api/view?filename=replaced.png')
  await vi.waitFor(() => expect(mocks.url).toHaveBeenCalledOnce())
  clearCloudMedia()
  finishTransfer({
    url: 'nexus-resource://previous',
    expiresAtUnix: Date.now() / 1000 + 3600
  })
  await previous

  expect(await resolveCloudMedia('/api/view?filename=replaced.png')).toEqual({
    ok: true,
    url: 'nexus-resource://image'
  })
  expect(mocks.call).toHaveBeenCalledTimes(2)
})
