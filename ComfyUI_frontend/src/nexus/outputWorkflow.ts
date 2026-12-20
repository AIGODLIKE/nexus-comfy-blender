import { cloneDeep } from 'es-toolkit'
import { z } from 'zod'

import { zComfyNodeDef, zDynamicComboInputSpec } from '@/schemas/nodeDefSchema'
import type { ResultItem } from '@/platform/remote/comfyui/execution/types'
import type { WidgetValue } from '@/types/widgetValue'
import { zComfyWorkflow1 } from '@/platform/workflow/validation/schemas/workflowSchema'
import type { ComfyNodeDef } from '@/schemas/nodeDefSchema'
import type {
  ComfyApiWorkflow,
  ComfyWorkflowJSON
} from '@/platform/workflow/validation/schemas/workflowSchema'

export function matchesResultFile(
  file: { asset: string; name: string },
  result: Pick<ResultItem, 'asset_id' | 'id' | 'filename' | 'subfolder'>
) {
  const asset = result.asset_id || result.id
  return asset
    ? file.asset === asset
    : !!result.filename &&
        file.name ===
          [result.subfolder, result.filename].filter(Boolean).join('/')
}

export const OUTPUT_NODE = 'NexusBlenderOutput'
export const OUTPUT_STATE_WIDGET = 'nexus_state'
export const MEDIA_TYPES =
  'IMAGE,VIDEO,AUDIO,MESH,FILE_3D_GLB,FILE_3D_GLTF,FILE_3D'
export const mediaByType: Partial<
  Record<string, 'image' | 'video' | 'audio' | 'model'>
> = {
  IMAGE: 'image',
  VIDEO: 'video',
  AUDIO: 'audio',
  MESH: 'model',
  FILE_3D_GLB: 'model',
  FILE_3D_GLTF: 'model',
  FILE_3D: 'model'
}
export const usages = {
  image: ['reference', 'plane', 'material'],
  video: ['sequence', 'material'],
  audio: ['sequence'],
  model: ['collection']
}
export const outputDefinition: ComfyNodeDef = {
  name: OUTPUT_NODE,
  display_name: '输出到 Blender',
  search_aliases: ['Blender', '输出到 Blender', '导入 Blender'],
  category: 'Blender',
  python_module: 'custom_nodes.nexus_comfy',
  description: 'Blender',
  input: {
    required: {
      media: [MEDIA_TYPES, {}],
      usage: [
        ['reference', 'plane', 'material', 'collection', 'sequence'],
        { default: 'reference' }
      ],
      object: ['STRING', { default: '' }],
      collection: ['STRING', { default: '' }],
      frame: ['INT', { default: 1, min: -1048574, max: 1048574 }],
      channel: ['INT', { default: 1, min: 1, max: 128 }]
    }
  },
  output: [],
  output_name: [],
  output_is_list: [],
  output_node: true
}

export const offlineSavers: Record<string, ComfyNodeDef> = Object.fromEntries(
  [
    ['SaveImage', 'images', 'IMAGE'],
    ['SaveVideo', 'video', 'VIDEO'],
    ['SaveAudio', 'audio', 'AUDIO'],
    ['SaveGLB', 'mesh', 'MESH']
  ].map(([name, input, type]) => [
    name,
    zComfyNodeDef.parse({
      name,
      display_name: name,
      description: '',
      category: 'output',
      python_module: 'comfy',
      input: {
        required: {
          [input]: [
            name === 'SaveGLB' ? 'MESH,FILE_3D_GLB,FILE_3D_GLTF,FILE_3D' : type,
            {}
          ],
          filename_prefix: ['STRING', { default: 'NexusComfy' }],
          ...(name === 'SaveVideo'
            ? {
                format: [['auto', 'mp4', 'webm'], { default: 'auto' }],
                codec: [['auto', 'h264'], { default: 'auto' }]
              }
            : {})
        }
      },
      output:
        name === 'SaveVideo'
          ? ['VIDEO']
          : name === 'SaveAudio'
            ? ['AUDIO']
            : [],
      output_node: true
    })
  ])
)

const saverByMedia = {
  image: 'SaveImage',
  video: 'SaveVideo',
  audio: 'SaveAudio',
  model: 'SaveGLB'
}
const optionsSchema = z.object({
  usage: z.string(),
  object: z.string().default(''),
  collection: z.string().default(''),
  frame: z.number().int().min(-1048574).max(1048574).default(1),
  channel: z.number().int().min(1).max(128).default(1)
})
const definitionSchema = z.object({
  output_node: z.literal(true),
  output: z.array(z.string()).default([]),
  output_name: z.array(z.string()).optional(),
  input: z.object({ required: z.record(z.string(), z.array(z.unknown())) })
})
type BlenderOutput = z.infer<typeof optionsSchema> & {
  node: string
  media: 'image' | 'video' | 'audio' | 'model'
}

