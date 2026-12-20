import { ref, watch } from 'vue'
import { z } from 'zod'

import { t } from '@/i18n'
import {
  desktopHostUser,
  requestDesktopHostSignIn
} from '@/platform/auth/desktopHost/desktopHostSession'
import type { LGraphNode } from '@/lib/litegraph/src/LGraphNode'
import { useChainCallback } from '@/composables/functional/useChainCallback'

import { resourceRefSchema, runBridgeOperation } from './bridge'
import {
  outputAuthMode,
  outputConnected,
  outputIdentity
} from './outputSession'

const sessionSchema = z.object({
  account: z.string(),
  revision: z.string(),
  apiKey: z.boolean(),
  fileWrite: z.boolean(),
  assetWrite: z.boolean(),
  agentAuthorized: z.boolean().optional()
})
const operationSchema = z.object({
  pending: z.boolean().optional(),
  notStarted: z.boolean().optional(),
  status: z.number().int().min(200).max(599).optional(),
  session: z.string().optional(),
  ref: resourceRefSchema.optional(),
  data: z.unknown().optional(),
  empty: z.boolean().optional()
})
export const cloudCapabilities = ref<z.infer<typeof sessionSchema> | null>(null)
export const pendingCloudWrites = ref(0)
export const pendingInputReads = ref(0)
export const inputEpoch = ref(0)
const inputRevisions = new WeakMap<LGraphNode, { revision: number }>()
const epoch = ref(0)
const queues = {
  files: { pending: 0, tail: Promise.resolve() },
  jobs: { pending: 0, tail: Promise.resolve() },
  agent: { pending: 0, tail: Promise.resolve() }
}

export function nexusInputStamp(node: LGraphNode): string {
  let state = inputRevisions.get(node)
  if (!state) {
    state = { revision: 0 }
    inputRevisions.set(node, state)
    const target = state
    node.onWidgetChanged = useChainCallback(node.onWidgetChanged, () => {
      target.revision++
    })
    node.onRemoved = useChainCallback(node.onRemoved, () => {
      target.revision++
    })
  }
  return `${inputEpoch.value}:${state.revision}`
}

export function resourceAccountKey(): string | undefined {
  if (outputAuthMode.value === 'api')
    return outputConnected.value && outputIdentity.value
      ? outputIdentity.value
      : undefined
  const user = desktopHostUser.value
  return user ? JSON.stringify([user.id, user.workspaceId ?? '']) : undefined
}

function identityKey(): string {
  return JSON.stringify([
    resourceAccountKey() ?? null,
    outputAuthMode.value === 'api' ? 'api' : 'account'
  ])
}

export function resourceSessionKey(): string {
  return JSON.stringify([identityKey(), epoch.value])
}

watch(
  identityKey,
  () => {
    epoch.value++
    cloudCapabilities.value = null
  },
  { flush: 'sync' }
)

export function cloudErrorResponse(message: string, status = 503): Response {
  return new Response(JSON.stringify({ error: message }), {
    status,
    headers: { 'Content-Type': 'application/json' }
  })
}

export async function refreshCloudSession(): Promise<boolean> {
  const session = resourceSessionKey()
  try {
    const value = await runBridgeOperation(() =>
      window.acquireNexusWebUI().action.call('plugin.nexus_comfy.cloud_session')
    )
    const parsed = sessionSchema.safeParse(value)
    if (session !== resourceSessionKey() || !parsed.success) return false
    cloudCapabilities.value = parsed.data
    return true
  } catch {
    return false
  }
}

