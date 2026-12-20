import { useIntervalFn } from '@vueuse/core'
import { onScopeDispose, ref, watch, computed } from 'vue'
import { defineStore } from 'pinia'
import { i18n } from '@/i18n'
import { z } from 'zod'

import { downloadBlob } from '@/base/common/downloadUtil'
import { useToast } from '@/components/ui/toast/toastStore'
import type { LGraph } from '@/lib/litegraph/src/LGraph'
import type { LGraphNode } from '@/lib/litegraph/src/LGraphNode'
import { app } from '@/scripts/app'
import { api } from '@/scripts/api'
import { desktopHostUser } from '@/platform/auth/desktopHost/desktopHostSession'
import { zTaskOutput } from '@/platform/remote/comfyui/execution/types'
import type { ResultItem } from '@/platform/remote/comfyui/execution/types'
import { useNodeOutputStore } from '@/stores/nodeOutputStore'
import { useExecutionStore } from '@/stores/executionStore'
import { useQueueStore } from '@/stores/queueStore'
import type { ComfyApiWorkflow } from '@/platform/workflow/validation/schemas/workflowSchema'
import { tryNormalizeNodeExecutionId } from '@/types/nodeIdentification'
import { executeWidgetsCallback } from '@/utils/litegraphUtil'
import { applyPromotedWidgetControl } from '@/core/graph/subgraph/promotedWidgetControl'
import { useWorkflowStore } from '@/platform/workflow/management/stores/workflowStore'
import type { LoadedComfyWorkflow } from '@/platform/workflow/management/stores/workflowStore'
import { reportError } from '@/platform/telemetry/reportError'

import {
  resourceRequest,
  runBridgeOperation,
  resourceRefSchema
} from './bridge'
import { applyNexusAuthStatus, nexusCanRun } from './authSession'
import {
  registerNexusExecution,
  ensureNexusExecutionSocket,
  runNexusWorkflow,
  cancelNexusWorkflow,
  hasPendingNexusInputs
} from './execution'
import { resourceSessionKey, inputEpoch } from './cloudSession'
import { prepareCloudTemplate } from './templateResources'
import { refreshCloudFeatures } from './resourceSession'
import {
  outputConnected,
  outputRunning,
  outputRunRequest,
  outputIdentity,
  outputAuthMode,
  outputActiveCount,
  outputCanCancel,
  outputTaskRequest,
  outputPreviewRequest,
  outputCancelRequest,
  outputImportRequest,
  outputFollowRequest
} from './outputSession'
import {
  OUTPUT_STATE_WIDGET,
  convertBlenderOutputs,
  selectBlenderOutput,
  resultSources,
  matchesResultFile,
  offlineSavers
} from './outputWorkflow'
import { cacheCloudMedia } from './resourceTransport'

const replySchema = z.object({
  newTask: z.string().optional(),
  connection: z.enum(['disconnected', 'connecting', 'connected']),
  account: z.string().nullable().optional(),
  authMode: z.enum(['account', 'api']).nullable().optional(),
  auth: z.unknown().optional(),
  message: z.string(),
  placementPending: z.boolean().optional(),
  definitions: z.record(z.string(), z.unknown()),
  tasks: z.array(
    z.object({
      id: z.string(),
      job: z.string().nullable(),
      status: z.string(),
      active: z.boolean(),
      local_import: z.boolean().optional(),
      preview_cleared: z.boolean().optional(),
      workflow: z.string().optional(),
      client_id: z.string().optional(),
      message: z.string(),
      directory: z.string(),
      sources: z
        .record(
          z.string(),
          z.object({ node: z.string(), slot: z.number(), media: z.string() })
        )
        .optional(),
      files: z.array(
        z.object({
          name: z.string(),
          node: z.string(),
          asset: z.string(),
          mime: z.string().optional(),
          url: z.string().optional(),
          placement: z
            .object({
              ready: z.boolean(),
              reason: z.string(),
              media: z.string().nullish()
            })
            .optional()
        })
      ),
      outputs: z.array(z.unknown()),
      node_outputs: zTaskOutput.optional(),
      progress: z.object({ value: z.number() }).nullish(),
      download_bytes: z.number().optional()
    })
  )
})