type OutputSource = {
  node: string
  slot: number
  media: BlenderOutput['media']
}

type Saver = {
  name: string
  input: string
  values: Record<string, unknown>
  widgets: WidgetValue[]
  outputs: NonNullable<ComfyWorkflowJSON['nodes'][number]['outputs']>
}

function saverFor(
  type: string,
  definitions: Record<string, unknown>
): Saver | undefined {
  const media = mediaByType[type]
  if (!media) return
  const name = saverByMedia[media]
  const parsed = definitionSchema.safeParse(definitions[name])
  if (!parsed.success) return
  const values: Record<string, unknown> = {}
  const widgets: WidgetValue[] = []
  let input: string | undefined
  const addDefault = (key: string, spec: unknown[]): boolean => {
    const dynamic = zDynamicComboInputSpec.safeParse(spec)
    if (dynamic.success) {
      if (dynamic.data[1].options.length === 0) return false
      const selected = dynamic.data[1].options[0]
      values[key] = selected.key
      widgets.push(selected.key)
      return Object.entries(selected.inputs.required ?? {}).every(
        ([child, childSpec]) => addDefault(`${key}.${child}`, childSpec)
      )
    }
    const config = z
      .object({
        default: z
          .union([
            z.string(),
            z.number(),
            z.boolean(),
            z.record(z.string(), z.unknown()),
            z.null()
          ])
          .optional()
      })
      .safeParse(spec[1])
    const choices = z
      .array(z.union([z.string(), z.number(), z.boolean()]))
      .safeParse(spec[0])
    const value =
      key === 'filename_prefix'
        ? 'NexusComfy'
        : config.success && config.data.default !== undefined
          ? config.data.default
          : choices.success
            ? choices.data[0]
            : undefined
    if (value === undefined) return false
    values[key] = value
    widgets.push(value)
    return true
  }
  for (const [key, spec] of Object.entries(parsed.data.input.required)) {
    if (typeof spec[0] === 'string' && spec[0].split(',').includes(type)) {
      if (input) return
      input = key
      continue
    }
    if (!addDefault(key, spec)) return
  }
  return input
    ? {
        name,
        input,
        values,
        widgets,
        outputs: parsed.data.output.map((type, index) => ({
          name: parsed.data.output_name?.[index] ?? type,
          type,
          links: []
        }))
      }
    : undefined
}

export function resultSources(
  workflow: ComfyWorkflowJSON,
  prompt: ComfyApiWorkflow
) {
  const sources: Record<string, { node: string; slot: number; media: string }> =
    {}
  for (const [node, value] of Object.entries(prompt)) {
    const mediaInputs = Object.values(value.inputs).flatMap((input) => {
      const link = z
        .tuple([z.string(), z.number().int().nonnegative()])
        .safeParse(input)
      if (!link.success) return []
      const [source, slot] = link.data
      const media = mediaByType[findOutputType(workflow, source, slot) ?? '']
      return media ? [{ node: source, slot, media }] : []
    })
    if (mediaInputs.length === 1) sources[node] = mediaInputs[0]
  }
  return sources
}

export function convertBlenderOutputs(
  workflow: ComfyWorkflowJSON,
  prompt: ComfyApiWorkflow,
  definitions: Record<string, unknown>,
  { includeWorkflow = true }: { includeWorkflow?: boolean } = {}
):
  | {
      ok: true
      workflow: ComfyWorkflowJSON
      prompt: ComfyApiWorkflow
    }
  | { ok: false; reason: string } {
  const saved = cloneDeep(workflow)
  const converted = cloneDeep(prompt)
  for (const [id, node] of Object.entries(converted)) {
    if (node.class_type !== OUTPUT_NODE) continue
    if (node.inputs.media === undefined) {
      delete converted[id]
      continue
    }
    const selection = selectOutputSource(saved, converted, id)
    if (!selection.ok) return selection
    const { source, type } = selection
    const saver = saverFor(type, definitions)
    if (!saver) return { ok: false, reason: 'outputUnsupported' }
    converted[id] = {
      class_type: saver.name,
      inputs: { ...saver.values, [saver.input]: [source.node, source.slot] }
    }
  }
  if (!includeWorkflow) return { ok: true, workflow: saved, prompt: converted }
  const rewrite = (graph: {
    nodes: ComfyWorkflowJSON['nodes']
    links?: ComfyWorkflowJSON['links']
    definitions?: ComfyWorkflowJSON['definitions']
  }) => {
    const ignoredLinks = new Set<number>()
    graph.nodes = graph.nodes.filter((node) => {
      if (node.type !== OUTPUT_NODE) return true
      const connected = node.inputs?.some(
        (input) => input.name === 'media' && input.link != null
      )
      for (const input of node.inputs ?? []) {
        if ((input.name !== 'media' || !connected) && input.link != null)
          ignoredLinks.add(input.link)
      }
      return connected
    })
    const links = graph.links
    if (links && ignoredLinks.size) {
      for (let index = links.length - 1; index >= 0; index--) {
        const link = links[index]
        if (ignoredLinks.has(Array.isArray(link) ? link[0] : link.id))
          links.splice(index, 1)
      }
    }
    for (const node of graph.nodes) {
      for (const output of node.outputs ?? [])
        if (output.links)
          output.links = output.links.filter((link) => !ignoredLinks.has(link))
      if (node.type !== OUTPUT_NODE) continue
      const type =
        typeof node.inputs?.[0]?.type === 'string' &&
        node.inputs[0].type !== MEDIA_TYPES
          ? node.inputs[0].type
          : findLinkedType(graph, node.inputs?.[0]?.link)
      const saver = saverFor(type ?? '', definitions)
      if (!saver) return false
      node.type = saver.name
      node.title = saver.name
      node.properties = {}
      node.widgets_values = saver.widgets
      delete node.widgets_values_named
      node.outputs = saver.outputs
      if (node.inputs)
        node.inputs = node.inputs.slice(0, 1).map((slot) => ({
          ...slot,
          name: saver.input,
          type: type ?? slot.type
        }))
    }
    for (const subgraph of graph.definitions?.subgraphs ?? []) {
      const parsed = zComfyWorkflow1.safeParse(subgraph)
      if (!parsed.success || !rewrite(parsed.data)) return false
      Object.assign(subgraph, parsed.data)
    }
    return true
  }
  if (!rewrite(saved)) return { ok: false, reason: 'outputUnsupported' }
  return { ok: true, workflow: saved, prompt: converted }
}

