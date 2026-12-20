import { render, waitFor } from '@testing-library/vue'
import { beforeEach, expect, it, onTestFinished, vi } from 'vitest'
import { fromPartial } from '@total-typescript/shoehorn'

import { i18n } from '@/i18n'
import { useReconnectQueueRefresh } from '@/composables/useReconnectQueueRefresh'
import { app } from '@/scripts/app'
import { api } from '@/scripts/api'
import { useExecutionStore } from '@/stores/executionStore'
import { resolveCloudMedia } from './resourceTransport'
import * as resourceTransport from './resourceTransport'
import * as execution from './execution'
import { useNodeOutputStore } from '@/stores/nodeOutputStore'
import { useQueueStore } from '@/stores/queueStore'
import { useToast } from '@/components/ui/toast/toastStore'
import { useWorkflowStore } from '@/platform/workflow/management/stores/workflowStore'
import type { LoadedComfyWorkflow } from '@/platform/workflow/management/stores/workflowStore'
import { LGraphNode } from '@/lib/litegraph/src/litegraph'
import { graphToPrompt } from '@/utils/executionUtil'
import {
  startDesktopHostSession,
  desktopHostUser,
  stopDesktopHostSession
} from '@/platform/auth/desktopHost/desktopHostSession'
import type { DesktopHostAuthBridge } from '@/platform/auth/desktopHost/desktopHostAuthBridge'
import type { ExecutedWsMessage } from '@/platform/remote/comfyui/execution/types'

import * as bridge from './bridge'
import * as templateResources from './templateResources'
import { inputEpoch } from './cloudSession'
import {
  outputActiveCount,
  outputConnected,
  outputIdentity,
  outputPreviewRequest,
  outputRunRequest,
  outputRunning,
  outputImportRequest,
  outputAuthMode,
  outputFollowRequest
} from './outputSession'
import { initializeNexusAuth, nexusCanRun } from './authSession'
import { blenderOutputExtension } from './outputNode'
import {
  OUTPUT_NODE,
  OUTPUT_STATE_WIDGET,
  offlineSavers
} from './outputWorkflow'
import NexusRuntime from './NexusRuntime.vue'
import { useNexusOutputStore } from './nexusOutputStore'

vi.mock(import('@/scripts/app'))
vi.mock(import('./resourceSession'))
vi.mock(import('./execution'), { spy: true })

const connected = {
  connection: 'connected',
  account: 'account-1',
  authMode: 'account',
  definitions: {},
  message: '',
  tasks: []
}

beforeEach(() => {
  vi.spyOn(useQueueStore(), 'update').mockResolvedValue()
  outputFollowRequest.value = null
  vi.mocked(execution.ensureNexusExecutionSocket).mockResolvedValue(true)
  api.clientId = 'execution-client'
  outputConnected.value = false
  outputRunning.value = false
  outputIdentity.value = null
  outputAuthMode.value = null
  outputActiveCount.value = 0
  outputImportRequest.value = null
  useWorkflowStore().activeWorkflow = fromPartial<LoadedComfyWorkflow>({
    path: 'workflows/example.json'
  })
  vi.spyOn(bridge, 'resourceRequest').mockResolvedValue(connected)
})

it('updates the displayed account when the native output status reports expired authorization', async () => {
  vi.stubGlobal('acquireNexusWebUI', () => ({
    action: {
      call: vi.fn(async () => ({
        state: {
          status: 'signed_in',
          userId: 'account-1',
          workspaceId: 'workspace-1'
        },
        pending: false,
        message: '',
        stage: 'signed_in',
        canRun: true
      }))
    }
  }))
  await initializeNexusAuth()
  onTestFinished(stopDesktopHostSession)
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    connection: 'disconnected',
    auth: {
      state: { status: 'signed_out' },
      pending: false,
      message: '授权已失效',
      stage: 'failed',
      canRun: false
    }
  })
  const wrapper = render(NexusRuntime, {
    global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
  })
  onTestFinished(() => wrapper.unmount())
  await waitFor(() =>
    expect(useNexusOutputStore().status?.connection).toBe('disconnected')
  )
  expect(nexusCanRun.value).toBe(false)
  expect(desktopHostUser.value).toBeNull()
})

it.for(['account-1', 'previous-account'])(
  'receives an existing agent job only for its account (%s)',
  async (account) => {
    const wrapper = render(NexusRuntime, {
      global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
    })
    onTestFinished(() => wrapper.unmount())
    await waitFor(() => expect(outputConnected.value).toBe(true))
    outputFollowRequest.value = {
      job: 'agent-job',
      workflow: 'workflows/example.json',
      account
    }
    if (account !== 'account-1') {
      await waitFor(() => expect(outputFollowRequest.value).toBeNull())
      expect(bridge.resourceRequest).not.toHaveBeenCalledWith(
        'plugin.nexus_comfy.output',
        expect.objectContaining({ command: 'follow' })
      )
      return
    }
    await waitFor(() =>
      expect(bridge.resourceRequest).toHaveBeenCalledWith(
        'plugin.nexus_comfy.output',
        {
          command: 'follow',
          placementWorkflow: 'workflows/example.json',
          account: 'account-1',
          job: 'agent-job',
          workflow: 'workflows/example.json'
        }
      )
    )
    expect(bridge.resourceRequest).not.toHaveBeenCalledWith(
      'plugin.nexus_comfy.output',
      expect.objectContaining({ command: 'start' })
    )
  }
)

