import { expect, it, vi } from 'vitest'
import { fromPartial } from '@total-typescript/shoehorn'
import type { LiteGraph as LiteGraphType } from '@/lib/litegraph/src/litegraph'
import type * as DesktopSession from '@/platform/auth/desktopHost/desktopHostSession'
import type { DesktopHostAuthBridge } from '@/platform/auth/desktopHost/desktopHostAuthBridge'

let LiteGraph: typeof LiteGraphType
let host: typeof DesktopSession
import { zComfyWorkflow1 } from '@/platform/workflow/validation/schemas/workflowSchema'

const definitions = {
  NewSampler: {
    name: 'NewSampler',
    input: { required: { steps: ['INT', { default: 20 }] } },
    output: ['LATENT'],
    output_tooltips: [null],
    output_matchtypes: null
  }
}
const account = JSON.stringify(['account-1', 'workspace-1'])
const graphState = {
  lastGroupId: 0,
  lastNodeId: 1,
  lastLinkId: 0,
  lastRerouteId: 0
}
const ref = {
  resourceId: 'nodes-1',
  kind: 'file',
  mime: 'application/json',
  byteLength: 100,
  revision: 1
}

function node(type: string) {
  return {
    id: 1,
    type,
    pos: [0, 0],
    size: [200, 100],
    flags: {},
    order: 0,
    mode: 0,
    properties: {}
  }
}
function workflow(type = 'NewSampler') {
  return zComfyWorkflow1.parse({
    version: 1,
    state: graphState,
    nodes: [node(type)],
    links: []
  })
}

async function setup() {
  vi.resetModules()
  ;({ LiteGraph } = await import('@/lib/litegraph/src/litegraph'))
  for (const name of Object.keys(LiteGraph.registered_node_types))
    delete LiteGraph.registered_node_types[name]
  host = await import('@/platform/auth/desktopHost/desktopHostSession')
  await host.startDesktopHostSession(
    fromPartial<DesktopHostAuthBridge>({
      onChanged: () => () => undefined,
      getState: async () => ({
        status: 'signed_in',
        userId: 'account-1',
        workspaceId: 'workspace-1'
      })
    })
  )
  const call = vi
    .fn()
    .mockResolvedValue({ account, ref, validUntil: Date.now() / 1000 + 86400 })
  const arrayBuffer = vi
    .fn()
    .mockImplementation(
      async () =>
        new TextEncoder().encode(
          JSON.stringify({ version: 'version-1', definitions })
        ).buffer
    )
  vi.stubGlobal('acquireNexusWebUI', () => ({
    action: { call },
    resource: { arrayBuffer }
  }))
  const catalog = await import('./nodeCatalog')
  return { catalog, call, arrayBuffer }
}

it('reloads the catalog after its native cache deadline expires', async () => {
  vi.useFakeTimers()
  const { catalog, call } = await setup()
  await catalog.loadNodeCatalog()
  await vi.advanceTimersByTimeAsync(86400001)
  call.mockResolvedValue({
    account,
    ref,
    validUntil: Date.now() / 1000 + 86400
  })
  await catalog.loadNodeCatalog()
  expect(call).toHaveBeenCalledTimes(2)
})

it('allows status calls to finish while the node catalog bytes are still transferring', async () => {
  const { catalog, arrayBuffer } = await setup()
  const { runBridgeOperation } = await import('./bridge')
  const transfer = Promise.withResolvers<ArrayBuffer>()
  arrayBuffer.mockReturnValueOnce(transfer.promise)
  const loading = catalog.loadNodeCatalog()
  const status = vi.fn(async () => 'connected')
  try {
    await vi.waitFor(() => expect(arrayBuffer).toHaveBeenCalledOnce())
    const ping = runBridgeOperation(status)
    await vi.waitFor(() => expect(status).toHaveBeenCalledOnce())
    expect(await ping).toBe('connected')
  } finally {
    transfer.resolve(
      new TextEncoder().encode(JSON.stringify({ version: 'test', definitions }))
        .buffer
    )
  }
  expect(await loading).toMatchObject({ ok: true })
})

