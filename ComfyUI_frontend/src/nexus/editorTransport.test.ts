import { cloudWriteRequest } from './cloudSession'
import {
  clearCloudMedia,
  cloudResourceRequest,
  resolveCloudMedia
} from './resourceTransport'
import { expect, it, onTestFinished, vi } from 'vitest'

import { storageRequest } from './bridge'
import { editorRequest, installEditorTransport } from './editorTransport'
import { loadNodeCatalog } from './nodeCatalog'
import { api } from '@/scripts/api'
import { cloudMediaRoute } from './resourceTransport'

vi.mock(import('@/scripts/api'))
vi.mock(import('./cloudSession'), { spy: true })
vi.mock(import('./resourceTransport'), { spy: true })
vi.mock(import('./bridge'), { spy: true })
vi.mock(import('./nodeCatalog'), { spy: true })

it('keeps media routes in the virtual cloud API when the editor page is nested', () => {
  vi.stubGlobal('acquireNexusWebUI', vi.fn())
  api.api_base = '/plugin/web/editor'
  vi.mocked(api.apiURL).mockImplementation(
    (path) => api.api_base + '/api' + path
  )
  vi.mocked(api.fileURL).mockImplementation((path) => api.api_base + path)
  installEditorTransport()
  expect(
    cloudMediaRoute(api.apiURL('/view?filename=sample.png&type=input'))
  ).toBe('/api/view?filename=sample.png&res=512&type=input')
  expect(api.apiURL('/agent/events')).toBe(
    'https://cloud.comfy.org/api/agent/events'
  )
})

it.for([
  { route: '/agent/threads?limit=100', method: 'GET', body: undefined },
  {
    route: '/agent/threads/chat-1/messages',
    method: 'POST',
    body: '{"message":"你好","client_message_id":"one-send"}'
  },
  { route: '/workflows/saved-workflow', method: 'GET', body: undefined },
  { route: '/workspaces', method: 'GET', body: undefined },
  {
    route: '/workflows',
    method: 'POST',
    body: '{"name":"local","workflow_json":{}}'
  }
])(
  'connects $method $route through the host without a direct browser request or replay',
  async ({ route, method, body }) => {
    const result = new Response('{"ok":true}', { status: 202 })
    vi.mocked(cloudResourceRequest).mockResolvedValue(result)
    vi.mocked(cloudWriteRequest).mockResolvedValue(result)
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    expect((await editorRequest(route, { method, body })).status).toBe(202)
    if (method === 'GET') {
      expect(cloudResourceRequest).toHaveBeenCalledExactlyOnceWith(
        '/api' + route,
        undefined,
        { refresh: true }
      )
      expect(cloudWriteRequest).not.toHaveBeenCalled()
    } else {
      expect(cloudWriteRequest).toHaveBeenCalledExactlyOnceWith(
        '/api' + route,
        expect.objectContaining({ method, body })
      )
      expect(cloudResourceRequest).not.toHaveBeenCalled()
    }
    expect(fetch).not.toHaveBeenCalled()
  }
)

it('preserves official agent authorization errors instead of inventing an unsupported-operation error', async () => {
  vi.mocked(cloudResourceRequest).mockResolvedValue(
    new Response(
      '{"code":"insufficient_scope","message":"agent permission required"}',
      { status: 403 }
    )
  )
  const result = await editorRequest('/agent/identity')
  expect(result.status).toBe(403)
  expect(await result.json()).toEqual({
    code: 'insufficient_scope',
    message: 'agent permission required'
  })
})

it('uses the complete account catalog for object_info and retains Blender output', async () => {
  vi.mocked(loadNodeCatalog).mockResolvedValue({
    ok: true,
    catalog: {
      version: 'cloud-1',
      account: 'account-1',
      warning: '',
      validUntil: Date.now() / 1000 + 86400,
      definitions: {
        KSampler: { name: 'KSampler', input: {}, output: ['LATENT'] }
      }
    }
  })
  const result = await (await editorRequest('/object_info')).json()
  expect(result).toHaveProperty('KSampler')
  expect(result).toHaveProperty('NexusBlenderOutput')
})

it('sends workflow content and overwrite policy unchanged to persistent storage', async () => {
  const content = JSON.stringify({
    nodes: [{ prompt: '一只黄色小鸟' }],
    links: []
  })
  vi.mocked(storageRequest).mockResolvedValue(
    new Response(
      JSON.stringify({ path: 'workflows/演示.json', modified: 1, size: 20 })
    )
  )
  const saved = await editorRequest(
    '/api/userdata/workflows%2F演示.json?overwrite=false',
    {
      method: 'POST',
      body: content
    }
  )
  expect(saved.status).toBe(200)
  expect(storageRequest).toHaveBeenCalledWith(
    '/userdata/workflows%2F%E6%BC%94%E7%A4%BA.json?overwrite=false',
    'POST',
    content
  )
})

