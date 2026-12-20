import { i18n } from '@/i18n'
import { LiteGraph } from '@/lib/litegraph/src/litegraph'
import type { LGraphNode } from '@/lib/litegraph/src/LGraphNode'
import type { ComfyExtension } from '@/types/comfy'
import { outputImportRequest, outputPreviewRequest } from './outputSession'

import {
  MEDIA_TYPES,
  OUTPUT_NODE,
  OUTPUT_STATE_WIDGET,
  mediaByType,
  usages
} from './outputWorkflow'

function syncWidgets(node: LGraphNode): void {
  const source = node.graph ? node.getInputLink(0) : null
  const type = typeof source?.type === 'string' ? source.type : undefined
  const media = mediaByType[type ?? '']
  node.inputs[0].type = MEDIA_TYPES
  node.inputs[0].localized_name = i18n.global.t('nexus.outputMedia')
  const choices = media ? usages[media] : usages.image
  const usage = node.widgets?.find((w) => w.name === 'usage')
  if (usage) {
    usage.options.values = choices
    if (typeof usage.value !== 'string' || !choices.includes(usage.value))
      usage.value = choices[0]
  }
  for (const widget of node.widgets ?? []) {
    if (widget.name === 'nexus_import_existing') {
      widget.label = i18n.global.t('nexus.importExisting')
      continue
    }
    if (widget.name === OUTPUT_STATE_WIDGET) {
      widget.label = i18n.global.t('nexus.outputState')
      continue
    }
    widget.label = i18n.global.t(`nexus.output_field_${widget.name}`)
    if (widget.name === 'usage') continue
    widget.options.hidden =
      widget.name === 'object'
        ? usage?.value !== 'material'
        : widget.name === 'frame' || widget.name === 'channel'
          ? usage?.value !== 'sequence'
          : widget.name === 'collection' &&
            (media === 'audio' ||
              usage?.value === 'sequence' ||
              usage?.value === 'material')
  }
  node.setSize(node.computeSize())
  node.setDirtyCanvas(true, true)
}

function connectBlenderOutput(
  source: LGraphNode,
  slot: number
): LGraphNode | undefined {
  if (!source.graph || !mediaByType[String(source.outputs[slot]?.type)]) return
  const output = LiteGraph.createNode(OUTPUT_NODE)
  if (!output) return
  output.pos = [source.pos[0] + source.size[0] + 80, source.pos[1]]
  source.graph.add(output)
  if (!source.connect(slot, output, 0)) {
    source.graph.remove(output)
    return
  }
  return output
}

export const blenderOutputExtension: ComfyExtension = {
  name: 'Nexus.BlenderOutput',
  afterLoadGraph() {
    outputPreviewRequest.value++
  },
  beforeRegisterNodeDef(nodeType, definition) {
    const menu = nodeType.prototype.getExtraMenuOptions
    nodeType.prototype.getExtraMenuOptions = function (canvas, options) {
      const result = menu?.call(this, canvas, options) ?? []
      if (this.type === OUTPUT_NODE) return result
      const candidates: { node: LGraphNode; slot: number; label: string }[] = []
      for (const [slot, output] of this.outputs.entries()) {
        if (mediaByType[String(output.type)])
          candidates.push({ node: this, slot, label: output.name })
      }
      if (!candidates.length && definition.output_node) {
        for (const [index] of this.inputs.entries()) {
          const link = this.getInputLink(index)
          const parent = this.getInputNode(index)
          if (
            link &&
            parent &&
            mediaByType[String(parent.outputs[link.origin_slot]?.type)]
          ) {
            candidates.push({
              node: parent,
              slot: link.origin_slot,
              label: this.inputs[index].name
            })
          }
        }
      }
      if (!candidates.length) return result
      options.push({
        content: i18n.global.t('nexus.connectOutput'),
        ...(candidates.length === 1
          ? {
              callback: () => {
                connectBlenderOutput(candidates[0].node, candidates[0].slot)
              }
            }
          : {
              submenu: {
                options: candidates.map((candidate) => ({
                  content: candidate.label,
                  callback: () => {
                    connectBlenderOutput(candidate.node, candidate.slot)
                  }
                }))
              }
            })
      })
      return result
    }
    if (definition.name !== OUTPUT_NODE) return
    const created = nodeType.prototype.onNodeCreated
    nodeType.prototype.onNodeCreated = function () {
      const result = created?.call(this)
      this.inputs = this.inputs.filter((input) => input.name === 'media')
      const widget = this.widgets?.find((w) => w.name === 'usage')
      if (widget) {
        const callback = widget.callback
        widget.options.getOptionLabel = (value) =>
          i18n.global.t(`nexus.usage_${value}`)
        widget.callback = (...args) => {
          callback?.apply(widget, args)
          syncWidgets(this)
        }
      }
      const status = this.addWidget(
        'text',
        OUTPUT_STATE_WIDGET,
        i18n.global.t('nexus.outputWaiting'),
        () => undefined,
        { serialize: false, read_only: true }
      )
      status.serialize = false
      const importButton = this.addWidget(
        'button',
        'nexus_import_existing',
        i18n.global.t('nexus.importExisting'),
        () => {
          outputImportRequest.value = { node: this }
        },
        { serialize: false }
      )
      importButton.serialize = false
      syncWidgets(this)
      return result
    }
    const changed = nodeType.prototype.onConnectionsChange
    nodeType.prototype.onConnectionsChange = function (...args) {
      changed?.apply(this, args)
      syncWidgets(this)
    }
    const configured = nodeType.prototype.onConfigure
    nodeType.prototype.onConfigure = function (...args) {
      configured?.apply(this, args)
      syncWidgets(this)
    }
  }
}
