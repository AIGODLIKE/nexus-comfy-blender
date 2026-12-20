import { expect, it } from 'vitest'

import { createAppRouter } from '@/router'

it('takes its base path from the URL at construction rather than at import', async () => {
  window.history.replaceState(null, '', '/ComfyUI/')

  const router = await createAppRouter()

  expect(router.options.history.base).toBe('/ComfyUI')
})

it('keeps the hosted HTML document path unchanged when navigating', async () => {
  window.history.replaceState(null, '', '/web/editor/index.html')
  const router = await createAppRouter()
  await router.push('/user-select')
  expect(window.location.pathname).toBe('/web/editor/index.html')
  expect(window.location.hash).toBe('#/user-select')
})
