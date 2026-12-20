import { assert, describe, expect, it } from 'vitest'
import { reactive } from 'vue'

import {
  LGraph,
  LGraphNode,
  LGraphEventMode
} from '@/lib/litegraph/src/litegraph'
import {
  zComfyWorkflow,
  zComfyWorkflow1
} from '@/platform/workflow/validation/schemas/workflowSchema'
import { graphToPrompt } from '@/utils/executionUtil'

import {
  OUTPUT_NODE,
  MEDIA_TYPES,
  convertBlenderOutputs,
  offlineSavers
} from './outputWorkflow'

function fixture(type: string, usage: string) {
  const graph = new LGraph()
  const source = new LGraphNode('Generator')
  source.type = 'Generator'
  source.comfyClass = 'Generator'
  source.addOutput('media', type)
  graph.add(source)
  const output = addOutput(graph, type, usage)
  source.connect(0, output, 0)
  return { graph, source, output }
}

function addOutput(graph: LGraph, type: string, usage: string) {
  const output = new LGraphNode(OUTPUT_NODE)
  output.type = OUTPUT_NODE
  output.comfyClass = OUTPUT_NODE
  output.addInput('media', type)
  output.addWidget('text', 'usage', usage, () => undefined)
  output.addWidget('text', 'object', 'private-object', () => undefined)
  output.addWidget('text', 'collection', 'private-collection', () => undefined)
  output.addWidget('number', 'frame', 3, () => undefined)
  output.addWidget('number', 'channel', 2, () => undefined)
  graph.add(output)
  return output
}

describe('Blender output conversion', () => {
  it.for([
    {
      name: 'workflow and input arrays',
      serializeWidgets: true,
      includeWorkflow: true,
      expectedWidgets: [[{ label: '图层', weights: [0.25, 0.75] }]]
    },
    {
      name: 'execution input arrays',
      serializeWidgets: false,
      includeWorkflow: false,
      expectedWidgets: undefined
    }
  ])(
    'copies reactive $name without changing their values or sharing canvas state',
    async ({ serializeWidgets, includeWorkflow, expectedWidgets }) => {
      const { graph, source } = fixture('IMAGE', 'reference')
      const value = reactive([{ label: '图层', weights: [0.25, 0.75] }])
      source.serialize_widgets = serializeWidgets
      source.addWidget('custom', 'layers', value, () => undefined)
      const exported = await graphToPrompt(graph)

      const result = convertBlenderOutputs(
        exported.workflow,
        exported.output,
        offlineSavers,
        { includeWorkflow }
      )

      assert(result.ok)
      expect(value).toEqual([{ label: '图层', weights: [0.25, 0.75] }])
      value[0].weights[0] = 99
      expect(result.prompt[String(source.id)].inputs.layers).toEqual({
        __value__: [{ label: '图层', weights: [0.25, 0.75] }]
      })
      expect(
        result.workflow.nodes.find(
          (node) => String(node.id) === String(source.id)
        )?.widgets_values
      ).toEqual(expectedWidgets)
    }
  )

  it.for([
    ['IMAGE', 'reference', 'SaveImage', 'images'],
    ['VIDEO', 'sequence', 'SaveVideo', 'video'],
    ['AUDIO', 'sequence', 'SaveAudio', 'audio'],
    ['MESH', 'collection', 'SaveGLB', 'mesh']
  ])(
    'converts %s without exposing local settings or changing the canvas',
    async ([type, usage, saver, input]) => {
      const { graph, source, output } = fixture(type, usage)
      const exported = await graphToPrompt(graph)
      const localNode = exported.workflow.nodes.find(
        (node) => node.type === OUTPUT_NODE
      )
      if (localNode)
        localNode.widgets_values_named = {
          object: 'private-object',
          collection: 'private-collection'
        }
      const original = structuredClone(exported)
      const result = convertBlenderOutputs(
        exported.workflow,
        exported.output,
        offlineSavers
      )
      expect(result.ok).toBe(true)
      if (!result.ok) return
      expect(result.prompt[String(output.id)]).toMatchObject({
        class_type: saver,
        inputs: { [input]: [String(source.id), 0] }
      })
      expect(JSON.stringify(result.prompt)).not.toContain('private-')
      expect(JSON.stringify(result.workflow)).not.toContain('private-')
      expect(
        result.workflow.nodes.find((n) => String(n.id) === String(output.id))
          ?.type
      ).toBe(saver)
      expect(exported).toEqual(original)
    }
  )

  it('rejects missing cloud savers before submission', async () => {
    const { graph } = fixture('IMAGE', 'reference')
    const exported = await graphToPrompt(graph)
    expect(
      convertBlenderOutputs(exported.workflow, exported.output, {})
    ).toEqual({ ok: false, reason: 'outputUnsupported' })
  })

  it('uses the cloud dynamic video format schema when constructing saver inputs', async () => {
    const { graph, output } = fixture('VIDEO', 'sequence')
    const exported = await graphToPrompt(graph)
    const result = convertBlenderOutputs(exported.workflow, exported.output, {
      SaveVideo: {
        output_node: true,
        input: {
          required: {
            video: ['VIDEO', {}],
            filename_prefix: ['STRING', { default: 'video/ComfyUI' }],
            format: [
              'COMFY_DYNAMICCOMBO_V3',
              {
                options: [
                  {
                    key: 'mp4',
                    inputs: {
                      required: {
                        codec: [['h264', 'av1'], { default: 'h264' }]
                      }
                    }
                  }
                ]
              }
            ]
          }
        }
      }
    })
    expect(result.ok).toBe(true)
    if (!result.ok) return
    expect(result.prompt[String(output.id)].inputs).toMatchObject({
      format: 'mp4',
      'format.codec': 'h264',
      filename_prefix: 'NexusComfy'
    })
  })

  it('omits muted outputs from execution while retaining a compatible saved node', async () => {
    const { graph, output } = fixture('IMAGE', 'reference')
    output.mode = LGraphEventMode.NEVER
    const exported = await graphToPrompt(graph)
    const result = convertBlenderOutputs(
      exported.workflow,
      exported.output,
      offlineSavers
    )
    expect(result.ok).toBe(true)
    if (!result.ok) return
    expect(result.prompt[String(output.id)]).toBeUndefined()
    expect(
      result.workflow.nodes.find((n) => String(n.id) === String(output.id))
        ?.type
    ).toBe('SaveImage')
  })

  it('keeps multiple outputs distinct', async () => {
    const { graph, output, source } = fixture('IMAGE', 'reference')
    const second = addOutput(graph, 'IMAGE', 'reference')
    source.connect(0, second, 0)
    const exported = await graphToPrompt(graph)
    const result = convertBlenderOutputs(
      exported.workflow,
      exported.output,
      offlineSavers
    )
    expect(result.ok).toBe(true)
    if (!result.ok) return
    expect(
      Object.keys(result.prompt).filter(
        (id) => result.prompt[id].class_type === 'SaveImage'
      )
    ).toEqual([String(output.id), String(second.id)])
  })

  it('runs a connected output even if another muted output is disconnected', async () => {
    const { graph } = fixture('IMAGE', 'reference')
    const muted = addOutput(graph, MEDIA_TYPES, 'reference')
    muted.mode = LGraphEventMode.NEVER
    const exported = await graphToPrompt(graph)
    const result = convertBlenderOutputs(
      exported.workflow,
      exported.output,
      offlineSavers,
      { includeWorkflow: false }
    )
    expect(result.ok).toBe(true)
    if (!result.ok) return
    expect(
      Object.values(result.prompt).filter(
        (node) => node.class_type === 'SaveImage'
      )
    ).toHaveLength(1)
  })

  it('ignores an unconnected Blender output without changing the saved canvas', async () => {
    const { graph, output } = fixture('IMAGE', 'reference')
    const unused = addOutput(graph, MEDIA_TYPES, 'reference')
    unused.addInput('collection', 'STRING')
    const metadata = new LGraphNode('Text')
    metadata.type = metadata.comfyClass = 'Text'
    metadata.addOutput('text', 'STRING')
    graph.add(metadata)
    metadata.connect(0, unused, 1)
    const exported = await graphToPrompt(graph)
    const original = structuredClone(exported)
    const result = convertBlenderOutputs(
      exported.workflow,
      exported.output,
      offlineSavers
    )
    expect(result.ok).toBe(true)
    if (!result.ok) return
    expect(result.prompt[String(output.id)].class_type).toBe('SaveImage')
    expect(result.prompt[String(unused.id)]).toBeUndefined()
    expect(result.workflow.nodes.map((node) => String(node.id))).not.toContain(
      String(unused.id)
    )
    expect(result.workflow.links).toHaveLength(1)
    expect(result.workflow.nodes.map((node) => String(node.id))).toContain(
      String(metadata.id)
    )
    expect(
      result.workflow.nodes.find(
        (node) => String(node.id) === String(metadata.id)
      )?.outputs?.[0].links ?? []
    ).toEqual([])
    expect(exported).toEqual(original)
  })
})