function selectOutputSource(
  workflow: ComfyWorkflowJSON,
  prompt: ComfyApiWorkflow,
  id: string
):
  | {
      ok: true
      source: OutputSource
      type: string
    }
  | { ok: false; reason: string } {
  const node = Object.hasOwn(prompt, id) ? prompt[id] : undefined
  const link = z
    .tuple([z.union([z.number(), z.string()]), z.number().int().nonnegative()])
    .safeParse(node?.inputs.media)
  if (node?.class_type !== OUTPUT_NODE || !link.success)
    return { ok: false, reason: 'outputUnconnected' }
  const source = String(link.data[0])
  const type = findOutputType(workflow, source, link.data[1])
  const media = mediaByType[type ?? '']
  if (!Object.hasOwn(prompt, source) || !media || !type)
    return { ok: false, reason: 'outputUnsupported' }
  return {
    ok: true,
    source: { node: source, slot: link.data[1], media },
    type
  }
}

export function selectBlenderOutput(
  workflow: ComfyWorkflowJSON,
  prompt: ComfyApiWorkflow,
  id: string
):
  | { ok: true; output: BlenderOutput; source: OutputSource; type: string }
  | { ok: false; reason: string } {
  const selection = selectOutputSource(workflow, prompt, id)
  if (!selection.ok) return selection
  const options = optionsSchema.safeParse(prompt[id].inputs)
  if (
    !options.success ||
    !usages[selection.source.media].includes(options.data.usage)
  )
    return { ok: false, reason: 'outputUsageInvalid' }
  return {
    ...selection,
    output: { node: id, media: selection.source.media, ...options.data }
  }
}

function findLinkedType(
  graph: {
    nodes: ComfyWorkflowJSON['nodes']
    links?: ComfyWorkflowJSON['links']
  },
  link: unknown
): string | undefined {
  if (typeof link !== 'number' && typeof link !== 'string') return
  const edge = graph.links?.find((edge) =>
    Array.isArray(edge) ? edge[0] === Number(link) : edge.id === Number(link)
  )
  const type = edge && (Array.isArray(edge) ? edge[5] : edge.type)
  if (typeof type === 'string' && mediaByType[type]) return type
  for (const node of graph.nodes) {
    for (const slot of node.outputs ?? []) {
      if (slot.links?.includes(Number(link)) && typeof slot.type === 'string')
        return slot.type
    }
  }
}

function findOutputType(
  workflow: ComfyWorkflowJSON,
  id: string,
  slot: number
): string | undefined {
  const path = id.split(':')
  const node = workflow.nodes.find((n) => String(n.id) === path[0])
  if (path.length > 1 && node) {
    const definition = workflow.definitions?.subgraphs.find(
      (g) => g.id === node.type
    )
    const parsed = zComfyWorkflow1.safeParse(definition)
    if (parsed.success)
      return findOutputType(
        {
          ...parsed.data,
          definitions: {
            subgraphs: [
              ...(parsed.data.definitions?.subgraphs ?? []),
              ...(workflow.definitions?.subgraphs ?? [])
            ]
          }
        },
        path.slice(1).join(':'),
        slot
      )
  }
  const type = node?.outputs?.[slot]?.type
  return typeof type === 'string' ? type : undefined
}
