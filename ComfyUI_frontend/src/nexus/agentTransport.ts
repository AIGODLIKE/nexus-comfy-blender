import { toRaw } from 'vue'
import {
  zCreateWorkflowRequest,
  zWorkflowResponse
} from '@comfyorg/ingest-types/zod'
import type { ComfyWorkflow } from '@/platform/workflow/management/stores/comfyWorkflow'
import { useWorkflowStore } from '@/platform/workflow/management/stores/workflowStore'
import { t } from '@/i18n'
import type { api } from '@/scripts/api'
import { notifyAuthCredential } from '@/platform/auth/authCredential'

import {
  cloudCapabilities,
  cloudWriteRequest,
  resourceSessionKey,
  responseMessage
} from './cloudSession'
import { cloudResourceRequest } from './resourceTransport'

const CLOUD = 'https://cloud.comfy.org'

export function agentRoute(path: string, method: string): boolean {
  if (method === 'GET')
    return (
      /^\/agent\/(?:identity|run-mode|threads(?:\/[\w-]+\/messages)?)$/.test(
        path
      ) ||
      /^\/workflows(?:\/[\w-]+)?$/.test(path) ||
      /^\/global-settings\/[\w.-]+$/.test(path) ||
      [
        '/workspaces',
        '/workspaces/current',
        '/billing/status',
        '/billing/capabilities',
        '/billing/balance'
      ].includes(path)
    )
  if (method === 'PUT') return path === '/agent/run-mode'
  return (
    method === 'POST' &&
    (path === '/global-settings' ||
      path === '/workflows' ||
      path === '/agent/threads' ||
      /^\/agent\/threads\/[\w-]+\/(?:messages(?:\/[\w-]+\/cancel)?|asks\/[\w-]+\/answer)$/.test(
        path
      ))
  )
}

export function agentFeatures(
  features: Record<string, unknown>
): Record<string, unknown> {
  return {
    ...features,
    model_upload_button_enabled: false,
    agent:
      cloudCapabilities.value?.agentAuthorized === true
        ? features.agent
        : undefined
  }
}

export function agentEventsUrl(): string {
  return CLOUD + '/api/agent/events'
}

export async function agentRequest(
  route: string,
  options: Parameters<typeof api.fetchApi>[1]
): Promise<Response> {
  const method = (options?.method ?? 'GET').toUpperCase()
  const capability = cloudCapabilities.value
  options?.onAuthHeader?.(!!capability)
  options?.onAuthScheme?.(capability ? 'cloud-auth-header' : 'none')
  notifyAuthCredential(
    options?.onAuthCredential,
    capability ? (capability.apiKey ? 'api-key' : 'bearer') : 'none'
  )
  return method === 'GET'
    ? cloudResourceRequest('/api' + route, options?.signal ?? undefined, {
        refresh: true
      })
    : cloudWriteRequest('/api' + route, { ...options, method })
}

export type NexusAgentWorkflowResult =
  | { ok: true; id: string }
  | { ok: false; message: string }

export async function createNexusAgentWorkflow(
  workflow: ComfyWorkflow
): Promise<NexusAgentWorkflowResult> {
  const session = resourceSessionKey()
  try {
    if (toRaw(useWorkflowStore().activeWorkflow) === toRaw(workflow))
      workflow.changeTracker?.prepareForSave()
    const body = zCreateWorkflowRequest.safeParse({
      name: workflow.filename,
      default_view: workflow.initialMode === 'app' ? 'app' : 'workflow',
      workflow_json: workflow.activeState
    })
    if (!body.success)
      return { ok: false, message: t('nexus.nodeReplyInvalid') }
    const response = await cloudWriteRequest('/api/workflows', {
      method: 'POST',
      body: JSON.stringify(body.data)
    })
    if (!response.ok)
      return { ok: false, message: await responseMessage(response) }
    const created = zWorkflowResponse.safeParse(await response.json())
    if (session !== resourceSessionKey())
      return { ok: false, message: t('nexus.nodeAccountChanged') }
    return created.success
      ? { ok: true, id: created.data.id }
      : { ok: false, message: t('nexus.nodeReplyInvalid') }
  } catch (error) {
    return {
      ok: false,
      message: error instanceof Error ? error.message : String(error)
    }
  }
}
