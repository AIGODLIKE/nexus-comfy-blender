import type Load3d from '@comfyorg/viewport3d/load3d/Load3d'
import { EventManager } from '@comfyorg/viewport3d/load3d/EventManager'
import { fromPartial } from '@total-typescript/shoehorn'
import * as resources from '@/nexus/resourceTransport'
import { LoaderManager } from '@comfyorg/viewport3d/load3d/LoaderManager'
import type { ModelAdapter } from '@comfyorg/viewport3d/load3d/ModelAdapter'
import type { ModelManagerInterface } from '@comfyorg/viewport3d/load3d/interfaces'
import { Group } from 'three'
import * as downloads from '@/base/common/downloadUtil'
import { describe, expect, it, vi } from 'vitest'

import {
  load3dHost,
  adaptNexusLoad3d,
  exportLoad3dModel
} from '@/extensions/core/load3d/load3dHost'

vi.mock(import('@/scripts/api'))
vi.mock(import('@/scripts/app'))

describe('load3dHost.resolveImageURL', () => {
  it.for([
    {
      uploadPath: 'bg.png',
      url: '/api/view?filename=bg.png&type=input&subfolder=&'
    },
    {
      uploadPath: '3d/scenes/bg.png',
      url: '/api/view?filename=bg.png&type=input&subfolder=3d/scenes&'
    },
    {
      uploadPath: 'temp/out.png',
      url: '/api/view?filename=out.png&type=temp&subfolder=&'
    },
    {
      uploadPath: 'output/render.png',
      url: '/api/view?filename=render.png&type=output&subfolder=&'
    }
  ])('resolves $uploadPath to an API view URL', ({ uploadPath, url }) => {
    expect(load3dHost.resolveImageURL(uploadPath)).toBe(url)
  })
})

it('keeps the model reference intact while the loader reads the authenticated local binary', async () => {
  vi.stubGlobal('acquireNexusWebUI', () => ({}))
  vi.spyOn(resources, 'resolveCloudMedia').mockResolvedValue({
    ok: true,
    url: 'nexus-resource://opaque'
  })
  const group = new Group()
  const manager = fromPartial<ModelManagerInterface>({
    clearModel() {},
    setupModel(model) {
      manager.currentModel = model
    }
  })
  const adapter = fromPartial<ModelAdapter>({
    kind: 'mesh',
    extensions: ['glb'],
    capabilities: {},
    async load(_context, _path, filename, fetchBytes) {
      expect(filename).toBe('mesh.glb')
      expect(new Uint8Array(await fetchBytes())).toEqual(
        new Uint8Array([1, 4, 9])
      )
      return { object: group, capabilities: this.capabilities }
    }
  })
  const loader = new LoaderManager(manager, new EventManager(), load3dHost, [
    adapter
  ])
  vi.mocked(fetch).mockResolvedValueOnce(
    new Response(new Uint8Array([1, 4, 9]))
  )
  const load = loader.loadModel.bind(loader)
  const instance = fromPartial<Load3d>({
    loadModel: load,
    exportModel: vi.fn()
  })
  adaptNexusLoad3d(instance)
  expect(
    await instance.loadModel('/api/view?filename=mesh.glb&type=output')
  ).toBe('loaded')
  expect(manager.currentModel).toBe(group)
  expect(fetch).toHaveBeenCalledWith('nexus-resource://opaque', {
    signal: undefined
  })
})

it('exports the unchanged model through its local resource and retains format conversion', async () => {
  vi.stubGlobal('acquireNexusWebUI', () => ({}))
  const bytes = new Uint8Array([4, 7, 9])
  vi.spyOn(resources, 'resolveCloudMedia').mockResolvedValue({
    ok: true,
    url: 'nexus-resource://model'
  })
  vi.mocked(fetch).mockResolvedValueOnce(new Response(bytes))
  const download = vi
    .spyOn(downloads, 'downloadBlob')
    .mockImplementation(() => undefined)
  const convert = vi.fn()
  const instance = fromPartial<Load3d>({
    loadModel: vi.fn(),
    exportModel: convert,
    getCurrentModel: () => new Group(),
    getSourceFormat: () => 'glb',
    modelManager: {
      originalURL: '/api/view?filename=result.glb&type=output',
      originalFileName: 'result'
    },
    eventManager: { emitEvent: vi.fn() }
  })
  adaptNexusLoad3d(instance)
  expect(await exportLoad3dModel(instance, 'glb')).toBe(true)
  expect(download).toHaveBeenCalledWith('result.glb', expect.any(Blob))
  expect(new Uint8Array(await download.mock.calls[0][1].arrayBuffer())).toEqual(
    bytes
  )
  expect(convert).not.toHaveBeenCalled()
  expect(await exportLoad3dModel(instance, 'stl')).toBe(true)
  expect(convert).toHaveBeenCalledWith('stl')
  vi.mocked(fetch).mockResolvedValue(new Response(null, { status: 503 }))
  expect(await exportLoad3dModel(instance, 'glb')).toBe(false)
  expect(download).toHaveBeenCalledTimes(1)
})