it.for(['account', 'api'])(
  'generates without automatic import or interference from an unused output in %s mode',
  async (authMode) => {
    vi.mocked(bridge.resourceRequest).mockResolvedValue({
      ...connected,
      authMode,
      definitions: offlineSavers
    })
    const graph = app.rootGraph
    const source = new LGraphNode('Generator')
    source.type = source.comfyClass = 'Generator'
    source.addOutput('image', 'IMAGE')
    graph.add(source)
    const output = new LGraphNode(OUTPUT_NODE)
    output.type = output.comfyClass = OUTPUT_NODE
    output.addInput('media', 'IMAGE')
    output.addWidget('text', 'usage', 'reference', () => undefined)
    graph.add(output)
    source.connect(0, output, 0)
    const unused = new LGraphNode(OUTPUT_NODE)
    unused.type = unused.comfyClass = OUTPUT_NODE
    unused.addInput('media', 'IMAGE')
    graph.add(unused)
    vi.mocked(app.graphToPrompt).mockImplementation(() => graphToPrompt(graph))
    const wrapper = render(NexusRuntime, {
      global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
    })
    onTestFinished(() => wrapper.unmount())
    await waitFor(() => expect(outputConnected.value).toBe(true))
    outputRunRequest.value++
    await waitFor(() =>
      expect(bridge.resourceRequest).toHaveBeenCalledWith(
        'plugin.nexus_comfy.output',
        expect.objectContaining({
          command: 'start',
          outputs: [],
          prompt: {
            [source.id]: expect.objectContaining({ class_type: 'Generator' }),
            [output.id]: {
              class_type: 'SaveImage',
              inputs: {
                filename_prefix: 'NexusComfy',
                images: [String(source.id), 0]
              }
            }
          }
        })
      )
    )
    expect(graph.nodes).toContain(unused)
    expect(output.getInputNode(0)).toBe(source)
    expect(useToast().toasts).toEqual([])
  }
)

it('detects a finished cloud connection at the next half-second check', async () => {
  vi.useFakeTimers()
  const request = vi.mocked(bridge.resourceRequest)
  request.mockResolvedValue({ ...connected, connection: 'connecting' })
  const wrapper = render(NexusRuntime, {
    global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
  })
  onTestFinished(() => {
    wrapper.unmount()
    vi.useRealTimers()
  })
  await vi.advanceTimersByTimeAsync(0)
  expect(useNexusOutputStore().status?.connection).toBe('connecting')
  request.mockResolvedValue(connected)
  await vi.advanceTimersByTimeAsync(499)
  expect(outputConnected.value).toBe(false)
  await vi.advanceTimersByTimeAsync(1)
  expect(outputConnected.value).toBe(true)
})

it('accepts task actions while saved previews are still loading and abandons a switched graph', async () => {
  const node = new LGraphNode('SaveImage')
  app.rootGraph.add(node)
  const result = Promise.withResolvers<{ url: string; expiresAtUnix: number }>()
  const url = vi.fn(() => result.promise)
  const call = vi.fn(async (name: string) =>
    name === 'plugin.nexus_comfy.placement'
      ? { ok: true }
      : {
          ref: {
            resourceId: 'preview',
            kind: 'image',
            mime: 'image/png',
            byteLength: 4,
            revision: 1
          }
        }
  )
  vi.stubGlobal('acquireNexusWebUI', () => ({
    action: { call },
    resource: { url }
  }))
  const request = vi.mocked(bridge.resourceRequest)
  request.mockResolvedValue({
    ...connected,
    tasks: [
      {
        id: 'completed',
        job: 'cloud-job',
        workflow: 'workflows/example.json',
        status: 'complete',
        active: false,
        outputs: [],
        message: '',
        directory: '/materials',
        files: ['first', 'second'].map((asset) => ({
          name: asset + '.png',
          asset,
          node: String(node.id),
          mime: 'image/png'
        }))
      }
    ]
  })
  const wrapper = render(NexusRuntime, {
    global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
  })
  onTestFinished(() => wrapper.unmount())
  try {
    await waitFor(() => expect(url).toHaveBeenCalledOnce())
    const action = useNexusOutputStore().taskAction('cancel', 'other')
    await waitFor(() =>
      expect(request).toHaveBeenCalledWith(
        'plugin.nexus_comfy.output',
        expect.objectContaining({ command: 'cancel' })
      )
    )
    expect(await action).toBe(true)
    useWorkflowStore().activeWorkflow = fromPartial<LoadedComfyWorkflow>({
      path: 'workflows/other.json'
    })
    outputPreviewRequest.value++
  } finally {
    result.resolve({
      url: 'nexus-resource://previous',
      expiresAtUnix: Date.now() / 1000 + 60
    })
  }
  await waitFor(() =>
    expect(request).toHaveBeenCalledWith(
      'plugin.nexus_comfy.output',
      expect.objectContaining({ placementWorkflow: 'workflows/other.json' })
    )
  )
  expect(
    call.mock.calls.filter(([name]) => name === 'plugin.nexus_comfy.output_preview')
  ).toHaveLength(1)
  expect(useNodeOutputStore().getNodePreviews(node)).toBeUndefined()
})

