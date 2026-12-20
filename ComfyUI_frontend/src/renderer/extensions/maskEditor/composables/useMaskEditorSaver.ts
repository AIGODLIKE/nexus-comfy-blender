import { isNexusHost } from '@/nexus/environment'
import {
  resourceSessionKey,
  nexusInputStamp,
  responseMessage
} from '@/nexus/cloudSession'
import { t } from '@/i18n'
import { useWorkflowStore } from '@/platform/workflow/management/stores/workflowStore'
import type { UploadImageResponse } from '@comfyorg/ingest-types'

import { writeImageWidgetValue } from '@/renderer/extensions/maskEditor/composables/imageWidgetAdapter'
import type { LGraphNode } from '@/lib/litegraph/src/litegraph'
import { useMaskEditorDataStore } from '@/renderer/extensions/maskEditor/stores/maskEditorDataStore'
import { useMaskEditorStore } from '@comfyorg/mask-editor/maskEditorStore'
import { useNodeOutputStore } from '@/stores/nodeOutputStore'
import type {
  EditorOutputData,
  EditorOutputLayer,
  ImageRef
} from '@/renderer/extensions/maskEditor/stores/maskEditorDataStore'
import { api } from '@/scripts/api'
import { useApp } from '@/scripts/appInstance'
import { encodeRgbaAsPng } from '@/utils/pngEncodeUtil'
import { isResultItemType } from '@/utils/typeGuardUtil'

// Private layer filename functions
interface ImageLayerFilenames {
  maskedImage: string
  paint: string
  paintedImage: string
  paintedMaskedImage: string
}

function imageLayerFilenamesByTimestamp(
  timestamp: number
): ImageLayerFilenames {
  return {
    maskedImage: `clipspace-mask-${timestamp}.png`,
    paint: `clipspace-paint-${timestamp}.png`,
    paintedImage: `clipspace-painted-${timestamp}.png`,
    paintedMaskedImage: `clipspace-painted-masked-${timestamp}.png`
  }
}

