import { expect, it, vi } from 'vitest'

import { createMockLoadedWorkflow } from '@/utils/__tests__/litegraphTestUtils'
import { useWorkflowStore } from '@/platform/workflow/management/stores/workflowStore'
import * as session from './cloudSession'
import { createNexusAgentWorkflow } from './agentTransport'

vi.mock(import('./cloudSession'), { spy: true })

function workflow() {
  return createMockLoadedWorkflow({
    path: 'workflows/local.json',
    filename: 'Local',
    initialMode: 'graph',
    activeState: { version: 0.4, nodes: [] }
  })
}

function created() {
  return Response.json(
    {
      id: 'own-cloud',
      latest_version: 1,
      created_by: 'account',
      created_at: '2026-11-03T00:00:00Z',
      updated_at: '2026-11-03T00:00:00Z'
    },
    { status: 201 }
  )
}

it('creates a separate cloud workflow from the current local canvas snapshot', async () => {
  const local = workflow()
  useWorkflowStore().activeWorkflow = local
  vi.mocked(session.cloudWriteRequest).mockResolvedValue(created())

  expect(await createNexusAgentWorkflow(local)).toEqual({
    ok: true,
    id: 'own-cloud'
  })

  expect(local.changeTracker.prepareForSave).toHaveBeenCalledOnce()
  expect(session.cloudWriteRequest).toHaveBeenCalledExactlyOnceWith(
    '/api/workflows',
    {
      method: 'POST',
      body: JSON.stringify({
        default_view: 'workflow',
        name: 'Local',
        workflow_json: local.activeState
      })
    }
  )
})

it('does not retry an unconfirmed creation or turn it into a successful binding', async () => {
  vi.mocked(session.cloudWriteRequest).mockResolvedValue(
    Response.json({ error: 'creation unconfirmed' }, { status: 502 })
  )
  await expect(createNexusAgentWorkflow(workflow())).resolves.toEqual({
    ok: false,
    message: 'creation unconfirmed'
  })
  expect(session.cloudWriteRequest).toHaveBeenCalledOnce()
})

it('does not return a binding after the cloud identity changes during creation', async () => {
  vi.mocked(session.resourceSessionKey)
    .mockReturnValueOnce('previous')
    .mockReturnValueOnce('current')
  vi.mocked(session.cloudWriteRequest).mockResolvedValue(created())
  await expect(createNexusAgentWorkflow(workflow())).resolves.toMatchObject({
    ok: false
  })
})