it('refreshes placement previews after idle polling has stopped', async () => {
  vi.useFakeTimers()
  const wrapper = render(NexusRuntime, {
    global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
  })
  onTestFinished(() => {
    wrapper.unmount()
    vi.useRealTimers()
  })
  const request = vi.mocked(bridge.resourceRequest)
  await vi.advanceTimersByTimeAsync(2000)
  request.mockClear()
  await vi.advanceTimersByTimeAsync(2000)
  expect(request).not.toHaveBeenCalled()

  request.mockResolvedValue({ ...connected, placementPending: true })
  const output = useNexusOutputStore()
  await output.refresh()
  expect(output.status?.placementPending).toBe(true)

  await vi.advanceTimersByTimeAsync(2000)
  expect(request).toHaveBeenCalledTimes(2)
  request.mockResolvedValue({ ...connected, placementPending: false })
  await vi.advanceTimersByTimeAsync(4000)
  expect(output.status?.placementPending).toBe(false)
  expect(request).toHaveBeenCalledTimes(3)
})

it('only refreshes live jobs when reconnecting after restoring task history', async () => {
  const task = {
    workflow: 'workflows/example.json',
    outputs: [],
    files: [],
    directory: '/materials',
    message: ''
  }
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    tasks: [
      {
        ...task,
        id: 'failed-task',
        job: 'failed-job',
        status: 'failed',
        active: false
      },
      {
        ...task,
        id: 'completed-task',
        job: 'completed-job',
        status: 'complete',
        active: false
      },
      {
        ...task,
        id: 'live-task',
        job: 'live-job',
        status: 'generating',
        active: true
      }
    ]
  })
  vi.spyOn(useQueueStore(), 'updateFresh').mockResolvedValue()
  const getJobDetail = vi
    .spyOn(api, 'getJobDetail')
    .mockImplementation(async (id) =>
      fromPartial({
        id,
        status:
          id === 'live-job'
            ? 'in_progress'
            : id === 'failed-job'
              ? 'failed'
              : 'completed'
      })
    )
  const wrapper = render(NexusRuntime, {
    global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
  })
  onTestFinished(() => wrapper.unmount())
  await waitFor(() => expect(outputRunning.value).toBe(true))

  await useReconnectQueueRefresh()()

  expect(getJobDetail.mock.calls.map(([id]) => id)).toEqual(['live-job'])
})

it.for([
  {
    when: 'reopened',
    beforeMount: (node: LGraphNode) => app.rootGraph.add(node),
    afterMount: () => Promise.resolve()
  },
  {
    when: 'loaded later',
    beforeMount: () => undefined,
    afterMount: async (node: LGraphNode) => {
      await waitFor(() => expect(outputConnected.value).toBe(true))
      app.rootGraph.add(node)
      await blenderOutputExtension.afterLoadGraph?.(app)
    }
  }
])(
  'restores the latest saved preview when the graph is $when without generation',
  async ({ beforeMount, afterMount }) => {
    const node = new LGraphNode('SaveImage')
    const afterQueued = vi.fn()
    const widget = node.addWidget('text', 'seed', 'fixed', () => undefined)
    widget.afterQueued = afterQueued
    beforeMount(node)
    const task = {
      id: 'latest',
      job: 'job-1',
      workflow: 'workflows/example.json',
      status: 'complete',
      active: false,
      outputs: [],
      message: '',
      directory: '/materials',
      files: [
        {
          name: 'result.png',
          asset: 'latest',
          node: '1',
          mime: 'image/png'
        }
      ]
    }
    vi.mocked(bridge.resourceRequest).mockResolvedValue({
      ...connected,
      tasks: [
        {
          ...task,
          id: 'cleared',
          preview_cleared: true,
          files: [{ ...task.files[0], asset: 'cleared' }]
        },
        {
          ...task,
          id: 'imported',
          local_import: true,
          files: [{ ...task.files[0], asset: 'imported' }]
        },
        {
          ...task,
          id: 'other',
          workflow: 'workflows/other.json',
          files: [{ ...task.files[0], asset: 'other' }]
        },
        task,
        {
          ...task,
          id: 'older',
          files: [{ ...task.files[0], asset: 'older' }]
        }
      ]
    })
    vi.stubGlobal('acquireNexusWebUI', () => ({
      action: {
        call: async (_name: string, payload: { asset: string }) => ({
          ref: {
            resourceId: payload.asset,
            kind: 'image',
            mime: 'image/png',
            byteLength: 4,
            revision: 1
          }
        })
      },
      resource: {
        url: async (ref: { resourceId: string }) => ({
          url: 'nexus-resource://' + ref.resourceId,
          expiresAtUnix: Date.now() / 1000 + 3600
        })
      }
    }))
    const wrapper = render(NexusRuntime, {
      global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
    })
    onTestFinished(() => wrapper.unmount())
    await afterMount(node)
    await waitFor(() =>
      expect(useNodeOutputStore().getNodePreviews(node)).toEqual([
        'nexus-resource://latest'
      ])
    )
    expect(bridge.resourceRequest).not.toHaveBeenCalledWith(
      'plugin.nexus_comfy.output',
      expect.objectContaining({ command: 'start' })
    )
    expect(afterQueued).not.toHaveBeenCalled()
  }
)