type PreviewBatch = {
  task: z.infer<typeof replySchema>['tasks'][number]
  nodes: Map<string, LGraphNode>
}

export const useNexusOutputStore = defineStore('nexusOutput', () => {
  const { t } = i18n.global
  const toast = useToast()
  const taskGraphs = new Map<
    string,
    {
      nodes: Map<string, LGraphNode>
      workflow: LoadedComfyWorkflow
      prompt: ComfyApiWorkflow
      job?: string
    }
  >()
  const previews = new Map<string, { url: string; expires: number }>()
  const displayed = new Map<string, string>()
  const queued = new Set<string>()
  const previewErrors = new Set<string>()
  const notifiedStates = new Map<string, string>()
  const busy = ref(false)
  const polling = ref(false)
  const status = ref<z.infer<typeof replySchema>>()
  const workflows = useWorkflowStore()
  const currentWorkflowTask = computed(() => {
    const path = workflows.activeWorkflow?.path
    return path
      ? status.value?.tasks.find(
          (task) => !task.local_import && task.workflow === path
        )
      : undefined
  })
  let previewPlan:
    | { batches: PreviewBatch[]; isCurrent: () => boolean }
    | undefined
  let restoringPreviews = false
  let disposed = false
  onScopeDispose(() => {
    disposed = true
    previewPlan = undefined
  })
  watch(
    () =>
      JSON.stringify(
        status.value?.tasks
          .filter((task) => task.job && !task.local_import)
          .map((task) => [task.job, task.status]) ?? []
      ),
    () => {
      void useQueueStore().update()
    }
  )
  let pendingControl: Promise<boolean> = Promise.resolve(true)
  const nativeActiveTasks = computed(
    () => status.value?.tasks.filter((task) => task.active) ?? []
  )

  function bindTaskJob(
    task: NonNullable<ReturnType<typeof taskGraphs.get>>,
    job: string
  ) {
    if (task.job === job) return
    useExecutionStore().storeJob({
      id: job,
      nodes: Object.keys(task.prompt),
      promptOutput: task.prompt,
      workflow: task.workflow,
      mode: 'graph'
    })
    task.job = job
  }

  async function restorePreviews() {
    if (restoringPreviews) return
    restoringPreviews = true
    try {
      while (previewPlan) {
        const { batches, isCurrent } = previewPlan
        previewPlan = undefined
        try {
          for (const { task, nodes } of batches) {
            if (!isCurrent()) break
            await showResults(task, nodes, isCurrent)
          }
        } catch (error) {
          reportError(error, {
            surface: 'assets',
            errorType: 'error_loading_resource'
          })
        }
      }
    } finally {
      restoringPreviews = false
    }
  }

  async function showResults(
    task: z.infer<typeof replySchema>['tasks'][number],
    nodes: Map<string, LGraphNode>,
    isCurrent: () => boolean
  ) {
    const workflow = useWorkflowStore().activeWorkflow
    for (const file of task.files) {
      if (!isCurrent()) return
      if (!nodes.has(file.node)) continue
      const key = `${task.id}:${file.asset}:${file.node}`
      let cached = previews.get(key)
      if (!cached || cached.expires < Date.now() / 1000 + 30) {
        try {
          const bridge = window.acquireNexusWebUI()
          const value = await runBridgeOperation(() => {
            if (!isCurrent()) return Promise.resolve(undefined)
            return bridge.action.call('plugin.nexus_comfy.output_preview', {
              id: task.id,
              asset: file.asset,
              node: file.node
            })
          })
          if (!isCurrent()) return
          const failure = z.object({ error: z.string() }).safeParse(value)
          if (failure.success) {
            if (!previewErrors.has(key)) toast.error(failure.data.error)
            previewErrors.add(key)
            continue
          }
          const reply = z.object({ ref: resourceRefSchema }).parse(value)
          const result = await runBridgeOperation(() =>
            isCurrent()
              ? bridge.resource.url(reply.ref)
              : Promise.resolve(undefined)
          )
          if (!result || !isCurrent()) return
          cached = { url: result.url, expires: result.expiresAtUnix }
          previews.set(key, cached)
          previewErrors.delete(key)
        } catch (error) {
          if (!isCurrent()) return
          if (!previewErrors.has(key)) {
            reportError(error, {
              surface: 'assets',
              errorType: 'error_loading_resource'
            })
            toast.error(t('nexus.outputError'), { description: String(error) })
          }
          previewErrors.add(key)
        }
      }
      file.url = cached?.url
    }
    if (!isCurrent() || (task.workflow && task.workflow !== workflow?.path))
      return
    for (const [id, node] of nodes) {
      if (node.graph?.getNodeById(node.id) !== node) continue
      const files = task.files.filter((file) => file.node === id && file.url)
      const fallback: Record<string, ResultItem[]> = {}
      for (const file of files) {
        const kind = file.mime?.startsWith('model/')
          ? '3d'
          : file.mime?.startsWith('audio/')
            ? 'audio'
            : file.mime?.startsWith('video/')
              ? 'video'
              : file.mime?.startsWith('image/')
                ? 'images'
                : undefined
        if (kind)
          (fallback[kind] ??= []).push({
            filename: file.name,
            id: file.asset,
            type: 'output'
          })
      }
      const raw =
        task.node_outputs?.[id] ??
        (Object.keys(fallback).length ? fallback : undefined)
      const entries = Object.entries(raw ?? {}).flatMap(([kind, value]) =>
        Array.isArray(value)
          ? value.flatMap((item: unknown) => {
              const parsed = z
                .object({
                  filename: z.string(),
                  id: z.string().optional(),
                  asset_id: z.string().optional(),
                  subfolder: z.string().optional(),
                  type: z.string().optional()
                })
                .safeParse(item)
              return parsed.success ? [{ ...parsed.data, kind }] : []
            })
          : []
      )
      const findFile = (entry: (typeof entries)[number]) =>
        files.find((file) => matchesResultFile(file, entry))
      if (entries.some((entry) => !findFile(entry))) continue
      for (const entry of entries) {
        const file = findFile(entry)
        const cached =
          file && previews.get(`${task.id}:${file.asset}:${file.node}`)
        if (!cached) continue
        const resource = { url: cached.url, expiresAtUnix: cached.expires }
        const parts = entry.filename.split('/')
        const filename = parts.pop() ?? entry.filename
        const subfolder = [entry.subfolder, ...parts].filter(Boolean).join('/')
        const params = new URLSearchParams({
          filename,
          subfolder,
          type: entry.type ?? 'output'
        })
        cacheCloudMedia('/api/view?' + params, resource)
        cacheCloudMedia(`/api/assets/${file.asset}/content`, resource)
        if (file.mime?.startsWith('image/'))
          cacheCloudMedia(`/api/assets/${file.asset}/preview`, resource)
      }
      const displayKey = `${task.id}:${id}`
      const signature = JSON.stringify([raw, files.map((file) => file.url)])
      if (displayed.get(displayKey) === signature) continue
      if (raw)
        api.dispatchCustomEvent('executed', {
          node: id,
          display_node: id,
          prompt_id: task.job ?? task.id,
          output: raw
        })
      const images = task.files.filter(
        (file) =>
          file.node === id &&
          file.mime?.startsWith('image/') &&
          file.url &&
          (!raw ||
            entries.some(
              (entry) => entry.kind === 'images' && findFile(entry) === file
            ))
      )
      const executionId = tryNormalizeNodeExecutionId(id)
      if (images.length && executionId)
        useNodeOutputStore().setNodePreviewsByExecutionId(
          executionId,
          images.flatMap((file) => (file.url ? [file.url] : []))
        )
      node.setDirtyCanvas(true, true)
      displayed.set(displayKey, signature)
    }
  }

  function control(
    command: string,
    payload: Record<string, unknown> = {},
    isCurrent: () => boolean = () => true
  ) {
    const next = pendingControl.then(() => {
      if (!isCurrent()) {
        toast.error(t('nexus.outputSelectionChanged'))
        return false
      }
      return readStatus(command, payload)
    })
    pendingControl = next
    return next
  }

  async function readStatus(command: string, payload: Record<string, unknown>) {
    let received = false
    try {
      const requestedWorkflow = useWorkflowStore().activeWorkflow?.path ?? null
      const result = await resourceRequest('plugin.nexus_comfy.output', {
        command,
        ...payload,
        placementWorkflow: requestedWorkflow
      })
      const error = z.object({ error: z.string() }).safeParse(result)
      if (error.success) {
        toast.error(error.data.error)
        return false
      }
      status.value = replySchema.parse(result)
      if (status.value.auth !== undefined)
        applyNexusAuthStatus(status.value.auth)
      received = true
      outputIdentity.value = status.value.account ?? null
      outputAuthMode.value = status.value.authMode ?? null
      outputConnected.value = status.value.connection === 'connected'
      outputCanCancel.value = status.value.tasks.some(
        (task) =>
          task.active &&
          task.job &&
          ['submitting', 'generating'].includes(task.status)
      )
      outputRunning.value = status.value.tasks.some((task) => task.active)
      outputActiveCount.value = status.value.tasks.filter(
        (task) => task.active
      ).length
      const activeWorkflow = useWorkflowStore().activeWorkflow
      const workflow = activeWorkflow?.path
      const previewRequest = outputPreviewRequest.value
      const previewSession = resourceSessionKey()
      const previewAccount = outputIdentity.value
      const previewTask = currentWorkflowTask.value
      const executionStore = useExecutionStore()
      const restoredNodes =
        app.isGraphReady && (workflow ?? null) === requestedWorkflow
          ? currentNodes()
          : new Map<string, LGraphNode>()
      const claimedPreviews = new Set<string>()
      const batches: PreviewBatch[] = []
      for (const task of status.value.tasks) {
        if (task.job && !task.local_import) {
          const submitted = taskGraphs.get(task.id)
          if (submitted) {
            bindTaskJob(submitted, task.job)
          } else if (activeWorkflow && task.workflow === workflow) {
            if (
              task.active &&
              (task.status === 'submitting' || task.status === 'generating')
            ) {
              executionStore.registerJobOwner(task.job, activeWorkflow)
            } else {
              executionStore.ensureSessionWorkflowPath(
                task.job,
                activeWorkflow.path,
                activeWorkflow.instanceId
              )
            }
          }
          if (
            task.node_outputs &&
            executionStore.runningJobIds.includes(task.job)
          )
            api.dispatchCustomEvent('execution_success', {
              prompt_id: task.job,
              timestamp: Date.now()
            })
        }
        if (task.job && !queued.has(task.id) && taskGraphs.has(task.id)) {
          const nodes = [
            ...(taskGraphs.get(task.id)?.nodes.values() ?? [])
          ].filter((node) => node.graph?.getNodeById(node.id) === node)
          executeWidgetsCallback(nodes, 'afterQueued', {
            isPartialExecution: false
          })
          for (const node of nodes)
            applyPromotedWidgetControl(node, 'afterQueued')
          queued.add(task.id)
        }
        for (const node of taskGraphs.get(task.id)?.nodes.values() ?? []) {
          if (node.graph?.getNodeById(node.id) !== node) continue
          const widget = node.widgets?.find(
            (w) => w.name === OUTPUT_STATE_WIDGET
          )
          if (widget)
            widget.value = t(
              task.status === 'complete' && task.outputs.length === 0
                ? 'nexus.task_generated'
                : `nexus.task_${task.status}`
            )
          node.setDirtyCanvas(true, true)
        }
        if (
          (needsAttention(task) ||
            (task.status === 'failed' && taskGraphs.has(task.id))) &&
          notifiedStates.get(task.id) !== task.status
        ) {
          notifiedStates.set(task.id, task.status)
          toast.warning(t(`nexus.task_${task.status}`), {
            description: task.message || undefined,
            action: {
              label: t('nexus.taskDetails'),
              onClick: () => {
                if (status.value?.tasks.some((item) => item.id === task.id))
                  outputTaskRequest.value = task.id
              }
            }
          })
        }
        if (!task.preview_cleared && (task.node_outputs || task.files.length)) {
          const targets =
            !task.local_import && (!task.workflow || task.workflow === workflow)
              ? task.workflow === workflow
                ? restoredNodes
                : taskGraphs.get(task.id)?.nodes
              : undefined
          const fileNodes = new Set(task.files.map((file) => file.node))
          const previewNodes = new Map(
            [...(targets ?? [])].filter(
              ([id, node]) =>
                (node.type !== 'ImageCompare' ||
                  task === currentWorkflowTask.value) &&
                !claimedPreviews.has(id) &&
                (task.node_outputs?.[id] || fileNodes.has(id))
            )
          )
          for (const id of previewNodes.keys()) claimedPreviews.add(id)
          if (previewNodes.size) batches.push({ task, nodes: previewNodes })
        }
        if (task.status === 'failed') taskGraphs.delete(task.id)
      }
      previewPlan = {
        batches,
        isCurrent: () =>
          !disposed &&
          activeWorkflow === useWorkflowStore().activeWorkflow &&
          previewRequest === outputPreviewRequest.value &&
          previewSession === resourceSessionKey() &&
          previewAccount === outputIdentity.value &&
          previewTask?.id === currentWorkflowTask.value?.id &&
          previewTask?.preview_cleared ===
            currentWorkflowTask.value?.preview_cleared
      }
      void restorePreviews()
      if (status.value.placementPending) resume()
      else if (!outputRunning.value && status.value.connection !== 'connecting')
        pause()
      const mode = document.getElementById('nexus-mode')
      if (mode)
        mode.textContent = t(
          outputConnected.value ? 'nexus.cloudConnected' : 'nexus.notConnected'
        )
      return true
    } catch (error) {
      if (!received) outputConnected.value = false
      reportError(error, {
        surface: 'assets',
        errorType: 'error_loading_resource'
      })
      toast.error(t('nexus.outputError'), {
        description: error instanceof Error ? error.message : String(error)
      })
      return received
    }
  }

  watch(
    () => [resourceSessionKey(), outputConnected.value],
    async () => {
      const active = status.value?.tasks.find(
        (task) => task.active && task.client_id
      )
      api.initialClientId = active?.client_id ?? crypto.randomUUID()
      await api.resetSocket()
      await refreshCloudFeatures({ refresh: true })
    }
  )

  async function refresh() {
    if (polling.value || busy.value) return
    polling.value = true
    const ok = await control('status')
    if (!ok) pause()
    polling.value = false
  }
  const refreshInterval = computed(() =>
    status.value?.connection === 'connecting' ? 500 : 2000
  )
  const { pause, resume } = useIntervalFn(refresh, refreshInterval, {
    immediate: false
  })

  async function connect(
    connection:
      | { account: true; automatic?: boolean }
      | { key: string }
      | { disconnect: true }
  ) {
    busy.value = true
    try {
      const result = await runBridgeOperation(() =>
        window
          .acquireNexusWebUI()
          .action.call('plugin.nexus_comfy.output_connect', connection)
      )
      const failure = z.object({ error: z.string() }).safeParse(result)
      if (failure.success) toast.error(failure.data.error)
      else await control('status')
    } catch (error) {
      toast.error(t('nexus.outputError'), { description: String(error) })
    } finally {
      busy.value = false
      resume()
    }
  }

  watch(
    () => [
      desktopHostUser.value?.id,
      desktopHostUser.value?.workspaceId,
      nexusCanRun.value
    ],
    synchronizeAccount
  )

  async function synchronizeAccount() {
    if (!(await control('status'))) return
    if (
      outputAuthMode.value !== 'api' &&
      desktopHostUser.value &&
      nexusCanRun.value &&
      status.value?.connection !== 'connecting' &&
      !outputConnected.value
    )
      await connect({ account: true, automatic: true })
    resume()
  }

  watch(
    outputIdentity,
    () => {
      outputTaskRequest.value = null
      notifiedStates.clear()
      taskGraphs.clear()
      displayed.clear()
      queued.clear()
      previews.clear()
      previewErrors.clear()
    },
    { flush: 'sync' }
  )

  async function convert(
    options: { includeWorkflow?: boolean } = {},
    definitions = status.value?.connection === 'connected'
      ? status.value.definitions
      : offlineSavers
  ) {
    const graph = await app.graphToPrompt()
    return convertBlenderOutputs(
      graph.workflow,
      graph.output,
      definitions,
      options
    )
  }

  async function exportCompatible() {
    if (busy.value) return
    busy.value = true
    try {
      const result = await convert()
      if (!result.ok) {
        toast.error(t(`nexus.${result.reason}`))
        return
      }
      downloadBlob(
        'Blender-Comfy.json',
        new Blob([JSON.stringify(result.workflow, null, 2)], {
          type: 'application/json'
        })
      )
    } catch (error) {
      toast.error(t('nexus.outputError'), { description: String(error) })
    } finally {
      busy.value = false
    }
  }

  function currentNodes() {
    const nodes = new Map<string, LGraphNode>()
    const collect = (graph: LGraph, prefix = '') => {
      for (const node of graph.nodes) {
        const id = `${prefix}${node.id}`
        nodes.set(id, node)
        if (node.isSubgraphNode()) collect(node.subgraph, `${id}:`)
      }
    }
    collect(app.rootGraph)
    return nodes
  }

  async function submitWorkflow() {
    if (busy.value || outputRunning.value) return
    busy.value = true
    try {
      if (!outputConnected.value) {
        toast.error(t('nexus.notConnected'))
        return
      }
      const account = outputIdentity.value
      const session = resourceSessionKey()
      const context = inputEpoch.value
      const graph = app.rootGraph
      const activeWorkflow = useWorkflowStore().activeWorkflow
      if (!activeWorkflow?.path) {
        toast.error(t('nexus.noActiveWorkflow'))
        return
      }
      const workflow = activeWorkflow.path
      if (hasPendingNexusInputs()) {
        toast.warning(t('nexus.pendingInputs'))
        return
      }
      const nodes = currentNodes()
      if ([...nodes.values()].some((node) => node.isUploading)) {
        toast.warning(t('nexus.pendingInputs'))
        return
      }
      const serialized = graph.serialize()
      const beforePreflight = graph._version
      const preflight = await prepareCloudTemplate(
        serialized,
        new AbortController().signal
      )
      if (!preflight.ok) {
        toast.error(preflight.message)
        return
      }
      const sameTarget = () =>
        account === outputIdentity.value &&
        session === resourceSessionKey() &&
        context === inputEpoch.value &&
        activeWorkflow === useWorkflowStore().activeWorkflow &&
        graph === app.rootGraph &&
        !hasPendingNexusInputs() &&
        ![...nodes.values()].some((node) => node.isUploading)
      if (!sameTarget() || graph._version !== beforePreflight) {
        toast.error(t('nexus.outputSelectionChanged'))
        return
      }
      if (
        outputAuthMode.value === 'account' &&
        !(await ensureNexusExecutionSocket())
      ) {
        toast.error(t('nexus.executionConnectionFailed'))
        return
      }
      if (!sameTarget() || graph._version !== beforePreflight) {
        toast.error(t('nexus.outputSelectionChanged'))
        return
      }
      for (const node of nodes.values()) {
        for (const widget of node.widgets ?? [])
          widget.beforeQueued?.({ isPartialExecution: false })
        applyPromotedWidgetControl(node, 'beforeQueued')
      }
      const conversion = convert({ includeWorkflow: false })
      const version = graph._version
      const isCurrent = () => sameTarget() && graph._version === version
      const result = await conversion
      if (!result.ok) {
        toast.error(t(`nexus.${result.reason}`))
        return
      }
      if (!isCurrent()) {
        toast.error(t('nexus.outputSelectionChanged'))
        return
      }
      const requestId = crypto.randomUUID().replaceAll('-', '')
      taskGraphs.set(requestId, {
        nodes,
        workflow: activeWorkflow,
        prompt: result.prompt
      })
      const started = await control(
        'start',
        {
          account,
          prompt: result.prompt,
          outputs: [],
          workflow,
          sources: resultSources(result.workflow, result.prompt),
          requestId,
          ...(outputAuthMode.value === 'account'
            ? { clientId: api.clientId }
            : {})
        },
        isCurrent
      )
      if (!started) taskGraphs.delete(requestId)
    } catch (error) {
      toast.error(t('nexus.outputError'), { description: String(error) })
    } finally {
      busy.value = false
      void refreshCloudFeatures({ refresh: true })
      resume()
    }
  }
  watch(outputImportRequest, async (request) => {
    if (!request || busy.value) return
    const widget = request.node.widgets?.find(
      (item) => item.name === OUTPUT_STATE_WIDGET
    )
    let isCurrent = () => false
    busy.value = true
    try {
      const account = outputIdentity.value
      const workflow = useWorkflowStore().activeWorkflow?.path
      const id = [...currentNodes()].find(
        ([, node]) => node === request.node
      )?.[0]
      const link = request.node.getInputLink(0)?.id
      const graph = app.rootGraph
      const settings = () =>
        JSON.stringify(
          request.node.widgets
            ?.filter(
              (item) =>
                ![OUTPUT_STATE_WIDGET, 'nexus_import_existing'].includes(
                  item.name
                )
            )
            .map((item) => [item.name, item.value])
        )
      const selection = settings()
      if (!workflow || !id) {
        toast.error(t('nexus.noActiveWorkflow'))
        return
      }
      const serialization = app.graphToPrompt()
      const version = graph._version
      isCurrent = () =>
        account === outputIdentity.value &&
        workflow === useWorkflowStore().activeWorkflow?.path &&
        graph === app.rootGraph &&
        graph._version === version &&
        settings() === selection &&
        request.node.getInputLink(0)?.id === link &&
        currentNodes().get(id) === request.node
      const serialized = await serialization
      const result = selectBlenderOutput(
        serialized.workflow,
        serialized.output,
        id
      )
      if (!isCurrent()) {
        toast.error(t('nexus.outputSelectionChanged'))
        return
      }
      if (!result.ok) {
        toast.error(t(`nexus.${result.reason}`))
        return
      }
      if (widget) widget.value = t('nexus.importingExisting')
      const ok = await control(
        'import_existing',
        {
          account,
          workflow,
          source: result.source,
          output: result.output
        },
        isCurrent
      )
      if (!ok) await control('status')
      if (widget && isCurrent())
        widget.value = t(ok ? 'nexus.task_complete' : 'nexus.task_import_error')
      request.node.setDirtyCanvas(true, true)
    } catch (error) {
      if (widget && isCurrent()) widget.value = t('nexus.task_import_error')
      toast.error(t('nexus.outputError'), { description: String(error) })
    } finally {
      if (outputImportRequest.value === request)
        outputImportRequest.value = null
      busy.value = false
    }
  })
  const run = () => runNexusWorkflow()
  watch(
    [outputFollowRequest, outputConnected],
    async ([request, connected]) => {
      if (!request || !connected) return
      const account = outputIdentity.value
      if (request.account !== account) {
        if (outputFollowRequest.value === request)
          outputFollowRequest.value = null
        return
      }
      const received = await control(
        'follow',
        { ...request, account },
        () => account === outputIdentity.value
      )
      if (received && outputFollowRequest.value === request)
        outputFollowRequest.value = null
      resume()
    }
  )
  watch(outputRunRequest, run)
  async function cancelActive() {
    const task = nativeActiveTasks.value.find(
      (item) => item.job && ['submitting', 'generating'].includes(item.status)
    )
    if (task) await taskAction('cancel', task.id)
  }
  const releaseExecution = registerNexusExecution({
    run: submitWorkflow,
    cancel: cancelActive,
    refresh
  })
  onScopeDispose(releaseExecution)
  watch(outputCancelRequest, () => cancelNexusWorkflow())
  watch(outputRunning, (running, previous) => {
    if (previous && !running) void refreshCloudFeatures({ refresh: true })
  })
  watch(outputPreviewRequest, async (_value, _previous, onCleanup) => {
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    await pendingControl
    if (controller.signal.aborted) return
    displayed.clear()
    await control('status')
  })

  function needsAttention(task: z.infer<typeof replySchema>['tasks'][number]) {
    return (
      !task.active &&
      [
        'submitting',
        'uncertain',
        'generating',
        'downloading',
        'ready',
        'receive_error',
        'import_error',
        'download_confirmation'
      ].includes(task.status)
    )
  }

  const attentionTasks = computed(
    () => status.value?.tasks.filter(needsAttention) ?? []
  )

  async function taskAction(command: string, id: string, job = '') {
    if (busy.value) return false
    const account = outputIdentity.value
    busy.value = true
    try {
      return await control(
        command,
        { id, job: job.trim() },
        () => account === outputIdentity.value
      )
    } finally {
      busy.value = false
      resume()
    }
  }

  void synchronizeAccount()

  return {
    status,
    currentWorkflowTask,
    busy,
    attentionTasks,
    connect,
    refresh,
    taskAction,
    exportCompatible,
    currentNodes
  }
})
