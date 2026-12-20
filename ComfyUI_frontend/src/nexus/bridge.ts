import { z } from 'zod'

export const resourceRefSchema = z
  .object({
    resourceId: z.string(),
    kind: z.string(),
    mime: z.string(),
    byteLength: z.number(),
    revision: z.number()
  })
  .passthrough()

export type ResourceRef = z.infer<typeof resourceRefSchema>

export interface NexusImportEvent {
  importId: string | null
  traceId: string
  source: string
  placement: { clientPoint: { x: number; y: number } | null }
  files: {
    itemId: string
    name: string
    mime: string
    byteLength: number
    resourceRef: ResourceRef
  }[]
  binaries: { item: { itemId: string }; ref: ResourceRef }[]
  rejected: { name: string; message: string }[]
}

interface NexusBridge {
  ready(): Promise<unknown>
  action: {
    call(name: string, payload?: Record<string, unknown>): Promise<unknown>
    callWithResource(
      name: string,
      input: {
        resource: Uint8Array | Blob
        mime: string
        params?: Record<string, unknown>
      }
    ): Promise<unknown>
  }
  resource: {
    arrayBuffer(ref: ResourceRef): Promise<ArrayBuffer>
    url(ref: ResourceRef): Promise<{ url: string; expiresAtUnix: number }>
    reportImport(
      records: {
        importId: string
        traceId: string
        receipt: 'resource_loaded' | 'failed' | 'released'
        itemIds: string[]
        ok: boolean
      }[]
    ): Promise<unknown>
  }
  resourceIO: {
    onImport(
      listener: (event: NexusImportEvent) => void
    ): Promise<{ release(): Promise<unknown> }>
  }
  event: {
    on(
      name: string,
      handler: (payload: unknown) => void
    ): Promise<{ release(): Promise<unknown> }>
  }
}

declare global {
  interface Window {
    acquireNexusWebUI: () => NexusBridge
    flushNexusStorage?: () => Promise<boolean>
    canCloseNexusInputs?: () => Promise<boolean>
  }
}

const storageReplySchema = z.object({
  status: z.number().int().min(200).max(599),
  body: z.unknown(),
  text: z.boolean()
})

let pendingOperation: Promise<void> = Promise.resolve()

export function createReadQueue(limit: number) {
  let active = 0
  const waiting = new Set<() => void>()
  return async function runRead<T>(
    operation: () => Promise<T>,
    signal?: AbortSignal
  ): Promise<T> {
    signal?.throwIfAborted()
    if (active < limit) active++
    else
      await new Promise<void>((resolve, reject) => {
        const start = () => {
          signal?.removeEventListener('abort', abort)
          resolve()
        }
        const abort = () => {
          waiting.delete(start)
          reject(signal?.reason)
        }
        waiting.add(start)
        signal?.addEventListener('abort', abort, { once: true })
      })
    try {
      signal?.throwIfAborted()
      return await operation()
    } finally {
      const next = waiting.values().next().value
      if (next) {
        waiting.delete(next)
        next()
      } else active--
    }
  }
}

export function runBridgeOperation<T>(operation: () => Promise<T>): Promise<T> {
  const result = pendingOperation.then(async () => {
    try {
      return await operation()
    } catch (error) {
      if (
        !z.object({ code: z.literal('rate_limited') }).safeParse(error).success
      )
        throw error
      await new Promise((resolve) => setTimeout(resolve, 1000))
      return operation()
    }
  })
  pendingOperation = result.then(
    () => undefined,
    () => undefined
  )
  return result
}

export async function storageRequest(
  route: string,
  method = 'GET',
  body?: string
): Promise<Response> {
  try {
    const reply = storageReplySchema.parse(
      await resourceRequest('plugin.nexus_comfy.storage', { route, method, body })
    )
    return new Response(
      reply.status === 204
        ? null
        : reply.text
          ? z.string().parse(reply.body)
          : JSON.stringify(reply.body),
      {
        status: reply.status,
        headers: {
          'Content-Type': reply.text ? 'text/plain' : 'application/json'
        }
      }
    )
  } catch (error) {
    return new Response(
      JSON.stringify({
        error: error instanceof Error ? error.message : String(error)
      }),
      { status: 500, headers: { 'Content-Type': 'application/json' } }
    )
  }
}

export async function resourceRequest(
  action: string,
  payload: Record<string, unknown>
): Promise<unknown> {
  const bridge = window.acquireNexusWebUI()
  const result = z.object({ ref: resourceRefSchema }).parse(
    await runBridgeOperation(() =>
      bridge.action.callWithResource(action, {
        resource: new TextEncoder().encode(JSON.stringify(payload)),
        mime: 'application/json'
      })
    )
  )
  const data = await runBridgeOperation(() =>
    bridge.resource.arrayBuffer(result.ref)
  )
  return JSON.parse(new TextDecoder().decode(data))
}
