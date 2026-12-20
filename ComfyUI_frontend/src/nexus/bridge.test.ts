import { expect, it, vi } from 'vitest'

import { storageRequest } from './bridge'
import { fetchTemplate } from './templateTransport'

function bridgeWithReply(reply: unknown) {
  const reference = {
    resourceId: 'test-resource',
    kind: 'binary',
    mime: 'application/json',
    byteLength: 100,
    revision: 1
  }
  const bridge: ReturnType<Window['acquireNexusWebUI']> = {
    ready: vi.fn(async () => ({})),
    action: {
      call: vi.fn(async () => ({ ready: true, ref: reference })),
      callWithResource: vi.fn(async () => ({ ref: reference }))
    },
    resource: {
      url: vi.fn(),
      arrayBuffer: vi.fn(
        async () => new TextEncoder().encode(JSON.stringify(reply)).buffer
      ),
      reportImport: vi.fn(async () => ({}))
    },
    resourceIO: {
      onImport: vi.fn(async () => ({ release: async () => ({}) }))
    },
    event: { on: vi.fn(async () => ({ release: async () => ({}) })) }
  }
  vi.stubGlobal('acquireNexusWebUI', () => bridge)
  return bridge
}

it('carries workflow text through resource attachments without changing its content', async () => {
  const content = '{"nodes":[{"title":"黄色小鸟"}]}'
  const bridge = bridgeWithReply({ status: 200, body: content, text: true })
  const response = await storageRequest('/userdata/设计.json', 'POST', content)
  expect(await response.text()).toBe(content)
  const sent = vi.mocked(bridge.action.callWithResource).mock.calls[0][1]
  const text =
    sent.resource instanceof Blob
      ? await sent.resource.text()
      : new TextDecoder().decode(sent.resource)
  expect(JSON.parse(text)).toEqual({
    route: '/userdata/设计.json',
    method: 'POST',
    body: content
  })
})

it('keeps the empty successful deletion response valid', async () => {
  bridgeWithReply({ status: 204, body: null, text: false })
  const response = await storageRequest('/userdata/设计.json', 'DELETE')
  expect(response.status).toBe(204)
  expect(await response.text()).toBe('')
})

it('reports a failed bridge operation as a failed storage response', async () => {
  const bridge = bridgeWithReply({})
  vi.mocked(bridge.action.callWithResource).mockRejectedValue(
    new Error('disconnected')
  )
  const response = await storageRequest('/settings')
  expect(response.status).toBe(500)
  expect(await response.json()).toEqual({ error: 'disconnected' })
  expect(bridge.action.callWithResource).toHaveBeenCalledTimes(1)
})

it('waits for admission before retrying a rate-limited storage write', async () => {
  vi.useFakeTimers()
  try {
    const bridge = bridgeWithReply({ status: 200, body: null, text: false })
    vi.mocked(bridge.action.callWithResource).mockRejectedValueOnce(
      Object.assign(new Error('busy'), { code: 'rate_limited' })
    )
    const saving = storageRequest('/drafts', 'POST', '{}')
    await vi.advanceTimersByTimeAsync(999)
    expect(bridge.action.callWithResource).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1)
    expect((await saving).ok).toBe(true)
    expect(bridge.action.callWithResource).toHaveBeenCalledTimes(2)
  } finally {
    vi.useRealTimers()
  }
})

it('retries a throttled response read without replaying the completed write', async () => {
  vi.useFakeTimers()
  try {
    const bridge = bridgeWithReply({ status: 200, body: null, text: false })
    vi.mocked(bridge.resource.arrayBuffer).mockRejectedValueOnce(
      Object.assign(new Error('busy'), { code: 'rate_limited' })
    )
    const saving = storageRequest('/drafts', 'POST', '{}')
    await vi.runAllTimersAsync()
    expect((await saving).ok).toBe(true)
    expect(bridge.action.callWithResource).toHaveBeenCalledTimes(1)
    expect(bridge.resource.arrayBuffer).toHaveBeenCalledTimes(2)
  } finally {
    vi.useRealTimers()
  }
})

it('serializes concurrent storage operations and continues after a rejected request', async () => {
  const bridge = bridgeWithReply({ status: 200, body: null, text: false })
  let rejectFirst: (error: Error) => void = () => undefined
  vi.mocked(bridge.action.callWithResource).mockImplementationOnce(
    () => new Promise((_, reject) => (rejectFirst = reject))
  )
  const first = storageRequest('/settings')
  const second = storageRequest('/drafts', 'POST', '{}')
  await Promise.resolve()
  expect(bridge.action.callWithResource).toHaveBeenCalledTimes(1)
  rejectFirst(new Error('disconnected'))
  expect((await first).status).toBe(500)
  expect((await second).ok).toBe(true)
  expect(bridge.action.callWithResource).toHaveBeenCalledTimes(2)
})

it('loads an external cached template through a resource and releases its lease', async () => {
  const bridge = bridgeWithReply({ status: 200, body: {}, text: false })
  vi.mocked(bridge.resource.url).mockResolvedValue({
    url: 'https://nexus.invalid/template',
    expiresAtUnix: 100
  })
  const body = Promise.withResolvers<Response>()
  const transfer = vi.mocked(fetch).mockReturnValue(body.promise)
  const loading = fetchTemplate('/templates/example.json')
  try {
    await vi.waitFor(() => expect(transfer).toHaveBeenCalledOnce())
    const settings = storageRequest('/settings')
    await vi.waitFor(() =>
      expect(bridge.action.callWithResource).toHaveBeenCalledOnce()
    )
    expect(await (await settings).json()).toEqual({})
  } finally {
    body.resolve(new Response('{"nodes":[]}'))
  }
  const response = await loading
  expect(await response.json()).toEqual({ nodes: [] })
  expect(response.headers.get('Content-Type')).toBe('application/json')
  expect(bridge.action.call).toHaveBeenLastCalledWith(
    'plugin.nexus_comfy.template',
    { lease: expect.any(String), release: true }
  )
})

it('releases an in-flight template when its consumer cancels', async () => {
  const bridge = bridgeWithReply({})
  const controller = new AbortController()
  vi.mocked(bridge.resource.url).mockResolvedValue({
    url: 'https://nexus.invalid/template',
    expiresAtUnix: 100
  })
  const transfer = vi.mocked(fetch).mockImplementation(
    (_url, options) =>
      new Promise<Response>((_resolve, reject) => {
        const signal = options?.signal
        signal?.addEventListener('abort', () => reject(signal.reason), {
          once: true
        })
      })
  )
  const loading = fetchTemplate('/templates/example.json', controller.signal)
  await vi.waitFor(() => expect(transfer).toHaveBeenCalledOnce())
  await Promise.all([
    expect(loading).rejects.toHaveProperty('name', 'AbortError'),
    Promise.resolve().then(() => controller.abort())
  ])
  expect(bridge.action.call).toHaveBeenLastCalledWith(
    'plugin.nexus_comfy.template',
    { lease: expect.any(String), release: true }
  )
})