it.for([
  { mime: 'audio/mpeg', name: 'result.mp3', kind: 'audio' },
  { mime: 'video/mp4', name: 'result.mp4', kind: 'video' }
])(
  'restores a file-only $kind result to its node',
  async ({ mime, name, kind }) => {
    const node = new LGraphNode('MediaOutput')
    app.rootGraph.add(node)
    vi.mocked(bridge.resourceRequest).mockResolvedValue({
      ...connected,
      authMode: 'api',
      tasks: [
        {
          id: 'file-only',
          job: 'job-media',
          workflow: 'workflows/example.json',
          status: 'complete',
          active: false,
          outputs: [],
          node_outputs: {},
          message: '',
          directory: '/materials',
          files: [{ name, node: String(node.id), asset: 'media', mime }]
        }
      ]
    })
    vi.stubGlobal('acquireNexusWebUI', () => ({
      action: {
        call: async () => ({
          ref: {
            resourceId: 'media',
            kind: 'file',
            mime,
            byteLength: 4,
            revision: 1
          }
        })
      },
      resource: {
        url: async () => ({
          url: 'nexus-resource://media',
          expiresAtUnix: Date.now() / 1000 + 3600
        })
      }
    }))
    const executed = vi.spyOn(api, 'dispatchCustomEvent')
    const wrapper = render(NexusRuntime, {
      global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
    })
    onTestFinished(() => wrapper.unmount())
    await waitFor(() =>
      expect(executed).toHaveBeenCalledWith(
        'executed',
        expect.objectContaining({
          output: { [kind]: [{ filename: name, id: 'media', type: 'output' }] }
        })
      )
    )
    expect(
      await resolveCloudMedia(`/api/view?filename=${name}&type=output`)
    ).toEqual({ ok: true, url: 'nexus-resource://media' })
  }
)

it('preserves separate comparison outputs without adding a combined image gallery', async () => {
  const node = new LGraphNode('ImageCompare')
  app.rootGraph.add(node)
  const raw = {
    a_images: [{ filename: 'hash-a.png', asset_id: 'a', type: 'temp' }],
    b_images: [{ filename: 'hash-b.png', asset_id: 'b', type: 'temp' }]
  }
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    tasks: [
      {
        id: 'compare-task',
        job: 'compare-job',
        workflow: 'workflows/example.json',
        status: 'complete',
        active: false,
        message: '',
        directory: '/materials',
        outputs: [],
        node_outputs: { '1': raw },
        files: ['a', 'b'].map((asset) => ({
          asset,
          node: '1',
          name: `compare-${asset}.png`,
          mime: 'image/png'
        }))
      }
    ]
  })
  vi.stubGlobal('acquireNexusWebUI', () => ({
    action: {
      call: async (_name: string, payload: { asset: string }) => ({
        ref: {
          resourceId: payload.asset,
          kind: 'image',
          mime: 'image/png',
          byteLength: 4,
          revision: 1
        }
      })
    },
    resource: {
      url: async (ref: { resourceId: string }) => ({
        url: 'nexus-resource://' + ref.resourceId,
        expiresAtUnix: Date.now() / 1000 + 3600
      })
    }
  }))
  const executed = vi.spyOn(api, 'dispatchCustomEvent')
  const wrapper = render(NexusRuntime, {
    global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
  })
  onTestFinished(() => wrapper.unmount())
  await waitFor(() =>
    expect(executed).toHaveBeenCalledWith(
      'executed',
      expect.objectContaining({ output: raw })
    )
  )
  expect(useNodeOutputStore().getNodePreviews(node)).toBeUndefined()
  expect(
    await resourceTransport.resolveCloudMedia(
      '/api/view?filename=hash-a.png&type=temp'
    )
  ).toEqual({ ok: true, url: 'nexus-resource://a' })
  expect(
    await resourceTransport.resolveCloudMedia(
      '/api/view?filename=hash-b.png&type=temp'
    )
  ).toEqual({ ok: true, url: 'nexus-resource://b' })
})

