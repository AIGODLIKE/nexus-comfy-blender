import { computed, shallowRef, watch } from 'vue'
import { defineStore } from 'pinia'
import { z } from 'zod'

import { i18n } from '@/i18n'
import { LGraphNode } from '@/lib/litegraph/src/LGraphNode'
import { useCanvasStore } from '@/renderer/core/canvas/canvasStore'
import { useWorkflowStore } from '@/platform/workflow/management/stores/workflowStore'
import { useToast } from '@/components/ui/toast/toastStore'
import { useImageCompareImages } from '@/renderer/extensions/vueNodes/widgets/composables/useImageCompareImages'
import { useNodeOutputStore } from '@/stores/nodeOutputStore'
import { reportError } from '@/platform/telemetry/reportError'
import type { ComfyExtension } from '@/types/comfy'

import { responseMessage } from './cloudSession'
import { isNexusHost } from './environment'
import { runBridgeOperation } from './bridge'
import { useNexusOutputStore } from './nexusOutputStore'
import { cloudMediaRoute, cloudResourceRequest } from './resourceTransport'
import { outputIdentity } from './outputSession'
import { matchesResultFile, mediaByType, offlineSavers } from './outputWorkflow'

const supportedMedia = new Set<string>(
  Object.values(mediaByType).filter((value) => value !== undefined)
)
const mediaSaver = z.object({
  output_node: z.literal(true),
  input: z.object({ required: z.record(z.string(), z.array(z.unknown())) })
})

type Task = NonNullable<
  ReturnType<typeof useNexusOutputStore>['status']
>['tasks'][number]
type Candidate = Task['files'][number] & {
  task: string
  side?: 'before' | 'after'
  inputRoute?: string
}
type Selection = {
  account: string
  workflow: string
  node: LGraphNode
  files: Candidate[]
}
type PlacementState =
  | { phase: 'idle' }
  | { phase: 'choosing'; selection: Selection }
  | { phase: 'starting' }

