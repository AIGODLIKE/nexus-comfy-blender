import { afterEach, beforeEach, expect, it, onTestFinished, vi } from 'vitest'
import * as desktopSession from '@/platform/auth/desktopHost/desktopHostSession'

import {
  cloudWriteRequest,
  pendingCloudWrites,
  inputEpoch,
  resourceSessionKey
} from './cloudSession'
import {
  outputAuthMode,
  outputConnected,
  outputIdentity
} from './outputSession'

const call = vi.fn()
const upload = vi.fn()
const bytes = vi.fn()
const capability = {
  account: 'key-1',
  revision: 'session-1',
  apiKey: true,
  fileWrite: true,
  assetWrite: true
}

beforeEach(() => {
  outputAuthMode.value = 'api'
  outputConnected.value = true
  outputIdentity.value = 'key-1'
  call.mockResolvedValue(capability)
  upload.mockResolvedValue({
    status: 200,
    data: { name: 'server-hash.png', type: 'input' },
    session: 'session-1'
  })
  vi.stubGlobal('acquireNexusWebUI', () => ({
    action: { call, callWithResource: upload },
    resource: { arrayBuffer: bytes }
  }))
})

afterEach(() => {
  outputIdentity.value = null
  outputConnected.value = false
  outputAuthMode.value = null
})

it('sends actual file bytes through an attachment and returns the server reference', async () => {
  const file = new File(['file bytes'], 'photo.png', { type: 'image/png' })
  const body = new FormData()
  body.append('image', file)
  body.append('type', 'input')
  const response = await cloudWriteRequest('/api/upload/image', {
    method: 'POST',
    body
  })
  expect(response.status).toBe(200)
  expect(await response.json()).toEqual({
    name: 'server-hash.png',
    type: 'input'
  })
  expect(upload).toHaveBeenCalledOnce()
  expect(upload.mock.calls[0][1]).toMatchObject({
    resource: file,
    mime: 'image/png',
    params: { kind: 'file', fields: { type: 'input' } }
  })
  expect(pendingCloudWrites.value).toBe(0)
})

it('accepts a successful delete with no response body', async () => {
  upload.mockResolvedValueOnce({ status: 204, empty: true })
  const response = await cloudWriteRequest('/api/assets/private', {
    method: 'DELETE'
  })
  expect(response.status).toBe(204)
  expect(await response.text()).toBe('')
  expect(bytes).not.toHaveBeenCalled()
})

it('allows cancelling a job while a file upload is still pending', async () => {
  let complete = false
  upload.mockResolvedValueOnce({ pending: true })
  call.mockImplementation(
    async (_name: string, payload?: { command?: string }) =>
      payload?.command === 'status'
        ? complete
          ? { status: 200, data: { name: 'cloud.png' } }
          : { pending: true }
        : capability
  )
  const body = new FormData()
  body.append('image', new File(['image'], 'photo.png'))
  const pending = cloudWriteRequest('/api/upload/image', {
    method: 'POST',
    body
  })
  await vi.waitFor(() => expect(upload).toHaveBeenCalledOnce())
  try {
    const cancellation = cloudWriteRequest('/api/jobs/job-1/cancel', {
      method: 'POST'
    })
    await vi.waitFor(() => expect(upload).toHaveBeenCalledTimes(2))
    expect((await cancellation).ok).toBe(true)
  } finally {
    complete = true
    await pending
  }
})

it('recovers an admitted upload by its operation id after the initial reply is lost', async () => {
  upload.mockRejectedValueOnce(new TypeError('reply lost'))
  call.mockResolvedValueOnce(capability).mockResolvedValueOnce({
    status: 200,
    data: { name: 'stored.png' }
  })
  const body = new FormData()
  body.append('image', new File(['image'], 'photo.png'))

  const response = await cloudWriteRequest('/api/upload/image', {
    method: 'POST',
    body
  })

  expect(response.status).toBe(200)
  expect(await response.json()).toEqual({ name: 'stored.png' })
  expect(upload).toHaveBeenCalledOnce()
  expect(call).toHaveBeenLastCalledWith(
    'plugin.nexus_comfy.cloud_operation',
    expect.objectContaining({
      command: 'status',
      requestId: upload.mock.calls[0][1].params.requestId
    })
  )
})

it('does not replay an admitted write after a lost reply', async () => {
  upload.mockRejectedValueOnce(new TypeError('reply lost'))
  const response = await cloudWriteRequest('/api/assets/private', {
    method: 'PUT',
    body: '{"name":"new"}'
  })
  expect(response.status).toBe(502)
  expect(upload).toHaveBeenCalledOnce()
  expect(pendingCloudWrites.value).toBe(0)
})

