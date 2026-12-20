import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { afterEach, expect, it, vi } from 'vitest'

const hostScript = readFileSync('public/nexus/host.js', 'utf8')

afterEach(() => {
  document.body.inert = false
  document.body.replaceChildren()
})

it('prevents duplicate close requests during confirmation and edits during saving', async () => {
  const button = document.createElement('button')
  button.id = 'close'
  document.body.append(button)
  let completeSave: (saved: boolean) => void = () => undefined
  const pending = new Promise<boolean>((resolve) => {
    completeSave = resolve
  })
  const flush = vi.fn(() => pending)
  const canClose = vi.fn(async () => true)
  const close = vi.fn(async () => ({}))
  const control = vi.fn(async () => ({ closed: true }))
  runInNewContext(hostScript, {
    document,
    window: {
      canCloseNexusInputs: canClose,
      flushNexusStorage: flush,
      acquireNexusWebUI: () => ({
        action: { call: control },
        window: { close }
      })
    }
  })
  button.click()
  button.click()
  expect(canClose).toHaveBeenCalledTimes(1)
  expect(document.body.inert).toBe(false)
  expect(button.disabled).toBe(true)
  await vi.waitFor(() => expect(document.body.inert).toBe(true))
  expect(flush).toHaveBeenCalledTimes(1)
  expect(close).not.toHaveBeenCalled()
  completeSave(false)
  await vi.waitFor(() => expect(button.disabled).toBe(false))
  expect(document.body.inert).toBe(false)
  expect(close).not.toHaveBeenCalled()
  flush.mockResolvedValue(true)
  button.click()
  await vi.waitFor(() => expect(close).toHaveBeenCalledTimes(1))
  expect(control).toHaveBeenCalledWith('plugin.nexus_comfy.storage_control', {
    command: 'closing'
  })
})

it('allows retrying after a refused close', async () => {
  const button = document.createElement('button')
  button.id = 'close'
  document.body.append(button)
  const close = vi
    .fn(async () => ({}))
    .mockRejectedValueOnce(new Error('close refused'))
  runInNewContext(hostScript, {
    document,
    window: {
      flushNexusStorage: async () => true,
      acquireNexusWebUI: () => ({
        action: { call: async () => ({ closed: true }) },
        window: { close }
      })
    }
  })
  button.click()
  await vi.waitFor(() => expect(button.disabled).toBe(false))
  expect(document.body.inert).toBe(false)
  expect(button.title).toBe('关闭失败：close refused')
  button.click()
  await vi.waitFor(() => expect(close).toHaveBeenCalledTimes(2))
})