it('converts a Blender output inside a subgraph', async () => {
  const { graph, source, output } = fixture('IMAGE', 'reference')
  const exported = await graphToPrompt(graph)
  const definitionId = crypto.randomUUID()
  const workflow = zComfyWorkflow.parse({
    ...exported.workflow,
    nodes: [{ ...exported.workflow.nodes[0], id: '100', type: definitionId }],
    definitions: {
      subgraphs: [
        zComfyWorkflow1.parse({
          id: definitionId,
          version: 1,
          revision: 0,
          state: {
            lastNodeId: 2,
            lastLinkId: 1,
            lastGroupId: 0,
            lastRerouteId: 0
          },
          nodes: exported.workflow.nodes,
          links: [],
          name: 'Nested output',
          inputNode: { id: -10, bounding: [0, 0, 10, 10] },
          outputNode: { id: -20, bounding: [0, 0, 10, 10] }
        })
      ]
    }
  })
  const prompt = {
    [`100:${source.id}`]: exported.output[String(source.id)],
    [`100:${output.id}`]: {
      ...exported.output[String(output.id)],
      inputs: {
        ...exported.output[String(output.id)].inputs,
        media: [`100:${source.id}`, 0]
      }
    }
  }
  assert(workflow.definitions)
  workflow.definitions = reactive(workflow.definitions)
  const result = convertBlenderOutputs(workflow, prompt, offlineSavers)
  expect(result.ok).toBe(true)
  if (!result.ok) return
  expect(result.prompt[`100:${output.id}`].class_type).toBe('SaveImage')
  expect(
    Object.values(result.prompt).some((n) => n.class_type === OUTPUT_NODE)
  ).toBe(false)
  expect(JSON.stringify(result.workflow)).not.toContain(OUTPUT_NODE)
})
