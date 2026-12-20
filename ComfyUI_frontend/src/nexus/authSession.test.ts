import { expect, it, vi } from 'vitest'

const signedOut = { status: 'signed_out' as const }
const signedIn = {
  status: 'signed_in' as const,
  userId: 'account-1',
  email: 'user@example.test',
  workspaceId: 'workspace-1'
}

function reply(
  state = signedOut as typeof signedOut | typeof signedIn,
  pending = false,
  message = ''
) {
  return { state, pending, message, stage: pending ? 'waiting' : 'idle' }
}

async function setup(restoring = false) {
  vi.resetModules()
  const call = vi
    .fn<(name: string, payload?: Record<string, unknown>) => Promise<unknown>>()
    .mockResolvedValue(reply(signedOut, restoring))
  const acquire: Window['acquireNexusWebUI'] = () => ({
    ready: vi.fn(),
    action: { call, callWithResource: vi.fn() },
    resource: {
      arrayBuffer: vi.fn(),
      url: vi.fn(),
      reportImport: vi.fn(async () => ({}))
    },
    resourceIO: {
      onImport: vi.fn(async () => ({ release: async () => ({}) }))
    },
    event: { on: vi.fn() }
  })
  vi.stubGlobal('acquireNexusWebUI', acquire)
  const session = await import('./authSession')
  const host = await import('@/platform/auth/desktopHost/desktopHostSession')
  const initializing = session.initializeNexusAuth()
  if (!restoring) await initializing
  return { session, host, call, initializing }
}

it('waits for the saved account before allowing the editor to start without opening a login flow', async () => {
  vi.useFakeTimers()
  const { host, call, initializing } = await setup(true)
  const initialized = vi.fn()
  const startup = initializing.then(initialized)
  await vi.advanceTimersByTimeAsync(0)
  expect(host.desktopHostUser.value).toBeNull()
  expect(initialized).not.toHaveBeenCalled()
  call.mockResolvedValueOnce(reply(signedIn))
  await vi.advanceTimersByTimeAsync(500)
  await startup

  expect(initialized).toHaveBeenCalledOnce()
  expect(host.desktopHostUser.value?.email).toBe('user@example.test')
  expect(call).toHaveBeenCalledWith('plugin.nexus_comfy.auth', {
    command: 'restore'
  })
  expect(call).not.toHaveBeenCalledWith('plugin.nexus_comfy.auth', {
    command: 'start'
  })
})

it('does not restore a stale account after cancellation or erase the saved authorization', async () => {
  vi.useFakeTimers()
  const { host, call, session, initializing } = await setup(true)
  await vi.advanceTimersByTimeAsync(0)
  call.mockResolvedValueOnce(reply())
  await session.cancelNexusSignIn()
  const count = call.mock.calls.length
  call.mockResolvedValue(reply(signedIn))
  await vi.advanceTimersByTimeAsync(500)
  await initializing

  expect(call).toHaveBeenCalledWith('plugin.nexus_comfy.auth', {
    command: 'cancel'
  })
  expect(call).not.toHaveBeenCalledWith('plugin.nexus_comfy.auth', {
    command: 'logout'
  })
  expect(call.mock.calls).toHaveLength(count)
  expect(host.desktopHostUser.value).toBeNull()
})

it('allows the editor to start signed out when saved authorization cannot be restored', async () => {
  vi.useFakeTimers()
  const { host, call, session, initializing } = await setup(true)
  call.mockResolvedValueOnce(reply(signedOut, false, '登录恢复失败'))
  await vi.advanceTimersByTimeAsync(500)
  await initializing

  expect(host.desktopHostUser.value).toBeNull()
  expect(session.nexusAuthMessage.value).toBe('登录恢复失败')
  expect(call).not.toHaveBeenCalledWith('plugin.nexus_comfy.auth', {
    command: 'start'
  })
})

it('shows the verified native account and releases its live workspace token', async () => {
  const { host, call } = await setup()
  call.mockResolvedValueOnce(reply(signedIn))

  expect(await host.requestDesktopHostSignIn()).toBe(true)
  expect(host.desktopHostUser.value?.email).toBe('user@example.test')
  call.mockResolvedValueOnce({ ...reply(signedIn), token: 'access-token' })
  expect(await host.desktopHostWorkspaceToken('workspace-1')).toBe(
    'access-token'
  )
  call.mockResolvedValueOnce(reply())
  expect(await host.requestDesktopHostSignOut()).toBe(true)
  expect(host.desktopHostUser.value).toBeNull()
})

