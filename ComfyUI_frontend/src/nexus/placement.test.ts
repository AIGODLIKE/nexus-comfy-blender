import { expect, it, vi } from 'vitest'
import { fromPartial } from '@total-typescript/shoehorn'

import { LGraph } from '@/lib/litegraph/src/LGraph'
import { LGraphNode } from '@/lib/litegraph/src/LGraphNode'
import { useCanvasStore } from '@/renderer/core/canvas/canvasStore'
import { useWorkflowStore } from '@/platform/workflow/management/stores/workflowStore'
import type { LoadedComfyWorkflow } from '@/platform/workflow/management/stores/workflowStore'
import { useNodeOutputStore } from '@/stores/nodeOutputStore'
import { zTaskOutput } from '@/platform/remote/comfyui/execution/types'
import { runBridgeOperation } from './bridge'
import { useNexusOutputStore } from './nexusOutputStore'
import { outputIdentity } from './outputSession'
import * as transport from './resourceTransport'
import { usePlacementStore } from './placement'

vi.mock(import('@/scripts/app'))

type Status = NonNullable<ReturnType<typeof useNexusOutputStore>['status']>

function select(...nodes: LGraphNode[]) {
  const graph = useCanvasStore().currentGraph ?? new LGraph()
  for (const node of graph.nodes) node.selected = false
  for (const node of nodes) {
    if (node.graph !== graph) graph.add(node)
    node.selected = true
  }
  useCanvasStore().currentGraph = graph
}

it.for([
  { previewSelected: false, saved: ['a', 'b'] },
  { previewSelected: true, saved: ['a', 'b'] },
  { previewSelected: true, saved: ['a'] },
  { previewSelected: true, saved: ['b'], changeSelection: 'node' },
  { previewSelected: true, saved: ['a', 'b'], changeSelection: 'image' }
])(
  'places only the chosen image (preview selected: $previewSelected, saved: $saved)',
  async ({ previewSelected, saved, changeSelection }) => {
    const node = new LGraphNode('Generated image')
    select(node)
    if (previewSelected) {
      node.imageIndex = 1
      vi.mocked(useNodeOutputStore().getNodeOutputs).mockReturnValue(
        zTaskOutput.parse({
          '1': {
            images: [{ id: 'a' }, { asset_id: 'b', filename: 'display.png' }]
          }
        })['1']
      )
    }
    const output = useNexusOutputStore()
    vi.mocked(output.currentNodes).mockReturnValue(new Map([['1', node]]))
    output.status = fromPartial<Status>({
      definitions: {},
      tasks: [
        {
          id: 'saved',
          workflow: 'workflow',
          sources: { saver: { node: '1', slot: 0, media: 'image' } },
          files: saved.map((asset) => ({
            name: `${asset}.png`,
            node: 'saver',
            asset,
            placement: { ready: true, reason: '', media: 'image' }
          }))
        }
      ]
    })
    useWorkflowStore().activeWorkflow = fromPartial<LoadedComfyWorkflow>({
      path: 'workflow'
    })
    outputIdentity.value = 'account'
    const call = vi.fn().mockResolvedValue({ ok: true })
    vi.stubGlobal('acquireNexusWebUI', () => ({ action: { call } }))
    const placement = usePlacementStore()
    expect(placement.visible).toBe(true)
    expect(placement.disabled).toBe(false)
    if (changeSelection) {
      const { promise, resolve } = Promise.withResolvers<void>()
      const queued = runBridgeOperation(() => promise)
      const starting = placement.start()
      if (changeSelection === 'node') select(new LGraphNode('Another node'))
      else node.imageIndex = 0
      resolve()
      await queued
      await starting
      expect(placement.state.phase).toBe('idle')
      expect(call).not.toHaveBeenCalled()
      return
    }
    await placement.start()
    if (!saved.includes('b')) {
      expect(placement.state.phase).toBe('idle')
      expect(call).not.toHaveBeenCalled()
      return
    }
    if (!previewSelected) {
      expect(placement.state.phase).toBe('choosing')
      expect(call).not.toHaveBeenCalled()
      if (placement.state.phase !== 'choosing') return
      await placement.choose(placement.state.selection.files[1])
    }
    expect(call).toHaveBeenCalledExactlyOnceWith('plugin.nexus_comfy.placement', {
      command: 'begin',
      account: 'account',
      workflow: 'workflow',
      id: 'saved',
      node: 'saver',
      asset: 'b'
    })
  }
)

