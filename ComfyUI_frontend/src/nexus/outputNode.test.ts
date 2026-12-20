import { expect, it, onTestFinished, vi } from 'vitest'
import { enableSubgraphNodeCreation } from '@/lib/litegraph/src/subgraph/__fixtures__/subgraphHelpers'

import { i18n } from '@/i18n'
import { app } from '@/scripts/app'
import { graphToPrompt } from '@/utils/executionUtil'
import type { IContextMenuValue } from '@/lib/litegraph/src/types/contextMenu'
import { ComfyNodeDefImpl } from '@/core/graph/nodeDef/ComfyNodeDefImpl'
import { LiteGraph, LGraph } from '@/lib/litegraph/src/litegraph'
import { useExtensionService } from '@/services/extensionService'
import { useLitegraphService } from '@/services/litegraphService'
import { NodeSearchService } from '@/services/nodeSearchService'

import { blenderOutputExtension } from './outputNode'
import { outputImportRequest } from './outputSession'
import {
  OUTPUT_NODE,
  outputDefinition,
  convertBlenderOutputs,
  offlineSavers
} from './outputWorkflow'

vi.mock(import('@/scripts/app'))

it.for([1, 2])(
  'converts an output reached through %s subgraph boundaries',
  async (depth) => {
    onTestFinished(
      useExtensionService().registerExtension(blenderOutputExtension)
    )
    await useLitegraphService().registerNodeDef(OUTPUT_NODE, outputDefinition)
    await useLitegraphService().registerNodeDef('BoundarySource', {
      name: 'BoundarySource',
      display_name: 'Source',
      category: 'test',
      python_module: 'nodes',
      description: '',
      input: {},
      output: ['IMAGE'],
      output_name: ['IMAGE'],
      output_node: false
    })
    const graph = new LGraph()
    onTestFinished(enableSubgraphNodeCreation(graph))
    const source = LiteGraph.createNode('BoundarySource')
    const output = LiteGraph.createNode(OUTPUT_NODE)
    expect(source).not.toBeNull()
    expect(output).not.toBeNull()
    if (!source || !output) return
    graph.add(source)
    graph.add(output)
    source.connect(0, output, 0)
    const inner = graph.convertToSubgraph(new Set([output])).node
    if (depth === 2) graph.convertToSubgraph(new Set([inner]))
    const exported = await graphToPrompt(graph)
    const result = convertBlenderOutputs(
      exported.workflow,
      exported.output,
      offlineSavers
    )
    expect(result.ok).toBe(true)
    if (!result.ok) return
    expect(
      Object.values(result.prompt).filter(
        (node) => node.class_type === 'SaveImage'
      )
    ).toHaveLength(1)
    expect(JSON.stringify(result.workflow)).not.toContain(OUTPUT_NODE)
  }
)

it('registers a searchable output node, connects it, and persists its import use', async () => {
  outputImportRequest.value = null
  const dispose = useExtensionService().registerExtension(
    blenderOutputExtension
  )
  onTestFinished(dispose)
  await useLitegraphService().registerNodeDef(OUTPUT_NODE, outputDefinition)
  await useLitegraphService().registerNodeDef('OutputTestSource', {
    name: 'OutputTestSource',
    display_name: 'OutputTestSource',
    category: 'test',
    python_module: 'nodes',
    description: '',
    input: {},
    output: ['IMAGE', 'AUDIO'],
    output_name: ['IMAGE', 'AUDIO'],
    output_node: false
  })
  const search = new NodeSearchService([new ComfyNodeDefImpl(outputDefinition)])
  expect(search.searchNode('Blender').map((n) => n.name)).toContain(OUTPUT_NODE)
  expect(new ComfyNodeDefImpl(outputDefinition).inputTypes).toEqual(
    expect.arrayContaining(['IMAGE', 'VIDEO', 'AUDIO', 'MESH'])
  )
  const graph = new LGraph()
  const source = LiteGraph.createNode('OutputTestSource')
  expect(source).not.toBeNull()
  if (!source) return
  graph.add(source)
  const options: (IContextMenuValue | null)[] = []
  source.getExtraMenuOptions?.(app.canvas, options)
  const submenu = options.find(
    (item) => item?.content === i18n.global.t('nexus.connectOutput')
  )?.submenu
  const choice = submenu?.options.find(
    (item) => typeof item === 'object' && item?.content === 'AUDIO'
  )
  if (choice && typeof choice !== 'string')
    await choice.callback?.call(document.createElement('div'))
  const output = graph.nodes.find((node) => node.type === OUTPUT_NODE)
  expect(output?.getInputNode(0)).toBe(source)
  expect(output?.widgets?.find((w) => w.name === 'usage')?.value).toBe(
    'sequence'
  )
  expect(
    output?.widgets?.find((w) => w.name === 'object')?.options.hidden
  ).toBe(true)
  expect(
    output?.widgets?.find((w) => w.name === 'channel')?.options.hidden
  ).toBe(false)
  if (output) {
    expect(source.connect(0, output, 0)).toBeTruthy()
    expect(output.widgets?.find((w) => w.name === 'usage')?.value).toBe(
      'reference'
    )
    expect(source.connect(1, output, 0)).toBeTruthy()
    expect(output.widgets?.find((w) => w.name === 'usage')?.value).toBe(
      'sequence'
    )
  }
  const exported = await graphToPrompt(graph)
  const converted = convertBlenderOutputs(
    exported.workflow,
    exported.output,
    offlineSavers
  )
  expect(converted.ok).toBe(true)
  if (converted.ok)
    expect(converted.prompt[String(output?.id)]).toMatchObject({
      class_type: 'SaveAudio',
      inputs: { audio: [String(source.id), 1] }
    })
  const saved = graph.serialize()
  const button = output?.widgets?.find(
    (widget) => widget.name === 'nexus_import_existing'
  )
  expect(button).toMatchObject({
    type: 'button',
    serialize: false,
    label: i18n.global.t('nexus.importExisting')
  })
  expect(outputImportRequest.value).toBeNull()
  button?.callback?.(button.value)
  expect(outputImportRequest.value).toEqual({ node: output })
  expect(JSON.stringify(converted.ok && converted.prompt)).not.toContain(
    'nexus_import_existing'
  )
  const restored = new LGraph()
  restored.configure(saved)
  const restoredOutput = restored.nodes.find((n) => n.type === OUTPUT_NODE)
  expect(outputImportRequest.value).toEqual({ node: output })
  expect(restoredOutput?.getInputNode(0)?.type).toBe('OutputTestSource')
  expect(restoredOutput?.widgets?.find((w) => w.name === 'usage')?.value).toBe(
    'sequence'
  )
})