it('does not accept a previous account resource after signing out during transfer', async () => {
  const { catalog, arrayBuffer } = await setup()
  const original = arrayBuffer.getMockImplementation()
  arrayBuffer.mockImplementationOnce(async () => {
    host.stopDesktopHostSession()
    return original?.()
  })
  expect((await catalog.loadNodeCatalog()).ok).toBe(false)
})

it('loads the newly selected account while the previous transfer is pending', async () => {
  const { catalog, call, arrayBuffer } = await setup()
  const { outputAuthMode, outputConnected, outputIdentity } =
    await import('./outputSession')
  const oldTransfer = Promise.withResolvers<ArrayBuffer>()
  const newTransfer = Promise.withResolvers<ArrayBuffer>()
  const data = new TextEncoder().encode(
    JSON.stringify({ version: 'test', definitions })
  ).buffer
  arrayBuffer
    .mockReturnValueOnce(oldTransfer.promise)
    .mockReturnValueOnce(newTransfer.promise)
  const oldRequest = catalog.loadNodeCatalog()
  try {
    await vi.waitFor(() => expect(arrayBuffer).toHaveBeenCalledOnce())
    outputAuthMode.value = 'api'
    outputConnected.value = true
    outputIdentity.value = 'api:selected'
    call.mockResolvedValue({
      account: 'api:selected',
      ref,
      validUntil: Date.now() / 1000 + 86400
    })
    const newRequest = catalog.loadNodeCatalog()
    await vi.waitFor(() => expect(arrayBuffer).toHaveBeenCalledTimes(2))
    oldTransfer.resolve(data)
    expect(await oldRequest).toMatchObject({ ok: false })
    const sameAccount = catalog.loadNodeCatalog()
    newTransfer.resolve(data)
    for (const result of await Promise.all([newRequest, sameAccount])) {
      expect(result).toMatchObject({
        ok: true,
        catalog: { account: 'api:selected' }
      })
    }
    expect(call).toHaveBeenCalledTimes(2)
  } finally {
    oldTransfer.resolve(data)
    newTransfer.resolve(data)
  }
})

it('loads the signed-in catalog through a resource and preserves real Cloud fields', async () => {
  const { catalog, call, arrayBuffer } = await setup()
  const result = await catalog.loadNodeCatalog()
  expect(result.ok).toBe(true)
  if (!result.ok) throw new Error(result.message)
  expect(result.catalog.definitions).toEqual(definitions)
  expect(catalog.editorNodeDefinitions(result.catalog)).toHaveProperty(
    'NexusBlenderOutput'
  )
  await catalog.loadNodeCatalog()
  expect(call).toHaveBeenCalledOnce()
  expect(arrayBuffer).toHaveBeenCalledOnce()
})

it('uses the selected API catalog even while a different account is signed in', async () => {
  const { catalog, call } = await setup()
  const { outputAuthMode, outputConnected, outputIdentity } =
    await import('./outputSession')
  outputAuthMode.value = 'api'
  outputConnected.value = true
  outputIdentity.value = 'api:selected'
  call.mockResolvedValue({
    account: 'api:selected',
    ref,
    validUntil: Date.now() / 1000 + 86400
  })
  const result = await catalog.loadNodeCatalog()
  expect(result).toMatchObject({
    ok: true,
    catalog: { account: 'api:selected' }
  })
})

it('waits for native restoration and download without starting a browser login', async () => {
  vi.useFakeTimers()
  const { catalog, call } = await setup()
  call.mockResolvedValueOnce({ pending: true })
  const loading = catalog.loadNodeCatalog()
  await vi.advanceTimersByTimeAsync(250)
  expect((await loading).ok).toBe(true)
  expect(call).toHaveBeenCalledTimes(2)
  expect(
    call.mock.calls.every(([action]) => action === 'plugin.nexus_comfy.nodes')
  ).toBe(true)
})