it('shows saved models while other results are receiving and after a reception error without cloud downloads', async () => {
  const cache = vi.spyOn(resourceTransport, 'cacheCloudMedia')
  const preview = new LGraphNode('Preview3D')
  const final = new LGraphNode('SaveGLB')
  app.rootGraph.add(preview)
  app.rootGraph.add(final)
  const model = (filename: string, id: string) => ({
    '3d': [{ filename, id, type: 'output', subfolder: '3d' }]
  })
  const task = {
    id: 'model-task',
    job: 'model-job',
    workflow: 'workflows/example.json',
    status: 'downloading',
    active: true,
    outputs: [],
    message: '',
    directory: '/materials',
    node_outputs: {
      [preview.id]: model('hashed-preview.glb', 'preview'),
      [final.id]: model('hashed-final.glb', 'final')
    },
    files: [
      {
        name: 'preview.glb',
        asset: 'preview',
        node: String(preview.id),
        mime: 'model/gltf-binary'
      }
    ]
  }
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    tasks: [task]
  })
  const call = vi.fn(async (name: string, payload: { asset: string }) =>
    name === 'plugin.nexus_comfy.placement'
      ? { ok: true }
      : {
          ref: {
            resourceId: payload.asset,
            kind: 'file',
            mime: 'model/gltf-binary',
            byteLength: 51_169_880,
            revision: 1
          }
        }
  )
  vi.stubGlobal('acquireNexusWebUI', () => ({
    action: { call },
    resource: {
      url: async (ref: { resourceId: string }) => ({
        url: 'nexus-resource://' + ref.resourceId,
        expiresAtUnix: Date.now() / 1000 + 3600
      })
    }
  }))
  const rendered: string[] = []
  const show = (event: CustomEvent<ExecutedWsMessage>) => {
    expect(useExecutionStore().belongsToActiveWorkflow('model-job')).toBe(true)
    rendered.push(String(event.detail.node))
  }
  api.addEventListener('executed', show)
  const wrapper = render(NexusRuntime, {
    global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
  })
  onTestFinished(() => {
    wrapper.unmount()
    api.removeEventListener('executed', show)
  })
  await waitFor(() => expect(rendered).toEqual([String(preview.id)]))
  expect(
    await resolveCloudMedia(
      '/api/view?filename=hashed-preview.glb&type=output&subfolder=3d',
      undefined,
      { preview: false }
    )
  ).toEqual({ ok: true, url: 'nexus-resource://preview' })

  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    tasks: [
      {
        ...task,
        status: 'receive_error',
        active: false,
        files: [
          ...task.files,
          {
            name: 'final.glb',
            asset: 'final',
            node: String(final.id),
            mime: 'model/gltf-binary'
          }
        ]
      }
    ]
  })
  outputPreviewRequest.value++
  await waitFor(() => expect(rendered).toContain(String(final.id)))
  expect(
    await resolveCloudMedia(
      '/api/view?filename=hashed-final.glb&type=output&subfolder=3d',
      undefined,
      { preview: false }
    )
  ).toEqual({ ok: true, url: 'nexus-resource://final' })
  expect(
    call.mock.calls.every(([name]) =>
      ['plugin.nexus_comfy.output_preview', 'plugin.nexus_comfy.placement'].includes(
        name
      )
    )
  ).toBe(true)
  expect(cache).not.toHaveBeenCalledWith(
    '/api/assets/final/preview',
    expect.anything()
  )
  expect(bridge.resourceRequest).not.toHaveBeenCalledWith(
    'plugin.nexus_comfy.output',
    expect.objectContaining({ command: 'start' })
  )
})

it('does not submit a generation without its execution connection', async () => {
  vi.mocked(execution.ensureNexusExecutionSocket).mockResolvedValue(false)
  const node = new LGraphNode('Generator')
  node.type = node.comfyClass = 'Generator'
  app.rootGraph.add(node)
  vi.mocked(app.graphToPrompt).mockImplementation(() =>
    graphToPrompt(app.rootGraph)
  )
  const wrapper = render(NexusRuntime, {
    global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
  })
  onTestFinished(() => wrapper.unmount())
  await waitFor(() => expect(outputConnected.value).toBe(true))
  outputRunRequest.value++
  await waitFor(() =>
    expect(useToast().toasts).toContainEqual(
      expect.objectContaining({
        title: i18n.global.t('nexus.executionConnectionFailed')
      })
    )
  )
  expect(bridge.resourceRequest).not.toHaveBeenCalledWith(
    'plugin.nexus_comfy.output',
    expect.objectContaining({ command: 'start' })
  )
})