export const usePlacementStore = defineStore('nexusPlacement', () => {
  const output = useNexusOutputStore()
  const canvas = useCanvasStore()
  const workflow = useWorkflowStore()
  const toast = useToast()
  const { t } = i18n.global
  const state = shallowRef<PlacementState>({ phase: 'idle' })
  const node = computed(() => {
    const selected = canvas.selectedItems
    return selected.length === 1 && selected[0] instanceof LGraphNode
      ? selected[0]
      : undefined
  })
  const nodeId = computed(
    () =>
      [...output.currentNodes()].find(([, item]) => item === node.value)?.[0]
  )
  const compareNode = computed(() =>
    node.value?.type === 'ImageCompare' ? node.value : undefined
  )
  const comparison = useImageCompareImages(compareNode)
  const files = computed<Candidate[]>(() => {
    const task = output.currentWorkflowTask
    if (!task?.files.length || task.preview_cleared || !nodeId.value) return []
    if (compareNode.value) {
      const choices: Candidate[] = []
      for (const [side, urls] of [
        ['before', comparison.beforeImages.value],
        ['after', comparison.afterImages.value]
      ] as const) {
        for (const url of urls) {
          if (!url) continue
          const route = cloudMediaRoute(url, { preview: false })
          const asset = route?.match(
            /^\/api\/assets\/([\w-]+)\/(?:content|preview|thumbnail)$/
          )?.[1]
          const file = task.files.find(
            (item) =>
              item.placement?.media === 'image' &&
              (item.url === url || item.asset === asset)
          )
          if (file) {
            choices.push({ ...file, task: task.id, side })
          } else if (route) {
            const source = new URL(url, document.baseURI)
            const filename = source.searchParams.get('filename')
            if (
              ['/api/view', '/view'].includes(source.pathname) &&
              source.searchParams.get('type') === 'input' &&
              filename
            ) {
              choices.push({
                task: task.id,
                node: nodeId.value,
                asset: route,
                name: filename,
                side,
                inputRoute: route,
                url,
                placement: { media: 'image', ready: true, reason: '' }
              })
            }
          }
        }
      }
      return choices
    }
    return task.files
      .filter(
        (file) =>
          supportedMedia.has(file.placement?.media ?? '') &&
          (file.node === nodeId.value ||
            task.sources?.[file.node]?.node === nodeId.value)
      )
      .map((file) => ({ ...file, task: task.id }))
  })
  const visible = computed(() => {
    if (!node.value) return false
    if (compareNode.value || files.value.length) return true
    if (
      nodeId.value !== undefined &&
      Object.values(output.currentWorkflowTask?.sources ?? {}).some(
        (source) =>
          source.node === nodeId.value && supportedMedia.has(source.media)
      )
    )
      return true
    const type = node.value.type
    const definition = mediaSaver.safeParse(
      output.status?.definitions[type] ?? offlineSavers[type]
    )
    return (
      definition.success &&
      Object.values(definition.data.input.required).some(
        ([type]) =>
          typeof type === 'string' &&
          type.split(',').some((part) => mediaByType[part.trim()])
      )
    )
  })
  const usable = computed(() =>
    files.value.filter((file) => file.placement?.ready)
  )
  const disabled = computed(
    () => state.value.phase !== 'idle' || !usable.value.length
  )
  const tooltip = computed(() =>
    state.value.phase === 'starting'
      ? t('nexus.placementStarting')
      : usable.value.length
        ? t('nexus.placeInBlender')
        : files.value[0]?.placement?.reason || t('nexus.placementNotReady')
  )

  async function call(
    payload: Record<string, unknown>,
    isCurrent: () => boolean = () => true,
    image?: Blob
  ) {
    try {
      const result = await runBridgeOperation(() => {
        if (!isCurrent())
          return Promise.resolve({ error: t('nexus.outputSelectionChanged') })
        const action = window.acquireNexusWebUI().action
        return image
          ? action.callWithResource('plugin.nexus_comfy.placement', {
              resource: image,
              mime: image.type,
              params: payload
            })
          : action.call('plugin.nexus_comfy.placement', payload)
      })
      const reply = z
        .union([
          z.object({ ok: z.literal(true) }),
          z.object({ error: z.string() })
        ])
        .parse(result)
      if ('error' in reply) {
        toast.error(reply.error)
      }
    } catch (error) {
      reportError(error, {
        errorType: 'failure_starting_material_placement',
        surface: 'assets'
      })
      toast.error(t('nexus.outputError'), { description: String(error) })
    }
  }

  function selectedFiles() {
    const candidates = usable.value
    if (!node.value || compareNode.value) return candidates
    const images = useNodeOutputStore().getNodeOutputs(node.value)?.images
    const index = node.value.imageIndex
    if (!images?.length || (images.length > 1 && index == null))
      return candidates
    if (!files.value.some((file) => file.placement?.media === 'image'))
      return candidates
    const selectedIndex = images.length === 1 ? 0 : (index ?? -1)
    if (selectedIndex < 0 || selectedIndex >= images.length) return []
    const image = images[selectedIndex]
    return candidates.filter(
      (file) =>
        file.placement?.media === 'image' && matchesResultFile(file, image)
    )
  }

  async function place(file: Candidate, selection: Selection) {
    const isCurrent = () =>
      selection.account === outputIdentity.value &&
      selection.workflow === workflow.activeWorkflow?.path &&
      node.value === selection.node &&
      selectedFiles().some(
        (item) =>
          item.task === file.task &&
          item.node === file.node &&
          item.asset === file.asset &&
          item.side === file.side
      )
    state.value = { phase: 'starting' }
    try {
      let image: Blob | undefined
      if (file.inputRoute) {
        if (!isCurrent()) {
          toast.error(t('nexus.outputSelectionChanged'))
          return
        }
        const controller = new AbortController()
        const stop = watch(isCurrent, (current) => {
          if (!current)
            controller.abort(new Error(t('nexus.outputSelectionChanged')))
        })
        try {
          const response = await cloudResourceRequest(
            file.inputRoute,
            controller.signal
          )
          if (!response.ok) {
            toast.error(await responseMessage(response))
            return
          }
          image = await response.blob()
        } finally {
          stop()
        }
      }
      await call(
        {
          command: file.inputRoute ? 'begin_input' : 'begin',
          account: selection.account,
          workflow: selection.workflow,
          id: file.task,
          node: file.node,
          asset: file.asset
        },
        isCurrent,
        image
      )
    } catch (error) {
      toast.error(t('nexus.outputError'), { description: String(error) })
    } finally {
      state.value = { phase: 'idle' }
    }
  }

  async function start() {
    if (
      disabled.value ||
      !node.value ||
      !outputIdentity.value ||
      !workflow.activeWorkflow?.path
    )
      return
    const selection: Selection = {
      account: outputIdentity.value,
      workflow: workflow.activeWorkflow.path,
      node: node.value,
      files: selectedFiles()
    }
    if (!selection.files.length) {
      toast.error(t('nexus.placementSelectedNotReady'))
      return
    }
    if (!compareNode.value && selection.files.length === 1)
      await place(selection.files[0], selection)
    else state.value = { phase: 'choosing', selection }
  }

  async function choose(file: Candidate) {
    if (state.value.phase === 'choosing')
      await place(file, state.value.selection)
  }

  function cancelChoice() {
    if (state.value.phase === 'choosing') state.value = { phase: 'idle' }
  }

  watch(
    () => {
      if (state.value.phase !== 'choosing') return false
      const { selection } = state.value
      const task = output.currentWorkflowTask
      return (
        selection.node !== node.value ||
        !task ||
        task.preview_cleared ||
        task.id !== selection.files[0]?.task
      )
    },
    (outdated) => {
      if (outdated) cancelChoice()
    }
  )

  async function synchronizeContext() {
    cancelChoice()
    if (isNexusHost())
      await call({
        command: 'context',
        account: outputIdentity.value,
        workflow: workflow.activeWorkflow?.path ?? null
      })
  }

  return {
    state,
    visible,
    disabled,
    tooltip,
    start,
    choose,
    cancelChoice,
    synchronizeContext
  }
})

export const placementExtension: ComfyExtension = {
  name: 'Nexus.MaterialPlacement',
  commands: [
    {
      id: 'Nexus.PlaceMaterial',
      label: () => i18n.global.t('nexus.placeInBlender'),
      tooltip: () => usePlacementStore().tooltip,
      icon: 'nexus-placement-icon',
      disabled: () => !isNexusHost() || usePlacementStore().disabled,
      function: () => usePlacementStore().start()
    }
  ],
  getSelectionToolboxCommands() {
    return isNexusHost() && usePlacementStore().visible
      ? ['Nexus.PlaceMaterial']
      : []
  }
}