export function useMaskEditorSaver() {
  const dataStore = useMaskEditorDataStore()
  const editorStore = useMaskEditorStore()
  const nodeOutputStore = useNodeOutputStore()

  const save = async (): Promise<void> => {
    const sourceNode = dataStore.sourceNode
    if (!sourceNode || !dataStore.inputData) {
      throw new Error('No source node or input data')
    }

    if (isNexusHost() && sourceNode.isUploading)
      return Promise.reject(
        new DOMException(t('nexus.pendingInputs'), 'InvalidStateError')
      )
    const stamp = isNexusHost() ? nexusInputStamp(sourceNode) : ''
    const revision = dataStore.revision
    const graph = sourceNode.graph
    const session = resourceSessionKey()
    if (isNexusHost() && dataStore.inputData.session !== session)
      return Promise.reject(
        new DOMException(t('nexus.editIdentityChanged'), 'AbortError')
      )
    const input = sourceNode.widgets?.find(
      (widget) => widget.name === 'image'
    )?.value
    const isCurrent = () =>
      !isNexusHost() ||
      (stamp === nexusInputStamp(sourceNode) &&
        revision === dataStore.revision &&
        dataStore.sourceNode === sourceNode &&
        session === resourceSessionKey() &&
        sourceNode.graph === graph &&
        graph?.getNodeById(sourceNode.id) === sourceNode &&
        sourceNode.widgets?.find((widget) => widget.name === 'image')?.value ===
          input)
    if (isNexusHost()) sourceNode.isUploading = true
    try {
      const outputData = await prepareOutputData()
      if (!isCurrent())
        return Promise.reject(
          new DOMException(t('nexus.editTargetChanged'), 'AbortError')
        )
      dataStore.outputData = outputData

      await uploadAllLayers(outputData, isCurrent)
      if (!isCurrent())
        return Promise.reject(
          new DOMException(t('nexus.editTargetChanged'), 'AbortError')
        )
      if (isNexusHost()) graph?.beforeChange()
      if (isNexusHost()) {
        sourceNode.properties.nexus_mask_layers = {
          main: outputData.paintedMaskedImage.ref.filename,
          mask: outputData.maskedImage.ref.filename,
          paint: outputData.paintLayer.ref.filename,
          painted: outputData.paintedImage.ref.filename,
          painted_masked: outputData.paintedMaskedImage.ref.filename
        }
      }
      updateNodeWithServerReferences(sourceNode, outputData)
      if (isNexusHost()) graph?.afterChange()
      if (isNexusHost())
        useWorkflowStore().activeWorkflow?.changeTracker.captureCanvasState()

      useApp().canvas.setDirty(true)
    } catch (error) {
      console.error('[MaskEditorSaver] Save failed:', error)
      throw error
    } finally {
      if (isNexusHost()) sourceNode.isUploading = false
    }
  }

  async function prepareOutputData(): Promise<EditorOutputData> {
    const maskCanvas = editorStore.maskCanvas
    const paintCanvas = editorStore.rgbCanvas
    const imgCanvas = editorStore.imgCanvas

    if (!maskCanvas || !paintCanvas || !imgCanvas) {
      throw new Error('Canvas not initialized')
    }

    const timestamp = Date.now()
    const filenames = imageLayerFilenamesByTimestamp(timestamp)

    const [maskedImage, paintLayer, paintedImage, paintedMaskedImage] =
      await Promise.all([
        createMaskedImage(imgCanvas, maskCanvas, filenames.maskedImage),
        createPaintLayer(paintCanvas, filenames.paint),
        createPaintedImage(imgCanvas, paintCanvas, filenames.paintedImage),
        createPaintedMaskedImage(
          imgCanvas,
          paintCanvas,
          maskCanvas,
          filenames.paintedMaskedImage
        )
      ])

    return {
      maskedImage,
      paintLayer,
      paintedImage,
      paintedMaskedImage
    }
  }

  /**
   * Writes the inverted mask into the alpha channel and returns the pixel
   * buffer whose RGB was captured while the canvas was still fully opaque.
   * Encode that buffer (not the canvas): once transparent pixels are written
   * to the premultiplied canvas bitmap their RGB is lost, so blobs derived
   * from the canvas serialize black under the mask.
   */
  function applyMaskAsAlpha(
    ctx: CanvasRenderingContext2D,
    maskCanvas: HTMLCanvasElement
  ): ImageData {
    const maskCtx = maskCanvas.getContext('2d')!
    const maskData = maskCtx.getImageData(
      0,
      0,
      maskCanvas.width,
      maskCanvas.height
    )

    const imageData = ctx.getImageData(
      0,
      0,
      ctx.canvas.width,
      ctx.canvas.height
    )
    for (let i = 0; i < imageData.data.length; i += 4) {
      imageData.data[i + 3] = 255 - maskData.data[i + 3]
    }
    ctx.putImageData(imageData, 0, 0)

    return imageData
  }

  async function createMaskedImage(
    imgCanvas: HTMLCanvasElement,
    maskCanvas: HTMLCanvasElement,
    filename: string
  ): Promise<EditorOutputLayer> {
    const canvas = document.createElement('canvas')
    canvas.width = imgCanvas.width
    canvas.height = imgCanvas.height
    const ctx = canvas.getContext('2d')!

    ctx.drawImage(imgCanvas, 0, 0)

    const imageData = applyMaskAsAlpha(ctx, maskCanvas)

    const blob = await encodeRgbaAsPng(imageData)
    const ref = createFileRef(filename)

    return { canvas, blob, ref }
  }

  async function createPaintLayer(
    paintCanvas: HTMLCanvasElement,
    filename: string
  ): Promise<EditorOutputLayer> {
    const canvas = cloneCanvas(paintCanvas)
    const blob = await canvasToBlob(canvas)
    const ref = createFileRef(filename)

    return { canvas, blob, ref }
  }

  async function createPaintedImage(
    imgCanvas: HTMLCanvasElement,
    paintCanvas: HTMLCanvasElement,
    filename: string
  ): Promise<EditorOutputLayer> {
    const canvas = document.createElement('canvas')
    canvas.width = imgCanvas.width
    canvas.height = imgCanvas.height
    const ctx = canvas.getContext('2d')!

    ctx.drawImage(imgCanvas, 0, 0)

    ctx.globalCompositeOperation = 'source-over'
    ctx.drawImage(paintCanvas, 0, 0)

    const blob = await canvasToBlob(canvas)
    const ref = createFileRef(filename)

    return { canvas, blob, ref }
  }

  async function createPaintedMaskedImage(
    imgCanvas: HTMLCanvasElement,
    paintCanvas: HTMLCanvasElement,
    maskCanvas: HTMLCanvasElement,
    filename: string
  ): Promise<EditorOutputLayer> {
    const canvas = document.createElement('canvas')
    canvas.width = imgCanvas.width
    canvas.height = imgCanvas.height
    const ctx = canvas.getContext('2d')!

    ctx.drawImage(imgCanvas, 0, 0)

    ctx.globalCompositeOperation = 'source-over'
    ctx.drawImage(paintCanvas, 0, 0)

    const imageData = applyMaskAsAlpha(ctx, maskCanvas)

    const blob = await encodeRgbaAsPng(imageData)
    const ref = createFileRef(filename)

    return { canvas, blob, ref }
  }

  async function uploadAllLayers(
    outputData: EditorOutputData,
    isCurrent: () => boolean
  ): Promise<void> {
    const upload = (layer: EditorOutputLayer) =>
      isCurrent()
        ? uploadLayer(layer)
        : Promise.reject(
            new DOMException(t('nexus.editTargetChanged'), 'AbortError')
          )
    const actualMaskedRef = await upload(outputData.maskedImage)
    const actualPaintRef = await upload(outputData.paintLayer)
    const actualPaintedRef = await upload(outputData.paintedImage)
    const actualPaintedMaskedRef = await upload(outputData.paintedMaskedImage)

    outputData.maskedImage.ref = actualMaskedRef
    outputData.paintLayer.ref = actualPaintRef
    outputData.paintedImage.ref = actualPaintedRef
    outputData.paintedMaskedImage.ref = actualPaintedMaskedRef
  }

  async function uploadLayer(layer: EditorOutputLayer): Promise<ImageRef> {
    const formData = new FormData()
    formData.append('image', layer.blob, layer.ref.filename)
    formData.append('type', 'input')

    const response = await api.fetchApi('/upload/image', {
      method: 'POST',
      body: formData
    })

    if (!response.ok) {
      if (isNexusHost())
        return Promise.reject(
          new DOMException(await responseMessage(response), 'NetworkError')
        )
      const body = await response.text().catch(() => '')
      throw new Error(
        `Failed to upload ${layer.ref.filename} (${response.status}${body ? `: ${body}` : ''})`
      )
    }

    let data: UploadImageResponse
    try {
      data = await response.json()
    } catch (error) {
      throw new Error(
        `Invalid upload response for ${layer.ref.filename}: ${
          error instanceof Error ? error.message : String(error)
        }`,
        { cause: error }
      )
    }

    if (!data.name) {
      throw new Error(
        `Upload response missing 'name' for ${layer.ref.filename}`
      )
    }

    return {
      filename: data.name,
      subfolder: data.subfolder || '',
      type: data.type || 'input'
    }
  }

  function updateNodeWithServerReferences(
    node: LGraphNode,
    outputData: EditorOutputData
  ): void {
    if (!node.graph) return

    const mainRef = outputData.paintedMaskedImage.ref

    writeImageWidgetValue(
      node,
      mainRef.filename + (mainRef.type ? ` [${mainRef.type}]` : '')
    )

    node.imgs = undefined
    nodeOutputStore.replaceNodeOutputImages(node, [
      {
        filename: mainRef.filename,
        subfolder: mainRef.subfolder,
        type: isResultItemType(mainRef.type) ? mainRef.type : 'input'
      }
    ])
    node.graph.setDirtyCanvas(true)
  }

  function cloneCanvas(source: HTMLCanvasElement): HTMLCanvasElement {
    const canvas = document.createElement('canvas')
    canvas.width = source.width
    canvas.height = source.height
    const ctx = canvas.getContext('2d')!
    ctx.drawImage(source, 0, 0)
    return canvas
  }

  function canvasToBlob(canvas: HTMLCanvasElement): Promise<Blob> {
    return new Promise((resolve, reject) => {
      canvas.toBlob((blob) => {
        if (blob) resolve(blob)
        else reject(new Error('Failed to create blob from canvas'))
      }, 'image/png')
    })
  }

  function createFileRef(filename: string): ImageRef {
    return {
      filename,
      subfolder: 'clipspace',
      type: 'input'
    }
  }

  return {
    save
  }
}
