import { z } from 'zod'

import { reportError } from '@/platform/telemetry/reportError'

import {
  createReadQueue,
  resourceRefSchema,
  runBridgeOperation
} from './bridge'

const documents = createReadQueue(2)
const previews = createReadQueue(2)

const downloadState = z.object({
  ready: z.boolean().optional(),
  ref: resourceRefSchema.optional(),
  error: z.string().optional()
})

export async function fetchTemplate(
  path: string,
  signal?: AbortSignal,
  options: { force?: boolean } = {}
): Promise<Response> {
  const queue =
    path.endsWith('.json') && !path.endsWith('/index_logo.json')
      ? documents
      : previews
  return queue(() => readTemplate(path, signal, options), signal)
}

async function readTemplate(
  path: string,
  signal?: AbortSignal,
  options: { force?: boolean } = {}
): Promise<Response> {
  const name = path.replace(/^\/templates\//, '')
  const lease = crypto.randomUUID()
  const bridge = window.acquireNexusWebUI()
  let pollDelay = 250
  try {
    for (;;) {
      signal?.throwIfAborted()
      const state = downloadState.parse(
        await runBridgeOperation(() => {
          signal?.throwIfAborted()
          return bridge.action.call('plugin.nexus_comfy.template', {
            name,
            lease,
            force: options.force ?? false
          })
        })
      )
      if (state.error) return new Response(state.error, { status: 503 })
      if (state.ready && state.ref) {
        const ref = state.ref
        const { url } = await runBridgeOperation(() => {
          signal?.throwIfAborted()
          return bridge.resource.url(ref)
        })
        const response = await fetch(url, {
          cache: 'no-store',
          credentials: 'omit',
          signal
        })
        if (!response.ok) return response
        const data = await response.blob()
        signal?.throwIfAborted()
        return new Response(data, {
          headers: { 'Content-Type': state.ref.mime }
        })
      }
      await new Promise((resolve) => setTimeout(resolve, pollDelay))
      pollDelay = Math.min(pollDelay * 2, 1000)
    }
  } finally {
    try {
      await runBridgeOperation(() =>
        bridge.action.call('plugin.nexus_comfy.template', {
          lease,
          release: true
        })
      )
    } catch (error) {
      if (!signal?.aborted)
        reportError(error, {
          errorType: 'error_releasing_template',
          surface: 'assets'
        })
    }
  }
}
