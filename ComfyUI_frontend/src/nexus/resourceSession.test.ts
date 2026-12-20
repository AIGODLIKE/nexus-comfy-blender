import * as sessions from './cloudSession'
import { beforeEach, expect, it, vi } from 'vitest'
import { nextTick, ref } from 'vue'

import { api } from '@/scripts/api'
import { remoteConfig } from '@/platform/remoteConfig/remoteConfig'

import * as transport from './resourceTransport'
import {
  initializeCloudResources,
  refreshCloudFeatures,
  refreshNexusBalance,
  cloudBalance
} from './resourceSession'

const balance = { allowance: 5, remaining: 3, used: 2 }

it('shows an unknown balance after a failed refresh instead of a stale number', async () => {
  cloudBalance.value = { amount_micros: 1234 }
  vi.mocked(transport.cloudResourceRequest).mockResolvedValueOnce(
    new Response(null, { status: 403 })
  )
  await refreshNexusBalance()
  expect(cloudBalance.value).toBeNull()
})

beforeEach(() => {
  sessions.cloudCapabilities.value = null
  remoteConfig.value = {}
  api.serverFeatureFlags.value = {}
  vi.spyOn(sessions, 'resourceSessionKey').mockReturnValue('first-account')
  vi.spyOn(transport, 'cloudResourceRequest').mockResolvedValue(
    Response.json({ assets: true, free_tier_balance: balance })
  )
})

it.for([
  { announced: true, authorized: true, expected: { state: 'ready' } },
  { announced: false, authorized: true, expected: undefined },
  { announced: true, authorized: false, expected: undefined }
])(
  'uses the server Agent feature with local authorization: $announced / $authorized',
  async ({ announced, authorized, expected }) => {
    sessions.cloudCapabilities.value = {
      account: 'account-1',
      revision: 'revision',
      apiKey: false,
      fileWrite: true,
      assetWrite: true,
      agentAuthorized: authorized
    }
    vi.mocked(transport.cloudResourceRequest).mockImplementation(
      async (route) =>
        Response.json(
          route === '/api/agent/identity'
            ? { user_id: 'user-1', workspace_id: 'workspace-1' }
            : {
                assets: true,
                ...(announced ? { agent: { state: 'ready' } } : {})
              }
        )
    )
    await refreshCloudFeatures()
    expect(api.serverFeatureFlags.value.agent).toEqual(expected)
  }
)

it('preserves a current server Agent announcement when library features omit it', async () => {
  sessions.cloudCapabilities.value = {
    account: 'account-1',
    revision: 'revision',
    apiKey: false,
    fileWrite: true,
    assetWrite: true,
    agentAuthorized: true
  }
  api.serverFeatureFlags.value = { agent: { state: 'ready' } }
  await refreshCloudFeatures()
  expect(api.serverFeatureFlags.value.agent).toEqual({ state: 'ready' })
})

it('renews the execution handshake after the same account is reauthorized', async () => {
  sessions.cloudCapabilities.value = {
    account: 'account-1',
    revision: 'first-grant',
    apiKey: false,
    fileWrite: true,
    assetWrite: true,
    agentAuthorized: false
  }
  const reconnect = vi.spyOn(api, 'reconnectSocket').mockResolvedValue()
  const stop = await initializeCloudResources()
  try {
    sessions.cloudCapabilities.value = {
      ...sessions.cloudCapabilities.value,
      revision: 'new-grant',
      agentAuthorized: true
    }
    await vi.waitFor(() => expect(reconnect).toHaveBeenCalledOnce())
  } finally {
    stop()
  }
})

it('publishes the official trial balance without enabling unimplemented cloud features', async () => {
  await refreshCloudFeatures()
  expect(remoteConfig.value.free_tier_balance).toEqual(balance)
  expect(api.serverFeatureFlags.value).toEqual({
    assets: true,
    asset_deletion_enabled: false,
    model_upload_button_enabled: false
  })
})

it('mounts the editor while cloud library capabilities are still loading', async () => {
  let release!: (response: Response) => void
  vi.mocked(transport.cloudResourceRequest).mockReturnValueOnce(
    new Promise<Response>((resolve) => {
      release = resolve
    })
  )
  const stop = initializeCloudResources()
  await Promise.resolve()
  expect(typeof stop).toBe('function')
  expect(api.serverFeatureFlags.value.assets).toBe(false)
  release(Response.json({ assets: true }))
  await vi.waitFor(() => expect(api.serverFeatureFlags.value.assets).toBe(true))
  stop()
})

it('discards the old account capabilities when identity changes during startup', async () => {
  vi.useFakeTimers()
  const account = ref('first-account')
  vi.mocked(sessions.resourceSessionKey).mockImplementation(() => account.value)
  let releaseFirst!: (response: Response) => void
  let releaseSecond!: (response: Response) => void
  vi.mocked(transport.cloudResourceRequest)
    .mockReturnValueOnce(
      new Promise<Response>((resolve) => {
        releaseFirst = resolve
      })
    )
    .mockReturnValueOnce(
      new Promise<Response>((resolve) => {
        releaseSecond = resolve
      })
    )
  const stop = initializeCloudResources()
  account.value = 'second-account'
  await nextTick()
  releaseFirst(Response.json({ assets: false }))
  await vi.advanceTimersByTimeAsync(0)
  expect(api.serverFeatureFlags.value.assets).toBe(false)
  releaseSecond(Response.json({ assets: true }))
  await vi.advanceTimersByTimeAsync(0)
  stop()
  expect(api.serverFeatureFlags.value.assets).toBe(true)
})

it('does not overwrite the new account quota with an old response', async () => {
  const current = { allowance: 5, remaining: 4, used: 1 }
  remoteConfig.value = { free_tier_balance: current }
  const response = Response.json({})
  vi.spyOn(response, 'json').mockImplementation(async () => {
    vi.mocked(sessions.resourceSessionKey).mockReturnValue('second-account')
    return { assets: true, free_tier_balance: balance }
  })
  vi.mocked(transport.cloudResourceRequest).mockResolvedValue(response)
  await refreshCloudFeatures()
  expect(remoteConfig.value.free_tier_balance).toEqual(current)
  expect(api.serverFeatureFlags.value).toEqual({})
})