it('rejects missing write authorization before sending file bytes', async () => {
  call.mockResolvedValueOnce({
    account: 'key-1',
    revision: 'session-1',
    apiKey: false,
    fileWrite: false,
    assetWrite: false
  })
  const body = new FormData()
  body.append('image', new File(['image'], 'photo.png'))
  const response = await cloudWriteRequest('/api/upload/image', {
    method: 'POST',
    body
  })
  expect(response.status).toBe(403)
  expect(upload).not.toHaveBeenCalled()
})

it('upgrades a read-only account grant and uploads once with the new session', async () => {
  outputAuthMode.value = 'account'
  const signIn = vi
    .spyOn(desktopSession, 'requestDesktopHostSignIn')
    .mockResolvedValue(true)
  call
    .mockResolvedValueOnce({ ...capability, apiKey: false, fileWrite: false })
    .mockResolvedValueOnce({
      ...capability,
      apiKey: false,
      revision: 'upgraded-session'
    })
  const body = new FormData()
  body.append('image', new File(['image'], 'photo.png'))

  const response = await cloudWriteRequest('/api/upload/image', {
    method: 'POST',
    body
  })

  expect(response.status).toBe(200)
  expect(signIn).toHaveBeenCalledOnce()
  expect(upload).toHaveBeenCalledOnce()
  expect(upload).toHaveBeenCalledWith(
    'plugin.nexus_comfy.cloud_operation',
    expect.objectContaining({
      params: expect.objectContaining({ session: 'upgraded-session' })
    })
  )
})

it('rechecks granted permissions when sign-in retains the account without granting uploads', async () => {
  outputAuthMode.value = 'account'
  vi.spyOn(desktopSession, 'requestDesktopHostSignIn').mockResolvedValue(true)
  call.mockResolvedValue({ ...capability, apiKey: false, fileWrite: false })
  const session = resourceSessionKey()
  const body = new FormData()
  body.append('image', new File(['image'], 'photo.png'))

  const response = await cloudWriteRequest('/api/upload/image', {
    method: 'POST',
    body
  })

  expect(response.status).toBe(403)
  expect(upload).not.toHaveBeenCalled()
  expect(resourceSessionKey()).toBe(session)
})

it('does not send the selected image after the active workflow changes during consent', async () => {
  outputAuthMode.value = 'account'
  vi.spyOn(desktopSession, 'requestDesktopHostSignIn').mockImplementation(
    async () => {
      inputEpoch.value++
      return true
    }
  )
  call
    .mockResolvedValueOnce({ ...capability, apiKey: false, fileWrite: false })
    .mockResolvedValueOnce({ ...capability, apiKey: false })
  const body = new FormData()
  body.append('image', new File(['image'], 'photo.png'))

  const response = await cloudWriteRequest('/api/upload/image', {
    method: 'POST',
    body
  })

  expect(response.status).toBe(409)
  expect(upload).not.toHaveBeenCalled()
})

it.for(['cancelling the request', 'switching workflows'])(
  'does not retry a throttled upload after %s',
  async (reason) => {
    vi.useFakeTimers()
    onTestFinished(() => vi.useRealTimers())
    upload.mockRejectedValueOnce({ code: 'rate_limited' })
    const controller = new AbortController()
    const body = new FormData()
    body.append('image', new File(['image'], 'photo.png'))
    const result = cloudWriteRequest('/api/upload/image', {
      method: 'POST',
      body,
      signal: controller.signal
    })

    await vi.advanceTimersByTimeAsync(0)
    expect(upload).toHaveBeenCalledOnce()

    if (reason === 'cancelling the request') {
      controller.abort()
      await Promise.all([
        expect(result).rejects.toHaveProperty('name', 'AbortError'),
        vi.advanceTimersByTimeAsync(1000)
      ])
    } else {
      inputEpoch.value++
      await Promise.all([
        expect(result).resolves.toHaveProperty('status', 409),
        vi.advanceTimersByTimeAsync(1000)
      ])
    }
    expect(upload).toHaveBeenCalledOnce()
  }
)

it('does not send the selected image under a different identity after consent', async () => {
  outputAuthMode.value = 'account'
  vi.spyOn(desktopSession, 'requestDesktopHostSignIn').mockImplementation(
    async () => {
      outputAuthMode.value = 'api'
      outputIdentity.value = 'different-account'
      return true
    }
  )
  call.mockResolvedValueOnce({ ...capability, apiKey: false, fileWrite: false })
  const body = new FormData()
  body.append('image', new File(['image'], 'photo.png'))

  const response = await cloudWriteRequest('/api/upload/image', {
    method: 'POST',
    body
  })

  expect(response.status).toBe(409)
  expect(upload).not.toHaveBeenCalled()
})

it('never reuses a retired identity generation after A to B to A', () => {
  const previous = resourceSessionKey()
  outputIdentity.value = 'key-2'
  outputIdentity.value = 'key-1'
  expect(resourceSessionKey()).not.toBe(previous)
})