it.for([
  { media: 'text', files: true, visible: false },
  { media: 'image', files: false, visible: true },
  { media: 'model', files: true, visible: true }
])(
  'recognizes actual result sources ($media, files: $files)',
  ({ media, files, visible }) => {
    const node = new LGraphNode('Custom result source')
    select(node)
    const output = useNexusOutputStore()
    vi.mocked(output.currentNodes).mockReturnValue(new Map([['1', node]]))
    output.status = fromPartial<Status>({
      definitions: {},
      tasks: [
        {
          id: 'task',
          workflow: 'workflow',
          sources: { saver: { node: '1', slot: 0, media } },
          files: files
            ? [
                {
                  node: 'saver',
                  placement: { media, ready: false, reason: '' }
                }
              ]
            : []
        }
      ]
    })
    useWorkflowStore().activeWorkflow = fromPartial<LoadedComfyWorkflow>({
      path: 'workflow'
    })
    expect(usePlacementStore().visible).toBe(visible)
    expect(usePlacementStore().disabled).toBe(true)
  }
)

it('hides non-media selections and disables a saver with no usable result', () => {
  const node = new LGraphNode('Sampler')
  select(node)
  const output = useNexusOutputStore()
  vi.mocked(output.currentNodes).mockReturnValue(new Map([['1', node]]))
  output.status = fromPartial<Status>({ definitions: {}, tasks: [] })
  const placement = usePlacementStore()
  expect(placement.visible).toBe(false)
  const saver = new LGraphNode('Saver')
  saver.type = 'SaveImage'
  select(saver)
  expect(placement.visible).toBe(true)
  expect(placement.disabled).toBe(true)
  select(node, new LGraphNode('Other'))
  expect(placement.visible).toBe(false)
})