it('waits for the browser authorization before announcing success', async () => {
  vi.useFakeTimers()
  const { host, call } = await setup()
  call
    .mockResolvedValueOnce(reply(signedOut, true))
    .mockResolvedValueOnce(reply(signedIn))

  const signingIn = host.requestDesktopHostSignIn()
  await vi.advanceTimersByTimeAsync(0)
  expect(host.desktopHostUser.value).toBeNull()
  await vi.advanceTimersByTimeAsync(500)

  expect(await signingIn).toBe(true)
})

it('does not turn a website refusal into a successful or cancelled login', async () => {
  const { host, call, session } = await setup()
  call.mockResolvedValueOnce(
    reply(signedOut, false, '官网拒绝授权（invalid_scope）')
  )

  expect(await host.requestDesktopHostSignIn()).toBe(false)
  expect(host.desktopHostUser.value).toBeNull()
  expect(session.nexusAuthMessage.value).toContain('invalid_scope')
})

it('ignores an old login result after cancellation', async () => {
  const { host, call, session } = await setup()
  let release!: (value: unknown) => void
  const delayed = new Promise<unknown>((resolve) => {
    release = resolve
  })
  call.mockReturnValueOnce(delayed).mockResolvedValueOnce(reply())
  const signingIn = host.requestDesktopHostSignIn()
  await vi.waitFor(() =>
    expect(call).toHaveBeenCalledWith('plugin.nexus_comfy.auth', {
      command: 'start'
    })
  )
  const cancelled = session.cancelNexusSignIn()

  release(reply(signedIn))
  await cancelled

  expect(await signingIn).toBe(false)
  expect(host.desktopHostUser.value).toBeNull()
})

it('does not launch a login that was cancelled while waiting behind another bridge operation', async () => {
  const { host, call, session } = await setup()
  const { runBridgeOperation } = await import('./bridge')
  let release!: () => void
  const blocker = runBridgeOperation(
    () =>
      new Promise<void>((resolve) => {
        release = resolve
      })
  )
  await Promise.resolve()
  const signingIn = host.requestDesktopHostSignIn()
  const cancelled = session.cancelNexusSignIn()

  release()
  await blocker
  await cancelled

  expect(await signingIn).toBe(false)
  expect(call).not.toHaveBeenCalledWith('plugin.nexus_comfy.auth', {
    command: 'start'
  })
  expect(host.desktopHostUser.value).toBeNull()
})

it('keeps the account when native sign-out is refused', async () => {
  const { host, call, session } = await setup()
  call.mockResolvedValueOnce(reply(signedIn))
  await host.requestDesktopHostSignIn()
  call.mockResolvedValueOnce({ error: '退出登录失败' })

  expect(await host.requestDesktopHostSignOut()).toBe(false)
  expect(host.desktopHostUser.value?.id).toBe('account-1')
  expect(session.nexusAuthMessage.value).toBe('退出登录失败')
})

it('synchronizes background expiry without letting an older snapshot restore the avatar', async () => {
  const { host, session } = await setup()
  session.applyNexusAuthStatus({
    ...reply(signedIn),
    canRun: true,
    revision: 2
  })
  expect(host.desktopHostUser.value?.id).toBe('account-1')
  session.applyNexusAuthStatus({
    ...reply(signedOut, false, '授权已失效'),
    revision: 4
  })
  session.applyNexusAuthStatus({
    ...reply(signedIn),
    canRun: true,
    revision: 3
  })
  expect(host.desktopHostUser.value).toBeNull()
  expect(session.nexusCanRun.value).toBe(false)
  expect(session.nexusAuthMessage.value).toBe('授权已失效')
})

it('retries saved authorization after a temporary restore failure without opening the browser', async () => {
  const { host, call, session } = await setup()
  session.applyNexusAuthStatus(reply(signedOut, false, '网络暂时不可用'))
  call.mockResolvedValueOnce({ ...reply(signedIn), canRun: true })
  await session.restoreNexusAuth()
  expect(host.desktopHostUser.value?.id).toBe('account-1')
  expect(call).not.toHaveBeenCalledWith('plugin.nexus_comfy.auth', {
    command: 'start'
  })
  expect(session.nexusAuthMessage.value).toBe('')
})