it('returns storage conflicts and failures without writing browser storage', async () => {
  localStorage.setItem('NexusComfy.Files.v1', 'original records')
  vi.mocked(storageRequest).mockResolvedValue(
    new Response('conflict', { status: 409 })
  )
  const refused = await editorRequest('/userdata/a.json?overwrite=false', {
    method: 'POST',
    body: 'replacement'
  })
  expect(refused.status).toBe(409)
  expect(localStorage.getItem('NexusComfy.Files.v1')).toBe('original records')
  localStorage.removeItem('NexusComfy.Files.v1')
})

it('preserves rename, listing and deletion response contracts', async () => {
  vi.mocked(storageRequest).mockResolvedValueOnce(
    new Response('{"path":"workflows/new.json"}')
  )
  expect(
    (
      await editorRequest(
        '/userdata/workflows%2Fold.json/move/workflows%2Fnew.json',
        {
          method: 'POST'
        }
      )
    ).status
  ).toBe(200)
  expect(storageRequest).toHaveBeenLastCalledWith(
    '/userdata/workflows%2Fold.json/move/workflows%2Fnew.json',
    'POST',
    undefined
  )
  vi.mocked(storageRequest).mockResolvedValueOnce(
    new Response('[{"path":"new.json"}]')
  )
  expect(
    await (await editorRequest('/userdata?dir=workflows&full_info=true')).json()
  ).toEqual([{ path: 'new.json' }])
  vi.mocked(storageRequest).mockResolvedValueOnce(
    new Response(null, { status: 204 })
  )
  expect(
    (
      await editorRequest('/userdata/workflows%2Fnew.json', {
        method: 'DELETE'
      })
    ).status
  ).toBe(204)
})

it('rejects cloud execution and merges persisted settings over editor defaults', async () => {
  expect(
    (await editorRequest('/prompt', { method: 'POST', body: '{}' })).status
  ).toBe(501)
  vi.mocked(storageRequest).mockResolvedValue(
    new Response('{"Comfy.Locale":"en"}')
  )
  expect(await (await editorRequest('/settings')).json()).toMatchObject({
    'Comfy.Locale': 'en',
    'Comfy.Workflow.Persist': true
  })
})

it('uploads the selected file through the cloud writer instead of the unsupported branch', async () => {
  const body = new FormData()
  body.append('image', new File(['image bytes'], 'photo.png'))
  vi.mocked(cloudWriteRequest).mockResolvedValueOnce(
    Response.json({ name: 'cloud.png', type: 'input' })
  )
  const response = await editorRequest('/upload/image', {
    method: 'POST',
    body
  })
  expect(await response.json()).toEqual({ name: 'cloud.png', type: 'input' })
  expect(cloudWriteRequest).toHaveBeenCalledWith(
    '/api/upload/image',
    expect.objectContaining({ method: 'POST', body })
  )
})

it.for([
  { status: 200, expectedUrl: 'nexus-resource://updated', expectedReads: 2 },
  { status: 403, expectedUrl: 'nexus-resource://previous', expectedReads: 1 }
])(
  'refreshes same-name previews only after a successful upload: HTTP $status',
  async ({ status, expectedUrl, expectedReads }) => {
    clearCloudMedia()
    onTestFinished(clearCloudMedia)
    const call = vi.fn(async () => ({
      account: 'account',
      status: 200,
      mime: 'image/png',
      ref: {
        resourceId: 'image',
        kind: 'image',
        revision: 1,
        mime: 'image/png',
        byteLength: 1
      }
    }))
    const url = vi
      .fn()
      .mockResolvedValueOnce({
        url: 'nexus-resource://previous',
        expiresAtUnix: Date.now() / 1000 + 3600
      })
      .mockResolvedValueOnce({
        url: 'nexus-resource://updated',
        expiresAtUnix: Date.now() / 1000 + 3600
      })
    vi.stubGlobal('acquireNexusWebUI', () => ({
      action: { call },
      resource: { url }
    }))
    await resolveCloudMedia('/api/view?filename=same-name.png')
    vi.mocked(cloudWriteRequest).mockResolvedValueOnce(
      Response.json({ name: 'same-name.png' }, { status })
    )

    await editorRequest('/upload/image', { method: 'POST' })

    expect(await resolveCloudMedia('/api/view?filename=same-name.png')).toEqual(
      { ok: true, url: expectedUrl }
    )
    expect(call).toHaveBeenCalledTimes(expectedReads)
  }
)

it('returns real cloud jobs and rejects unsupported history writes', async () => {
  vi.mocked(cloudResourceRequest).mockResolvedValueOnce(
    Response.json({ jobs: [{ id: 'real-job' }], pagination: { total: 1 } })
  )
  expect(await (await editorRequest('/jobs')).json()).toMatchObject({
    jobs: [{ id: 'real-job' }]
  })
  expect(
    (
      await editorRequest('/history', {
        method: 'POST',
        body: '{"clear":true}'
      })
    ).status
  ).toBe(501)
})