it('binds execution to the confirmed job without claiming unrelated early events', async () => {
  useWorkflowStore().activeWorkflow = fromPartial<LoadedComfyWorkflow>({
    path: 'workflows/example.json',
    instanceId: 'submitted-workflow'
  })
  const origin = useWorkflowStore().activeWorkflow!
  const node = new LGraphNode('Generator')
  app.rootGraph.add(node)
  vi.mocked(app.graphToPrompt).mockResolvedValue({
    workflow: {
      version: 0.4,
      nodes: [],
      links: [],
      last_node_id: 1,
      last_link_id: 0
    },
    output: { '1': { class_type: 'Generator', inputs: {} } }
  })
  const executionStore = useExecutionStore()
  executionStore.bindExecutionEvents()
  const wrapper = render(NexusRuntime, {
    global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
  })
  onTestFinished(() => {
    wrapper.unmount()
    executionStore.unbindExecutionEvents()
  })
  await waitFor(() => expect(outputConnected.value).toBe(true))
  let finishSubmission!: (value: unknown) => void
  const submission = new Promise<unknown>((resolve) => {
    finishSubmission = resolve
  })
  let taskId = ''
  vi.mocked(bridge.resourceRequest).mockImplementation(
    async (_action, payload) => {
      taskId = String(payload.requestId)
      return submission
    }
  )
  outputRunRequest.value++
  await waitFor(() => expect(taskId).not.toBe(''))
  useWorkflowStore().activeWorkflow = fromPartial<LoadedComfyWorkflow>({
    path: 'workflows/other.json',
    instanceId: 'other-workflow'
  })
  api.dispatchCustomEvent('execution_start', {
    prompt_id: 'unrelated-job',
    timestamp: Date.now()
  })
  expect(executionStore.queuedJobs['unrelated-job']?.workflow).not.toBe(origin)
  api.dispatchCustomEvent('execution_start', {
    prompt_id: 'early-job',
    timestamp: Date.now()
  })
  api.dispatchCustomEvent('progress_state', {
    prompt_id: 'early-job',
    nodes: {
      '1': {
        node_id: '1',
        prompt_id: 'early-job',
        state: 'running',
        value: 4,
        max: 10
      }
    }
  })
  expect(executionStore.queuedJobs['early-job']?.workflow).not.toBe(origin)
  const task = {
    id: taskId,
    job: 'early-job',
    workflow: origin.path,
    status: 'generating',
    active: true,
    outputs: [],
    files: [],
    directory: '/materials',
    message: ''
  }
  finishSubmission({ ...connected, newTask: taskId, tasks: [task] })
  await waitFor(() => expect(outputRunning.value).toBe(true))
  expect(executionStore.queuedJobs['early-job'].workflow).toBe(origin)
  expect(executionStore.belongsToActiveWorkflow('early-job')).toBe(false)
  api.dispatchCustomEvent('execution_start', {
    prompt_id: 'early-job',
    timestamp: Date.now()
  })
  expect(executionStore.runningJobIds).toContain('early-job')
  expect(executionStore.executingNodeIds).toEqual([])
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    tasks: [{ ...task, status: 'downloading', node_outputs: {} }]
  })
  await useNexusOutputStore().refresh()
  await waitFor(() =>
    expect(executionStore.runningJobIds).not.toContain('early-job')
  )
})

it('does not submit a paid run if the workflow changed while it was being prepared', async () => {
  vi.mocked(app.graphToPrompt).mockImplementation(async () => {
    useWorkflowStore().activeWorkflow = fromPartial<LoadedComfyWorkflow>({
      path: 'workflows/other.json'
    })
    return {
      workflow: {
        version: 0.4,
        nodes: [],
        links: [],
        last_node_id: 0,
        last_link_id: 0
      },
      output: { '2': { class_type: 'SaveImage', inputs: { images: ['1', 0] } } }
    }
  })
  const wrapper = render(NexusRuntime, {
    global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
  })
  onTestFinished(() => wrapper.unmount())
  await waitFor(() => expect(outputConnected.value).toBe(true))
  outputRunRequest.value++
  await waitFor(() => expect(useToast().toasts).toHaveLength(1))
  expect(bridge.resourceRequest).not.toHaveBeenCalledWith(
    'plugin.nexus_comfy.output',
    expect.objectContaining({ command: 'start' })
  )
})

it('does not submit a workflow after its input context changes during preflight', async () => {
  let finishPreflight!: (value: { ok: true }) => void
  const promise = new Promise<{ ok: true }>((resolve) => {
    finishPreflight = resolve
  })
  const preflight = vi
    .spyOn(templateResources, 'prepareCloudTemplate')
    .mockReturnValueOnce(promise)
  const wrapper = render(NexusRuntime, {
    global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
  })
  onTestFinished(() => wrapper.unmount())
  await waitFor(() => expect(outputConnected.value).toBe(true))
  outputRunRequest.value++
  await waitFor(() => expect(preflight).toHaveBeenCalledOnce())
  inputEpoch.value++
  finishPreflight({ ok: true })
  await waitFor(() => expect(useToast().toasts).toHaveLength(1))
  expect(bridge.resourceRequest).not.toHaveBeenCalledWith(
    'plugin.nexus_comfy.output',
    expect.objectContaining({ command: 'start' })
  )
})

