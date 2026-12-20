import { afterEach, describe, expect, it, vi } from 'vitest'

import { api } from '@/scripts/api'

import { ensureNexusExecutionSocket } from './execution'

function fakeSocket(readyState: number): WebSocket {
  const target = new EventTarget()
  return Object.assign(target, { readyState }) as unknown as WebSocket
}

describe('ensureNexusExecutionSocket', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    api.socket = null
    api.clientId = undefined
  })

  it('reconnects immediately when the current socket is closed or closing', async () => {
    const stale = fakeSocket(WebSocket.CLOSED)
    const fresh = fakeSocket(WebSocket.CONNECTING)
    api.socket = stale
    api.clientId = undefined

    const init = vi.spyOn(api, 'init').mockResolvedValue(undefined)
    const reconnect = vi.spyOn(api, 'reconnectSocket').mockImplementation(async () => {
      api.socket = fresh
      queueMicrotask(() => {
        Object.defineProperty(fresh, 'readyState', { value: WebSocket.OPEN })
        api.clientId = 'client-fresh'
        api.dispatchEvent(new CustomEvent('status'))
      })
    })

    await expect(ensureNexusExecutionSocket()).resolves.toBe(true)
    expect(reconnect).toHaveBeenCalledOnce()
    expect(init).not.toHaveBeenCalled()
  })

  it('returns false immediately instead of waiting 15s when the socket remains closed', async () => {
    vi.useFakeTimers()
    try {
      const dead = fakeSocket(WebSocket.CLOSED)
      api.socket = dead
      api.clientId = undefined
      vi.spyOn(api, 'reconnectSocket').mockResolvedValue(undefined)

      const result = await ensureNexusExecutionSocket()
      expect(result).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })
})
