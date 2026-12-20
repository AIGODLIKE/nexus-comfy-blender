import { z } from 'zod'

import { t } from '@/i18n'
import { LiteGraph } from '@/lib/litegraph/src/litegraph'
import type { ComfyWorkflowJSON } from '@/platform/workflow/validation/schemas/workflowSchema'
import { zComfyWorkflow1 } from '@/platform/workflow/validation/schemas/workflowSchema'

import { resourceRefSchema, runBridgeOperation } from './bridge'
import { OUTPUT_NODE, outputDefinition } from './outputWorkflow'
import { resourceAccountKey, resourceSessionKey } from './cloudSession'

// Preserve the server's fields, including optional nulls used by Cloud nodes.
const definition = z
  .object({
    name: z.string().min(1),
    input: z.record(z.string(), z.unknown()),
    output: z.array(z.unknown())
  })
  .passthrough()
const catalogSchema = z.object({
  version: z.string().min(1),
  definitions: z
    .record(z.string(), definition)
    .refine((value) => Object.keys(value).length > 0)
})
const replySchema = z.object({
  pending: z.boolean().optional(),
  unavailable: z.boolean().optional(),
  error: z.string().optional(),
  warning: z.string().optional(),
  account: z.string().optional(),
  validUntil: z.number().optional(),
  ref: resourceRefSchema.optional()
})
type Catalog = z.infer<typeof catalogSchema> & {
  account: string
  warning: string
  validUntil: number
}
type CatalogResult =
  | { ok: true; catalog: Catalog }
  | { ok: false; message: string }
let current: Catalog | undefined
let registeredVersion = ''
let pending: { session: string; result: Promise<CatalogResult> } | undefined

async function requestCatalog(
  force: boolean,
  session: string
): Promise<CatalogResult> {
  const refreshId = force ? crypto.randomUUID() : ''
  const deadline = Date.now() + 60_000
  try {
    const bridge = window.acquireNexusWebUI()
    while (Date.now() < deadline) {
      if (session !== resourceSessionKey())
        return { ok: false, message: t('nexus.nodeAccountChanged') }
      const value = await runBridgeOperation(() =>
        session === resourceSessionKey()
          ? bridge.action.call('plugin.nexus_comfy.nodes', { refreshId })
          : Promise.resolve(undefined)
      )
      if (session !== resourceSessionKey())
        return { ok: false, message: t('nexus.nodeAccountChanged') }
      const reply = replySchema.parse(value)
      if (reply.pending) {
        await new Promise((resolve) => setTimeout(resolve, 250))
        continue
      }
      if (reply.error) return { ok: false, message: reply.error }
      if (!reply.ref || !reply.account || reply.validUntil === undefined)
        return { ok: false, message: t('nexus.nodeReplyInvalid') }
      const requestedAccount = resourceAccountKey()
      if (requestedAccount && requestedAccount !== reply.account)
        return { ok: false, message: t('nexus.nodeAccountChanged') }
      const data = await bridge.resource.arrayBuffer(reply.ref)
      const activeAccount = resourceAccountKey()
      if (
        session !== resourceSessionKey() ||
        (requestedAccount && activeAccount !== requestedAccount) ||
        (activeAccount && activeAccount !== reply.account)
      )
        return { ok: false, message: t('nexus.nodeAccountChanged') }
      const catalog = catalogSchema.parse(
        JSON.parse(new TextDecoder().decode(data))
      )
      current = {
        ...catalog,
        account: reply.account,
        validUntil: reply.validUntil,
        warning: reply.warning ?? ''
      }
      return { ok: true, catalog: current }
    }
    return { ok: false, message: t('nexus.nodeLoadTimeout') }
  } catch (error) {
    return {
      ok: false,
      message: error instanceof Error ? error.message : String(error)
    }
  }
}

export async function loadNodeCatalog(force = false): Promise<CatalogResult> {
  if (
    !force &&
    current &&
    current.account === resourceAccountKey() &&
    Date.now() < current.validUntil * 1000
  )
    return { ok: true, catalog: current }
  const session = resourceSessionKey()
  if (pending?.session === session) return pending.result
  const request = { session, result: requestCatalog(force, session) }
  pending = request
  try {
    return await request.result
  } finally {
    if (pending === request) pending = undefined
  }
}

export function requiredTemplateNodes(workflow: ComfyWorkflowJSON): string[] {
  const required = new Set<string>()
  const subgraphs = new Set<string>()
  function visit(graph: Pick<ComfyWorkflowJSON, 'nodes' | 'definitions'>) {
    for (const node of graph.nodes) required.add(node.type)
    for (const graphDefinition of graph.definitions?.subgraphs ?? []) {
      subgraphs.add(graphDefinition.id)
      visit(zComfyWorkflow1.parse(graphDefinition))
    }
  }
  visit(workflow)
  return [...required].filter((type) => !subgraphs.has(type))
}

export async function ensureTemplateNodes(
  workflow: ComfyWorkflowJSON,
  register: () => Promise<boolean>
): Promise<{ ok: true; warning?: string } | { ok: false; message: string }> {
  try {
    const required = requiredTemplateNodes(workflow)
    const missing = () =>
      required.filter((name) => !(name in LiteGraph.registered_node_types))
    let result = await loadNodeCatalog()
    if (!result.ok) {
      if (resourceAccountKey()) result = await loadNodeCatalog(true)
    } else {
      const definitions = result.catalog.definitions
      if (missing().some((name) => !(name in definitions)))
        result = await loadNodeCatalog(true)
    }
    if (!result.ok) {
      return missing().length ? result : { ok: true, warning: result.message }
    }
    const catalog = result.catalog
    if (registeredVersion !== catalog.version || missing().length) {
      if (!(await register()))
        return { ok: false, message: t('nexus.nodeRegistrationFailed') }
      registeredVersion = catalog.version
    }
    const absent = missing()
    if (absent.length)
      return {
        ok: false,
        message: t('nexus.templateNodesUnavailable', {
          nodes: absent.slice(0, 10).join('、')
        })
      }
    return {
      ok: true,
      warning: catalog.warning
        ? t('nexus.nodeCacheUsed', { reason: catalog.warning })
        : undefined
    }
  } catch (error) {
    return {
      ok: false,
      message: error instanceof Error ? error.message : String(error)
    }
  }
}

export function editorNodeDefinitions(catalog: Catalog) {
  return { ...catalog.definitions, [OUTPUT_NODE]: outputDefinition }
}