it('allows virtual nodes to prepare the graph before the run is submitted', async () => {
  const graph = app.rootGraph
  const virtual = new LGraphNode('Virtual')
  virtual.isVirtualNode = true
  virtual.applyToGraph = () => {
    graph._version++
  }
  graph.add(virtual)
  const source = new LGraphNode('Generator')
  source.type = source.comfyClass = 'Generator'
  source.addOutput('image', 'IMAGE')
  graph.add(source)
  const saved = new LGraphNode('SaveImage')
  saved.type = saved.comfyClass = 'SaveImage'
  saved.addInput('images', 'IMAGE')
  graph.add(saved)
  source.connect(0, saved, 0)
  vi.mocked(app.graphToPrompt).mockImplementation(() => graphToPrompt(graph))
  const wrapper = render(NexusRuntime, {
    global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
  })
  onTestFinished(() => wrapper.unmount())
  await waitFor(() => expect(outputConnected.value).toBe(true))
  outputRunRequest.value++
  await waitFor(() =>
    expect(bridge.resourceRequest).toHaveBeenCalledWith(
      'plugin.nexus_comfy.output',
      expect.objectContaining({ command: 'start' })
    )
  )
  expect(useToast().toasts).toEqual([])
})

it('preserves an explicitly selected API connection when the signed-in account is restored', async () => {
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    account: 'api:selected',
    authMode: 'api'
  })
  const call = vi.fn().mockResolvedValue({ ok: true })
  vi.stubGlobal('acquireNexusWebUI', () => ({ action: { call } }))
  const wrapper = render(NexusRuntime, {
    global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
  })
  onTestFinished(() => {
    wrapper.unmount()
    stopDesktopHostSession()
    nexusCanRun.value = false
  })
  await waitFor(() => expect(outputIdentity.value).toBe('api:selected'))
  nexusCanRun.value = true
  await startDesktopHostSession(
    fromPartial<DesktopHostAuthBridge>({
      onChanged: () => () => undefined,
      getState: async () => ({ status: 'signed_in', userId: 'account-1' })
    })
  )
  await waitFor(() => expect(bridge.resourceRequest).toHaveBeenCalledTimes(2))
  expect(call).toHaveBeenCalledExactlyOnceWith('plugin.nexus_comfy.placement', {
    command: 'context',
    account: 'api:selected',
    workflow: 'workflows/example.json'
  })
  expect(outputAuthMode.value).toBe('api')
})

it('keeps a successful existing import successful even if its preview cannot be opened', async () => {
  const graph = app.rootGraph
  const source = new LGraphNode('Generator')
  source.type = source.comfyClass = 'Generator'
  source.addOutput('image', 'IMAGE')
  graph.add(source)
  const output = new LGraphNode(OUTPUT_NODE)
  output.type = output.comfyClass = OUTPUT_NODE
  output.addInput('media', 'IMAGE')
  output.addWidget('text', 'usage', 'reference', () => undefined)
  const state = output.addWidget(
    'text',
    OUTPUT_STATE_WIDGET,
    '',
    () => undefined
  )
  graph.add(output)
  source.connect(0, output, 0)
  vi.mocked(app.graphToPrompt).mockResolvedValue(await graphToPrompt(graph))
  vi.mocked(bridge.resourceRequest).mockImplementation(
    async (_action, payload) =>
      payload.command === 'import_existing'
        ? {
            ...connected,
            tasks: [
              {
                id: 'import-1',
                job: 'job-1',
                status: 'complete',
                active: false,
                message: '',
                directory: '/materials',
                outputs: [{}],
                files: [
                  {
                    name: 'image.png',
                    node: '2',
                    asset: 'asset-1',
                    mime: 'image/png'
                  }
                ]
              }
            ]
          }
        : connected
  )
  vi.stubGlobal('acquireNexusWebUI', () => ({
    action: {
      call: vi.fn().mockResolvedValue({
        ref: {
          resourceId: 'image',
          kind: 'image',
          mime: 'image/png',
          byteLength: 4,
          revision: 1
        }
      })
    },
    resource: { url: vi.fn().mockRejectedValue(new Error('preview expired')) }
  }))
  const wrapper = render(NexusRuntime, {
    global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
  })
  onTestFinished(() => wrapper.unmount())
  await waitFor(() => expect(outputConnected.value).toBe(true))
  outputImportRequest.value = { node: output }
  await waitFor(() =>
    expect(state.value).toBe(i18n.global.t('nexus.task_complete'))
  )
  expect(outputConnected.value).toBe(true)
  expect(bridge.resourceRequest).not.toHaveBeenCalledWith(
    'plugin.nexus_comfy.output',
    expect.objectContaining({ command: 'start' })
  )
})

