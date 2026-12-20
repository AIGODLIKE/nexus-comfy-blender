import { render, screen } from '@testing-library/vue'
import userEvent from '@testing-library/user-event'
import { nextTick } from 'vue'
import { expect, it, onTestFinished, vi } from 'vitest'

import { i18n } from '@/i18n'
import { outputConnected, outputRunning } from '@/nexus/outputSession'
import { registerNexusExecution } from '@/nexus/execution'

import ComfyRunButton from './ComfyRunButton.vue'

it('keeps cloud execution disabled while the editor has no cloud connection', () => {
  render(ComfyRunButton, { global: { plugins: [i18n] } })
  expect(screen.getByRole('button')).toBeDisabled()
  expect(screen.getByRole('button')).toHaveAttribute(
    'title',
    i18n.global.t('nexus.notConnected')
  )
})

it('requests Blender output execution only when connected and idle', async () => {
  const run = vi.fn(async () => {})
  const release = registerNexusExecution({
    run,
    cancel: vi.fn(),
    refresh: vi.fn()
  })
  onTestFinished(() => {
    release()
    outputConnected.value = false
    outputRunning.value = false
  })
  outputConnected.value = true
  render(ComfyRunButton, { global: { plugins: [i18n] } })
  const button = screen.getByRole('button')
  expect(button).toBeEnabled()
  await userEvent.setup().click(button)
  expect(run).toHaveBeenCalledOnce()
  outputRunning.value = true
  await nextTick()
  expect(button).toBeDisabled()
  await userEvent.setup().click(button)
  expect(run).toHaveBeenCalledOnce()
})
