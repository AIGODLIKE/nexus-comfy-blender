import { beforeEach, expect, it, vi } from 'vitest'

import { assetService } from '@/platform/assets/services/assetService'
import { assetItemSchema } from '@/platform/assets/schemas/assetSchema'
import type { ComfyWorkflowJSON } from '@/platform/workflow/validation/schemas/workflowSchema'
import { api } from '@/scripts/api'

import { cloudResourceRequest, resolveCloudMedia } from './resourceTransport'
import { prepareCloudTemplate } from './templateResources'

vi.mock(import('@/i18n'), () => ({ t: (key: string) => key }))
vi.mock(import('@/platform/assets/services/assetService'))
vi.mock(import('./resourceTransport'))

const workflow: ComfyWorkflowJSON = {
  version: 0.4,
  last_node_id: 1,
  last_link_id: 0,
  nodes: [],
  links: []
}
const model = {
  name: 'qwen_image_2.1.safetensors',
  directory: 'diffusion_models',
  url: 'https://example.com/model'
}

const loader = {
  id: 2,
  type: 'UNETLoader',
  pos: [0, 0],
  size: [200, 200],
  flags: {},
  order: 0,
  mode: 0,
  properties: {},
  widgets_values: [model.name]
} satisfies ComfyWorkflowJSON['nodes'][number]

beforeEach(() => {
  vi.spyOn(api, 'apiURL').mockImplementation((url) => '/api' + url)
  api.serverFeatureFlags.value = {}
  vi.mocked(cloudResourceRequest).mockImplementation(
    async () => new Response('{"assets":true}')
  )
  vi.mocked(resolveCloudMedia).mockResolvedValue({
    ok: true,
    url: 'nexus-resource://sample'
  })
  vi.mocked(assetService.getAllAssetsByTag).mockResolvedValue([])
  vi.mocked(assetService.getAssetsPageByTag).mockResolvedValue({
    assets: [],
    total: 0,
    has_more: false
  })
})

it('keeps offline API examples available without a resource-library dependency', async () => {
  expect(
    await prepareCloudTemplate(workflow, new AbortController().signal)
  ).toEqual({ ok: true })
  expect(cloudResourceRequest).not.toHaveBeenCalled()
})

it('allows a linked filename input without requiring a separate local widget value', async () => {
  const data = {
    ...workflow,
    nodes: [
      {
        ...loader,
        type: 'LoadImage',
        widgets_values: [],
        inputs: [{ name: 'image', type: 'COMBO', link: 1 }]
      }
    ]
  } satisfies ComfyWorkflowJSON

  expect(
    await prepareCloudTemplate(data, new AbortController().signal)
  ).toEqual({ ok: true })
  expect(resolveCloudMedia).not.toHaveBeenCalled()
})

it('verifies actual cloud models and prepares sample previews without changing saved references', async () => {
  const data = {
    ...workflow,
    models: [model],
    nodes: [
      loader,
      {
        id: 1,
        type: 'LoadImage',
        pos: [0, 0],
        size: [200, 200],
        flags: {},
        order: 0,
        mode: 0,
        properties: {},
        widgets_values: ['portrait.png']
      }
    ]
  } satisfies ComfyWorkflowJSON
  const original = structuredClone(data)
  vi.mocked(assetService.getAllAssetsByTag).mockResolvedValue([
    assetItemSchema.parse({
      id: 'model',
      name: model.name,
      loader_path: model.name,
      tags: ['models', 'diffusion_models'],
      created_at: '2026-11-01T00:00:00Z',
      updated_at: '2026-11-01T00:00:00Z'
    })
  ])
  expect(
    await prepareCloudTemplate(data, new AbortController().signal)
  ).toEqual({ ok: true })
  expect(assetService.getAllAssetsByTag).toHaveBeenCalledWith(
    'models',
    true,
    expect.objectContaining({ signal: expect.any(AbortSignal) })
  )
  expect(resolveCloudMedia).toHaveBeenCalledWith(
    '/api/view?filename=portrait.png&type=input&subfolder=',
    expect.any(AbortSignal)
  )
  expect(data).toEqual(original)
  expect(api.serverFeatureFlags.value).toMatchObject({ assets: true })
})

it('refuses confirmed missing models without attempting sample reads', async () => {
  expect(
    await prepareCloudTemplate(
      { ...workflow, models: [model], nodes: [loader] },
      new AbortController().signal
    )
  ).toEqual({ ok: false, message: 'nexus.templateModelsUnavailable' })
  expect(resolveCloudMedia).not.toHaveBeenCalled()
})

it('opens a template from an exact filtered match without reading the entire model library', async () => {
  const asset = assetItemSchema.parse({
    id: 'model',
    name: model.name,
    loader_path: 'subfolder/' + model.name,
    tags: ['models', 'diffusion_models'],
    created_at: '2026-11-01T00:00:00Z',
    updated_at: '2026-11-01T00:00:00Z'
  })
  vi.mocked(assetService.getAssetsPageByTag).mockResolvedValue({
    assets: [asset],
    total: 500,
    has_more: true
  })
  const signal = new AbortController().signal
  expect(
    await prepareCloudTemplate(
      { ...workflow, models: [model], nodes: [loader] },
      signal
    )
  ).toEqual({ ok: true })
  expect(assetService.getAssetsPageByTag).toHaveBeenCalledExactlyOnceWith(
    'models',
    true,
    { nameContains: model.name, limit: 20, signal }
  )
  expect(assetService.getAllAssetsByTag).not.toHaveBeenCalled()
})

it('reports unavailable verification separately from confirmed absence', async () => {
  vi.mocked(assetService.getAllAssetsByTag).mockRejectedValue(
    new Error('network unavailable')
  )
  expect(
    await prepareCloudTemplate(
      { ...workflow, models: [model], nodes: [loader] },
      new AbortController().signal
    )
  ).toEqual({ ok: false, message: 'network unavailable' })
})

it('does not require unused model metadata or bypassed nodes', async () => {
  expect(
    await prepareCloudTemplate(
      { ...workflow, models: [model], nodes: [{ ...loader, mode: 4 }] },
      new AbortController().signal
    )
  ).toEqual({ ok: true })
  expect(assetService.getAllAssetsByTag).not.toHaveBeenCalled()
})

it('prepares the named input restored by the editor and keeps stored fields intact', async () => {
  const data = {
    ...workflow,
    nodes: [
      {
        ...loader,
        type: 'LoadImage',
        widgets_values: ['old.png'],
        widgets_values_named: { image: 'current.png' }
      }
    ]
  }
  expect(
    await prepareCloudTemplate(data, new AbortController().signal, {
      restoreNamed: true
    })
  ).toEqual({ ok: true })
  expect(resolveCloudMedia).toHaveBeenCalledWith(
    '/api/view?filename=current.png&type=input&subfolder=',
    expect.any(AbortSignal)
  )
  expect(data.nodes[0].widgets_values).toEqual(['old.png'])
})