it('restores a submitted result after switching workflows and rebuilding its nodes', async () => {
  const node = new LGraphNode('SaveImage')
  app.rootGraph.add(new LGraphNode('Generator'))
  app.rootGraph.add(node)
  vi.mocked(app.graphToPrompt).mockResolvedValue({
    workflow: {
      version: 0.4,
      last_node_id: 2,
      last_link_id: 0,
      nodes: [],
      links: []
    },
    output: { '2': { class_type: 'SaveImage', inputs: { images: ['1', 0] } } }
  })
  const wrapper = render(NexusRuntime, {
    global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
  })
  await waitFor(() => expect(outputConnected.value).toBe(true))
  let taskId = ''
  vi.mocked(bridge.resourceRequest).mockImplementation(
    async (_action, payload) => {
      taskId = String(payload.requestId)
      return { ...connected, newTask: taskId }
    }
  )
  outputRunRequest.value++
  await waitFor(() => {
    expect(useToast().toasts).toEqual([])
    expect(bridge.resourceRequest).toHaveBeenCalledWith(
      'plugin.nexus_comfy.output',
      expect.objectContaining({ command: 'start', outputs: [] })
    )
  })
  const originalWorkflow = useWorkflowStore().activeWorkflow
  useWorkflowStore().activeWorkflow = fromPartial<LoadedComfyWorkflow>({
    path: 'workflows/other.json'
  })
  app.rootGraph.remove(node)
  const restored = new LGraphNode('SaveImage')
  restored.id = node.id
  app.rootGraph.add(restored)
  useWorkflowStore().activeWorkflow = originalWorkflow
  vi.stubGlobal('acquireNexusWebUI', () => ({
    action: {
      call: vi.fn().mockResolvedValue({
        ref: {
          resourceId: 'result',
          kind: 'image',
          mime: 'image/png',
          byteLength: 4,
          revision: 1
        }
      })
    },
    resource: {
      url: vi.fn().mockResolvedValue({
        url: 'nexus-resource://result',
        expiresAtUnix: Date.now() / 1000 + 3600
      })
    }
  }))
  const preview = vi
    .spyOn(useNodeOutputStore(), 'setNodePreviewsByExecutionId')
    .mockImplementation(() => {})
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    tasks: [
      {
        id: taskId,
        workflow: 'workflows/example.json',
        job: 'job-1',
        status: 'complete',
        active: false,
        message: '',
        directory: '/materials',
        outputs: [],
        files: [
          {
            name: 'result.png',
            asset: 'asset-1',
            node: '2',
            mime: 'image/png',
            ref: {
              resourceId: 'result',
              kind: 'file',
              mime: 'image/png',
              byteLength: 4,
              revision: 1
            }
          }
        ]
      }
    ]
  })
  await useNexusOutputStore().refresh()
  await waitFor(() =>
    expect(preview).toHaveBeenCalledWith('2', ['nexus-resource://result'])
  )
  expect(outputActiveCount.value).toBe(0)
  wrapper.unmount()
})

it.for([
  {
    when: 'succeeds',
    reply: connected,
    failures: [],
    attention: [],
    titles: []
  },
  {
    when: 'fails',
    reply: { error: 'Import target unavailable' },
    failures: [
      {
        id: 'failed-import',
        job: 'existing-job',
        status: 'import_error',
        active: false,
        local_import: true,
        message: '',
        directory: '/materials',
        files: [],
        outputs: []
      }
    ],
    attention: ['failed-import'],
    titles: ['Import target unavailable', 'Import incomplete']
  }
])(
  'imports an existing branch without generating again when the import $when',
  async ({ reply, failures, attention, titles }) => {
    const graph = app.rootGraph
    const source = new LGraphNode('Generator')
    source.type = source.comfyClass = 'Generator'
    source.addOutput('image', 'IMAGE')
    graph.add(source)
    const output = new LGraphNode(OUTPUT_NODE)
    output.type = output.comfyClass = OUTPUT_NODE
    output.addInput('media', 'IMAGE')
    output.addWidget('text', 'usage', 'reference', () => undefined)
    output.addWidget('text', OUTPUT_STATE_WIDGET, '', () => undefined)
    graph.add(output)
    source.connect(0, output, 0)
    const unconnected = new LGraphNode(OUTPUT_NODE)
    unconnected.type = unconnected.comfyClass = OUTPUT_NODE
    unconnected.addInput('media', 'IMAGE')
    graph.add(unconnected)
    vi.mocked(app.graphToPrompt).mockResolvedValue(await graphToPrompt(graph))
    let imported = false
    vi.mocked(bridge.resourceRequest).mockImplementation(
      async (_name, payload) => {
        if (payload.command === 'import_existing') {
          imported = true
          return reply
        }
        return imported ? { ...connected, tasks: failures } : connected
      }
    )
    const wrapper = render(NexusRuntime, {
      global: { plugins: [i18n], stubs: { Dialog: true, Teleport: true } }
    })
    await waitFor(() => expect(outputConnected.value).toBe(true))
    outputImportRequest.value = { node: output }
    await waitFor(() => {
      expect(bridge.resourceRequest).toHaveBeenCalledWith(
        'plugin.nexus_comfy.output',
        expect.objectContaining({
          command: 'import_existing',
          workflow: 'workflows/example.json',
          source: { node: String(source.id), slot: 0, media: 'image' },
          output: expect.objectContaining({
            usage: 'reference',
            node: String(output.id)
          })
        })
      )
    })
    await waitFor(() =>
      expect(
        useNexusOutputStore().attentionTasks.map((task) => task.id)
      ).toEqual(attention)
    )
    expect(useToast().toasts.map((toast) => toast.title)).toEqual(titles)
    expect(bridge.resourceRequest).not.toHaveBeenCalledWith(
      'plugin.nexus_comfy.output',
      expect.objectContaining({ command: 'start' })
    )
    expect(outputImportRequest.value).toBeNull()
    wrapper.unmount()
  }
)