it('registers definitions before accepting the template and reuses the registered catalog', async () => {
  const { catalog } = await setup()
  const register = vi.fn().mockImplementation(async () => {
    Reflect.set(LiteGraph.registered_node_types, 'NewSampler', class {})
    return true
  })
  expect((await catalog.ensureTemplateNodes(workflow(), register)).ok).toBe(
    true
  )
  expect((await catalog.ensureTemplateNodes(workflow(), register)).ok).toBe(
    true
  )
  expect(register).toHaveBeenCalledOnce()
})

it('checks concrete nodes inside embedded subgraphs without mistaking a subgraph ID for a missing node', async () => {
  const { catalog } = await setup()
  const id = '11111111-1111-4111-8111-111111111111'
  const data = zComfyWorkflow1.parse({
    version: 1,
    state: graphState,
    nodes: [node(id)],
    links: [],
    definitions: {
      subgraphs: [
        {
          id,
          name: 'Nested',
          revision: 0,
          version: 1,
          state: graphState,
          nodes: [node('NewSampler')],
          links: [],
          inputNode: { id: -10, bounding: [0, 0, 10, 10] },
          outputNode: { id: -20, bounding: [0, 0, 10, 10] }
        }
      ]
    }
  })
  expect(catalog.requiredTemplateNodes(data)).toEqual(['NewSampler'])
})

it('refreshes a stale catalog once when a template needs a new node', async () => {
  const { catalog, call, arrayBuffer } = await setup()
  arrayBuffer.mockResolvedValueOnce(
    new TextEncoder().encode(
      JSON.stringify({
        version: 'old-version',
        definitions: {
          OldSampler: { ...definitions.NewSampler, name: 'OldSampler' }
        }
      })
    ).buffer
  )
  const register = vi.fn().mockImplementation(async () => {
    Reflect.set(LiteGraph.registered_node_types, 'NewSampler', class {})
    return true
  })
  expect((await catalog.ensureTemplateNodes(workflow(), register)).ok).toBe(
    true
  )
  expect(call).toHaveBeenCalledTimes(2)
  expect(call.mock.calls[1][1].refreshId).not.toBe('')
})

it('refuses unsupported template nodes with an honest message instead of making placeholders', async () => {
  const { catalog } = await setup()
  const result = await catalog.ensureTemplateNodes(
    workflow('UnavailableNode'),
    vi.fn().mockResolvedValue(true)
  )
  expect(result.ok).toBe(false)
  if (result.ok) throw new Error('Expected an unsupported node')
  expect(result.message).toContain('UnavailableNode')
  expect(LiteGraph.registered_node_types).not.toHaveProperty('UnavailableNode')
})

it('keeps known offline examples available and refuses unknown nodes when signed out', async () => {
  const { catalog, call } = await setup()
  call.mockResolvedValue({ unavailable: true, error: '请先登录账号' })
  expect(await catalog.ensureTemplateNodes(workflow(), vi.fn())).toEqual({
    ok: false,
    message: '请先登录账号'
  })
  Reflect.set(LiteGraph.registered_node_types, 'NewSampler', class {})
  expect(await catalog.ensureTemplateNodes(workflow(), vi.fn())).toEqual({
    ok: true,
    warning: '请先登录账号'
  })
})

it('retries a failed catalog load when the user opens a template again', async () => {
  const { catalog, call } = await setup()
  call.mockResolvedValueOnce({ error: 'temporary network failure' })
  const register = vi.fn().mockImplementation(async () => {
    Reflect.set(LiteGraph.registered_node_types, 'NewSampler', class {})
    return true
  })
  expect((await catalog.ensureTemplateNodes(workflow(), register)).ok).toBe(
    true
  )
  expect(call).toHaveBeenCalledTimes(2)
  expect(call.mock.calls[1][1].refreshId).not.toBe('')
})
