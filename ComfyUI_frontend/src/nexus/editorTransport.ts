import { z } from 'zod'

import { t } from '@/i18n'
import { api } from '@/scripts/api'
import type { WorkflowTemplates } from '@/platform/workflow/templates/types/template'

import { runBridgeOperation, storageRequest } from './bridge'
import {
  agentEventsUrl,
  agentFeatures,
  agentRequest,
  agentRoute
} from './agentTransport'
import { fetchTemplate } from './templateTransport'
import { OUTPUT_NODE, outputDefinition } from './outputWorkflow'
import { editorNodeDefinitions, loadNodeCatalog } from './nodeCatalog'
import { clearCloudMedia, cloudResourceRequest } from './resourceTransport'
import {
  cloudErrorResponse,
  cloudWriteRequest,
  responseMessage,
  resourceSessionKey
} from './cloudSession'
import { useToast } from '@/components/ui/toast/toastStore'
import { reportError } from '@/platform/telemetry/reportError'
import {
  outputAuthMode,
  outputConnected,
  outputIdentity
} from './outputSession'

const jobErrors = new Map<string, number>()

const defaults: Record<string, unknown> = {
  'Comfy.Locale': 'zh',
  'Comfy.TutorialCompleted': true,
  'Comfy.PartnerNodesEducation.Dismissed': true,
  'Comfy.Workflow.Persist': true
}

function response(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' }
  })
}

export async function editorRequest(
  route: string,
  options?: Parameters<typeof api.fetchApi>[1]
): Promise<Response> {
  const url = new URL(route, 'https://nexus-comfy.invalid')
  const path = url.pathname.replace(/^\/api\//, '/')
  const method = (options?.method ?? 'GET').toUpperCase()
  if (url.origin !== 'https://nexus-comfy.invalid' || url.hash)
    return cloudErrorResponse(t('nexus.cloudOperationUnavailable'), 400)
  if (agentRoute(path, method)) return agentRequest(path + url.search, options)

  if (method === 'GET' && path === '/object_info') {
    const catalog = await loadNodeCatalog()
    if (catalog.ok) return response(editorNodeDefinitions(catalog.catalog))
    const fetched = await fetch(
      new URL('nexus/node-defs.json', document.baseURI)
    )
    if (!fetched.ok) return fetched
    const definitions: unknown = await fetched.json()
    return response({
      ...z.record(z.string(), z.unknown()).parse(definitions),
      [OUTPUT_NODE]: outputDefinition
    })
  }
  if (
    method === 'GET' &&
    (path === '/features' ||
      path === '/assets' ||
      path.startsWith('/assets/') ||
      path === '/experiment/models' ||
      path.startsWith('/experiment/models/') ||
      path === '/jobs' ||
      path.startsWith('/jobs/') ||
      path === '/queue' ||
      path === '/history' ||
      path === '/global_subgraphs' ||
      path.startsWith('/global_subgraphs/') ||
      path === '/files/mask-layers' ||
      path === '/tags' ||
      path === '/user' ||
      path === '/billing/balance' ||
      path === '/view')
  ) {
    const result = await cloudResourceRequest(
      '/api' + path + url.search,
      options?.signal ?? undefined,
      options?.cache === 'reload' ? { refresh: true } : undefined
    )
    if (path === '/jobs' || path.startsWith('/jobs/')) {
      const key =
        resourceSessionKey() + path + (url.searchParams.get('status') ?? '')
      if (result.ok) jobErrors.delete(key)
      else if (jobErrors.get(key) !== result.status) {
        if (jobErrors.size >= 16) jobErrors.clear()
        jobErrors.set(key, result.status)
        useToast().error(await responseMessage(result))
      }
    }
    return result
  }
  if (
    method !== 'GET' &&
    (path === '/upload/image' ||
      path === '/upload/mask' ||
      path === '/assets' ||
      path === '/jobs/cancel' ||
      /^\/assets\/[\w-]+(?:\/tags)?$/.test(path) ||
      /^\/jobs\/[\w-]+\/cancel$/.test(path) ||
      path === '/queue')
  ) {
    const result = await cloudWriteRequest('/api' + path + url.search, {
      ...options,
      method
    })
    if (result.ok && (path.startsWith('/upload/') || path === '/assets')) {
      clearCloudMedia()
      void import('@/platform/assets/composables/useAssetsQuery')
        .then(({ invalidateAll }) => invalidateAll())
        .catch((error) =>
          reportError(error, {
            surface: 'assets',
            errorType: 'error_loading_resource'
          })
        )
    }
    return result
  }
  if (method === 'GET' && path === '/i18n') return response({})
  if (method === 'GET' && path === '/users')
    return response({ storage: 'server' })
  if (method === 'GET' && (path === '/extensions' || path === '/embeddings'))
    return response([])
  if (method === 'GET' && path === '/workflow_templates') return response({})

  if (
    path === '/settings' ||
    path.startsWith('/settings/') ||
    path === '/userdata' ||
    path.startsWith('/userdata/')
  ) {
    const result = await storageRequest(
      path + url.search,
      method,
      options?.body === undefined
        ? undefined
        : await new Response(options.body).text()
    )
    if (!result.ok || method !== 'GET' || !path.startsWith('/settings'))
      return result
    const value: unknown = await result.json()
    if (path === '/settings')
      return response({
        ...defaults,
        ...z.record(z.string(), z.unknown()).parse(value)
      })
    const id = decodeURIComponent(path.slice('/settings/'.length))
    return response(value ?? defaults[id] ?? null)
  }

  return response({ error: t('nexus.cloudOperationUnavailable') }, 501)
}

export function installEditorTransport(): void {
  api.api_base = ''
  api.initialClientId ??= crypto.randomUUID()
  const empty = new URL('nexus/features.json', document.baseURI).href
  const apiURL = api.apiURL.bind(api)
  const fileURL = api.fileURL.bind(api)
  api.apiURL = (path) =>
    path === '/agent/events'
      ? agentEventsUrl()
      : path === '/features' || path === '/i18n'
        ? empty
        : apiURL(path)
  api.fileURL = (path) =>
    path.startsWith('/templates/')
      ? `https://cloud.comfy.org${path}`
      : fileURL(path)
  api.fetchApi = editorRequest
  api.getSettings = async () => {
    const result = await editorRequest('/settings')
    if (!result.ok)
      return Promise.reject(
        new DOMException(await responseMessage(result), 'NetworkError')
      )
    return result.json()
  }
  api.socketTransport = {
    deferNodeOutputs: true,
    features: agentFeatures,
    async url(clientId) {
      if (!outputConnected.value || outputAuthMode.value === 'api') return null
      const account = outputIdentity.value
      const session = resourceSessionKey()
      try {
        const result = z
          .object({ url: z.string(), account: z.string() })
          .safeParse(
            await runBridgeOperation(() =>
              window
                .acquireNexusWebUI()
                .action.call('plugin.nexus_comfy.execution_socket', {
                  clientId,
                  account
                })
            )
          )
        if (
          !result.success ||
          result.data.account !== account ||
          session !== resourceSessionKey()
        )
          return null
        const url = new URL(result.data.url)
        return url.origin === 'wss://cloud.comfy.org' && url.pathname === '/ws'
          ? url.href
          : null
      } catch {
        return null
      }
    }
  }
  api.getCoreWorkflowTemplates = async (
    locale?: string
  ): Promise<WorkflowTemplates[]> => {
    const name =
      locale && locale !== 'en' ? `index.${locale}.json` : 'index.json'
    return (await fetchTemplate(`/templates/${name}`)).json()
  }
}
