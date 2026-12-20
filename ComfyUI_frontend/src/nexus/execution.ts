import { t } from '@/i18n'
import { useToast } from '@/components/ui/toast/toastStore'
import { useDialogService } from '@/services/dialogService'
import { api } from '@/scripts/api'
import { z } from 'zod'

import {
  pendingCloudWrites,
  pendingInputReads,
  responseMessage,
  resourceSessionKey
} from './cloudSession'

type Actions = {
  run: () => Promise<void>
  cancel: () => Promise<void>
  refresh: () => Promise<void>
}
let actions: Actions | undefined
let running = false
const editors = new Set<() => boolean>()

export function registerNexusExecution(value: Actions): () => void {
  actions = value
  return () => {
    if (actions === value) actions = undefined
  }
}

export function trackNexusEditor(dirty: () => boolean): () => void {
  editors.add(dirty)
  return () => editors.delete(dirty)
}

export function hasPendingNexusInputs(): boolean {
  return (
    pendingCloudWrites.value > 0 ||
    pendingInputReads.value > 0 ||
    [...editors].some((dirty) => dirty())
  )
}

export async function ensureNexusExecutionSocket(): Promise<boolean> {
  if (
    api.socket &&
    (api.socket.readyState === WebSocket.CLOSING ||
      api.socket.readyState === WebSocket.CLOSED)
  ) {
    await api.reconnectSocket()
  } else {
    await api.init()
  }
  if (api.socket?.readyState === WebSocket.OPEN && api.clientId) return true
  const socket = api.socket
  if (
    !socket ||
    socket.readyState === WebSocket.CLOSING ||
    socket.readyState === WebSocket.CLOSED
  )
    return false
  return new Promise((resolve) => {
    const finish = (ready: boolean) => {
      clearTimeout(timeout)
      api.removeEventListener('status', status)
      socket.removeEventListener('close', closed)
      resolve(ready)
    }
    const status = () => {
      if (
        api.socket === socket &&
        socket.readyState === WebSocket.OPEN &&
        api.clientId
      )
        finish(true)
    }
    const closed = () => finish(false)
    const timeout = setTimeout(() => finish(false), 15_000)
    api.addEventListener('status', status)
    socket.addEventListener('close', closed)
  })
}

export async function runNexusWorkflow(mode = 'normal'): Promise<void> {
  if (mode !== 'normal') {
    useToast().warning(t('nexus.unsupportedRunMode'))
    return
  }
  if (hasPendingNexusInputs()) {
    useToast().warning(t('nexus.pendingInputs'))
    return
  }
  if (!actions || running) return
  running = true
  try {
    await actions.run()
  } finally {
    running = false
  }
}

export async function cancelNexusWorkflow(jobId?: string): Promise<void> {
  if (jobId) {
    const response = await api.fetchApi(
      `/jobs/${encodeURIComponent(jobId)}/cancel`,
      { method: 'POST', body: '{}' }
    )
    if (!response.ok) useToast().error(await responseMessage(response))
    await actions?.refresh()
  } else await actions?.cancel()
}

export async function clearNexusPending(): Promise<void> {
  const session = resourceSessionKey()
  const response = await api.fetchApi('/jobs?status=pending&limit=100&offset=0')
  if (!response.ok) {
    useToast().error(await responseMessage(response))
    return
  }
  const parsed = z
    .object({
      jobs: z.array(z.object({ id: z.string(), status: z.string() })),
      pagination: z.object({ has_more: z.boolean() })
    })
    .safeParse(await response.json())
  if (!parsed.success || parsed.data.pagination.has_more) {
    useToast().warning(t('nexus.queueIncomplete'))
    return
  }
  const ids = parsed.data.jobs
    .filter((job) => job.status === 'pending')
    .map((job) => job.id)
  if (!ids.length) return
  const confirmed = await useDialogService().confirm({
    title: t('nexus.clearQueueTitle'),
    message: t('nexus.clearQueueMessage'),
    itemList: ids,
    key: 'nexus-clear-pending'
  })
  if (!confirmed || session !== resourceSessionKey()) return
  const result = await api.fetchApi('/queue', {
    method: 'POST',
    body: JSON.stringify({ delete: ids })
  })
  if (!result.ok) useToast().error(await responseMessage(result))
  await actions?.refresh()
}

export async function canCloseNexusInputs(): Promise<boolean> {
  if (!hasPendingNexusInputs()) return true
  return (
    (await useDialogService().confirm({
      title: t('nexus.closePendingTitle'),
      message: t('nexus.closePendingMessage'),
      key: 'nexus-close-inputs'
    })) === true
  )
}