it.for(['before', 'after', 'changed', 'thumbnail', 'reading'] as const)(
  'places the visible comparison side from the current run: %s',
  async (choice) => {
    const compare = new LGraphNode('ImageCompare')
    compare.type = 'ImageCompare'
    compare.addInput('image_a', 'IMAGE')
    compare.addInput('image_b', 'IMAGE')
    const input = new LGraphNode('LoadImage')
    const result = new LGraphNode('SaveImage')
    select(compare)
    for (const producer of [input, result]) {
      producer.addOutput('image', 'IMAGE')
      compare.graph!.add(producer)
    }
    input.connect(0, compare, 0)
    result.connect(0, compare, 1)
    const portrait = '/api/view?filename=current.png&type=input'
    vi.mocked(useNodeOutputStore().getNodeImageUrls).mockImplementation(
      (node) =>
        node === input
          ? [portrait]
          : [
              choice === 'thumbnail'
                ? '/api/assets/new/thumbnail'
                : 'nexus-resource://new'
            ]
    )
    const saved = {
      name: 'result.png',
      placement: { ready: true, media: 'image' }
    }
    const output = useNexusOutputStore()
    vi.mocked(output.currentNodes).mockReturnValue(new Map([['472', compare]]))
    output.status = fromPartial<Status>({
      definitions: {},
      tasks: [
        {
          id: 'new',
          workflow: 'workflow',
          files: [
            { ...saved, node: '461', asset: 'new', url: 'nexus-resource://new' }
          ]
        },
        {
          id: 'old',
          workflow: 'workflow',
          files: [{ ...saved, node: '472', asset: 'old' }]
        }
      ]
    })
    useWorkflowStore().activeWorkflow = fromPartial<LoadedComfyWorkflow>({
      path: 'workflow'
    })
    outputIdentity.value = 'account'
    const call = vi.fn().mockResolvedValue({ ok: true })
    const callWithResource = vi.fn().mockResolvedValue({ ok: true })
    vi.stubGlobal('acquireNexusWebUI', () => ({
      action: { call, callWithResource }
    }))
    const read = vi
      .spyOn(transport, 'cloudResourceRequest')
      .mockResolvedValue(
        new Response('input', { headers: { 'Content-Type': 'image/png' } })
      )
    const placement = usePlacementStore()
    await placement.start()
    expect(placement.state.phase).toBe('choosing')
    if (placement.state.phase !== 'choosing') return
    const { files } = placement.state.selection
    expect(files.map((file) => [file.side, file.task, file.asset])).toEqual([
      ['before', 'new', portrait],
      ['after', 'new', 'new']
    ])
    if (choice === 'reading') {
      read.mockImplementationOnce(
        (_route, signal) =>
          new Promise((_resolve, reject) => {
            signal!.addEventListener('abort', () => reject(signal!.reason), {
              once: true
            })
          })
      )
      const starting = placement.choose(files[0])
      output.status.tasks[0].preview_cleared = true
      await starting
      expect(placement.state.phase).toBe('idle')
      expect(callWithResource).not.toHaveBeenCalledWith(
        'plugin.nexus_comfy.placement',
        expect.anything()
      )
      return
    }
    if (choice === 'changed') output.status.tasks[0].preview_cleared = true
    await placement.choose(files[choice === 'before' ? 0 : 1])
    if (choice === 'before') {
      expect(read).toHaveBeenCalledWith(portrait, expect.any(AbortSignal))
      expect(callWithResource).toHaveBeenCalledWith(
        'plugin.nexus_comfy.placement',
        expect.objectContaining({
          params: expect.objectContaining({ command: 'begin_input', id: 'new' })
        })
      )
      const upload = callWithResource.mock.calls.find(
        ([name]) => name === 'plugin.nexus_comfy.placement'
      )
      expect(await upload?.[1].resource.text()).toBe('input')
    } else if (choice === 'after' || choice === 'thumbnail') {
      expect(call).toHaveBeenCalledWith(
        'plugin.nexus_comfy.placement',
        expect.objectContaining({ id: 'new', node: '461', asset: 'new' })
      )
    } else {
      expect(call).not.toHaveBeenCalled()
      expect(callWithResource).not.toHaveBeenCalledWith(
        'plugin.nexus_comfy.placement',
        expect.anything()
      )
      expect(placement.disabled).toBe(true)
    }
  }
)

it('places a model when its node also reports a single cover image', async () => {
  const node = new LGraphNode('Mesh generation')
  select(node)
  vi.mocked(useNodeOutputStore().getNodeOutputs).mockReturnValue({
    images: [{ filename: 'cover.png' }]
  })
  const output = useNexusOutputStore()
  vi.mocked(output.currentNodes).mockReturnValue(new Map([['1', node]]))
  output.status = fromPartial<Status>({
    tasks: [
      {
        id: 'current',
        workflow: 'scene',
        files: [
          {
            node: '1',
            asset: 'mesh',
            name: 'mesh.glb',
            placement: { ready: true, media: 'model' }
          }
        ]
      }
    ]
  })
  useWorkflowStore().activeWorkflow = fromPartial<LoadedComfyWorkflow>({
    path: 'scene'
  })
  outputIdentity.value = 'account'
  const call = vi.fn().mockResolvedValue({ ok: true })
  vi.stubGlobal('acquireNexusWebUI', () => ({ action: { call } }))
  await usePlacementStore().start()
  expect(call).toHaveBeenCalledWith(
    'plugin.nexus_comfy.placement',
    expect.objectContaining({ asset: 'mesh' })
  )
})
