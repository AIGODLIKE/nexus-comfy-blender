import { expect, it, vi } from 'vitest'

import { fetchTemplate } from '@/nexus/templateTransport'
import { api } from '@/scripts/api'

import { useWorkflowTemplatesStore } from './workflowTemplatesStore'

vi.mock(import('@/nexus/templateTransport'))

it('shares the initial template listing and displays it before the logos arrive', async () => {
  vi.spyOn(api, 'getWorkflowTemplates').mockResolvedValue({})
  const list = vi.spyOn(api, 'getCoreWorkflowTemplates').mockResolvedValue([
    {
      moduleName: 'default',
      title: 'Image',
      templates: [
        {
          name: 'example',
          mediaType: 'image',
          mediaSubtype: 'png',
          description: ''
        }
      ]
    }
  ])
  const logos = Promise.withResolvers<Response>()
  vi.mocked(fetchTemplate).mockReturnValue(logos.promise)
  const store = useWorkflowTemplatesStore()
  const first = store.loadWorkflowTemplates()
  const second = store.loadWorkflowTemplates()
  try {
    await vi.waitFor(() =>
      expect(store.knownTemplateNames.has('example')).toBe(true)
    )
    await Promise.all([first, second])
    expect(list).toHaveBeenCalledOnce()
    expect(store.isLoaded).toBe(true)
    expect(store.getLogoUrl('provider')).toBe('')
    expect(fetchTemplate).toHaveBeenCalledOnce()
  } finally {
    logos.resolve(Response.json({ provider: 'logo.png' }))
  }
  await vi.waitFor(() =>
    expect(store.getLogoUrl('provider')).toContain('logo.png')
  )
})