async function performWrite(
  route: string,
  options: RequestInit
): Promise<Response> {
  const session = resourceSessionKey()
  const input = inputEpoch.value
  const bridge = window.acquireNexusWebUI()
  if (!(await refreshCloudSession()))
    return cloudErrorResponse(t('nexus.writeIdentityUnavailable'), 401)
  let capability = cloudCapabilities.value
  if (!capability || session !== resourceSessionKey())
    return cloudErrorResponse(t('nexus.nodeAccountChanged'), 409)
  const requestId = crypto.randomUUID()
  const params: Record<string, unknown> = {
    requestId,
    route,
    method: options.method ?? 'POST'
  }
  let resource: Blob | Uint8Array
  let mime: string
  let requiredWrite: 'fileWrite' | 'assetWrite' | 'agentAuthorized' | undefined
  if (options.body instanceof FormData) {
    const fields: Record<string, string> = {}
    let file: File | undefined
    for (const [key, value] of options.body.entries()) {
      if (value instanceof File && (key === 'image' || key === 'file') && !file)
        file = value
      else if (typeof value === 'string') fields[key] = value
      else return cloudErrorResponse(t('nexus.uploadFieldsInvalid'), 400)
    }
    if (!file) return cloudErrorResponse(t('nexus.uploadFileMissing'), 400)
    const image = /\.(png|jpe?g|gif|webp|hdr|exr|tiff?)$/i.test(file.name)
    requiredWrite =
      route.startsWith('/api/upload/') && image ? 'fileWrite' : 'assetWrite'
    if (file.size > 64 * 1024 * 1024 || file.size === 0)
      return cloudErrorResponse(t('nexus.uploadSizeLimit'), 413)
    resource = file
    mime = file.type || 'application/octet-stream'
    Object.assign(params, { kind: 'file', name: file.name, mime, fields })
  } else {
    if (
      route.startsWith('/api/agent/') ||
      route === '/api/global-settings' ||
      route === '/api/workflows'
    )
      requiredWrite = 'agentAuthorized'
    if (route.startsWith('/api/assets/')) requiredWrite = 'assetWrite'
    const text = typeof options.body === 'string' ? options.body : 'null'
    resource = new TextEncoder().encode(text)
    if (resource.byteLength > 1024 * 1024)
      return cloudErrorResponse(t('nexus.uploadFieldsInvalid'), 413)
    mime = 'application/json'
    params.kind = 'json'
  }
  options.signal?.throwIfAborted()
  if (requiredWrite && !capability[requiredWrite]) {
    if (capability.apiKey || outputAuthMode.value === 'api')
      return cloudErrorResponse(t('nexus.writePermissionRequired'), 403)
    if (!(await requestDesktopHostSignIn()))
      return cloudErrorResponse(t('nexus.writePermissionRequired'), 403)
    options.signal?.throwIfAborted()
    if (session !== resourceSessionKey())
      return cloudErrorResponse(t('nexus.nodeAccountChanged'), 409)
    if (!(await refreshCloudSession()))
      return cloudErrorResponse(t('nexus.writeIdentityUnavailable'), 401)
    capability = cloudCapabilities.value
    if (!capability || !capability[requiredWrite])
      return cloudErrorResponse(t('nexus.writePermissionRequired'), 403)
  }
  const revision = capability.revision
  params.session = revision
  let value: unknown
  try {
    try {
      value = await runBridgeOperation(async () => {
        options.signal?.throwIfAborted()
        if (session !== resourceSessionKey())
          return {
            status: 409,
            data: { error: t('nexus.writeIdentityChanged') }
          }
        if (route.startsWith('/api/upload/') && input !== inputEpoch.value)
          return {
            status: 409,
            data: { error: t('nexus.editTargetChanged') }
          }
        return bridge.action.callWithResource(
          'plugin.nexus_comfy.cloud_operation',
          {
            resource,
            mime,
            params
          }
        )
      })
    } catch {
      options.signal?.throwIfAborted()
      if (session !== resourceSessionKey())
        return cloudErrorResponse(t('nexus.writeIdentityChanged'), 409)
      value = await runBridgeOperation(() =>
        bridge.action.call('plugin.nexus_comfy.cloud_operation', {
          command: 'status',
          requestId,
          session: revision
        })
      )
    }
    const deadline = Date.now() + 180_000
    for (;;) {
      options.signal?.throwIfAborted()
      if (session !== resourceSessionKey())
        return cloudErrorResponse(t('nexus.writeIdentityChanged'), 409)
      const parsed = operationSchema.safeParse(value)
      if (!parsed.success)
        return cloudErrorResponse(t('nexus.writeReplyInvalid'), 502)
      const reply = parsed.data
      if (reply.notStarted)
        return cloudErrorResponse(t('nexus.writeIdentityUnavailable'), 409)
      if (!reply.pending) {
        if (!reply.status)
          return cloudErrorResponse(t('nexus.writeReplyInvalid'), 502)
        if (reply.status === 204) return new Response(null, { status: 204 })
        const bytes = reply.ref
          ? await runBridgeOperation(() =>
              bridge.resource.arrayBuffer(reply.ref!)
            )
          : new TextEncoder().encode(
              JSON.stringify(
                reply.data ?? { error: t('nexus.writeReplyInvalid') }
              )
            )
        if (session !== resourceSessionKey())
          return cloudErrorResponse(t('nexus.writeIdentityChanged'), 409)
        return new Response(bytes, {
          status: reply.status,
          headers: { 'Content-Type': 'application/json' }
        })
      }
      if (Date.now() > deadline)
        return cloudErrorResponse(t('nexus.writeUncertain'), 504)
      await new Promise((resolve) => setTimeout(resolve, 300))
      value = await runBridgeOperation(() =>
        bridge.action.call('plugin.nexus_comfy.cloud_operation', {
          command: 'status',
          requestId,
          session: revision
        })
      )
    }
  } catch (error) {
    options.signal?.throwIfAborted()
    return cloudErrorResponse(
      error instanceof Error
        ? `${t('nexus.writeUncertain')} ${error.message}`
        : t('nexus.writeUncertain'),
      502
    )
  }
}

export function cloudWriteRequest(
  route: string,
  options: RequestInit
): Promise<Response> {
  const queue =
    route.startsWith('/api/agent/') ||
    route === '/api/global-settings' ||
    route === '/api/workflows'
      ? queues.agent
      : route === '/api/queue' || route.startsWith('/api/jobs/')
        ? queues.jobs
        : queues.files
  if (queue.pending >= 8)
    return Promise.resolve(
      cloudErrorResponse(t('g.uploadAlreadyInProgress'), 429)
    )
  const input = inputEpoch.value
  const session = resourceSessionKey()
  queue.pending++
  pendingCloudWrites.value++
  const result = queue.tail.then(() => {
    if (session !== resourceSessionKey())
      return cloudErrorResponse(t('nexus.writeIdentityChanged'), 409)
    if (route.startsWith('/api/upload/') && input !== inputEpoch.value)
      return cloudErrorResponse(t('nexus.editTargetChanged'), 409)
    return performWrite(route, options)
  })
  queue.tail = result.then(
    () => undefined,
    () => undefined
  )
  return result.finally(() => {
    queue.pending--
    pendingCloudWrites.value--
  })
}

export async function responseMessage(response: Response): Promise<string> {
  const text = await response
    .clone()
    .text()
    .catch(() => '')
  try {
    const parsed = z
      .object({
        message: z.string().optional(),
        error: z
          .union([z.string(), z.object({ message: z.string().optional() })])
          .optional()
      })
      .safeParse(JSON.parse(text))
    if (parsed.success)
      return (
        parsed.data.message ||
        (typeof parsed.data.error === 'string'
          ? parsed.data.error
          : parsed.data.error?.message) ||
        `HTTP ${response.status}`
      )
  } catch {
    return text.slice(0, 500) || `HTTP ${response.status}`
  }
  return `HTTP ${response.status}`
}
