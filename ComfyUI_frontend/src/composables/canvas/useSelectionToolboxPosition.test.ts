import { render } from '@testing-library/vue'
import { defineComponent, h, markRaw, nextTick, ref } from 'vue'
import type { Ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { useSelectionToolboxPosition } from '@/composables/canvas/useSelectionToolboxPosition'
import type { Rect } from '@/lib/litegraph/src/interfaces'
import {
  LGraph,
  LGraphCanvas,
  LGraphGroup,
  LGraphNode,
  LiteGraph
} from '@/lib/litegraph/src/litegraph'
import { useCanvasStore } from '@/renderer/core/canvas/canvasStore'
import { createMockCanvasRenderingContext2D } from '@/utils/__tests__/canvasTestUtils'

vi.mock(import('@/scripts/app'))

vi.mock<unknown>(import('@/composables/useVueFeatureFlags'), () => ({
  useVueFeatureFlags: () => ({
    shouldRenderVueNodes: { value: false }
  })
}))

function createCanvas(graph: LGraph): LGraphCanvas {
  const canvasElement = document.createElement('canvas')
  canvasElement.getContext = vi
    .fn()
    .mockReturnValue(createMockCanvasRenderingContext2D())
  return new LGraphCanvas(canvasElement, graph, { skip_render: true })
}

function addNode(graph: LGraph, x: number, y: number): LGraphNode {
  const node = new LGraphNode('Node')
  node.pos = [x, y]
  node.size = [160, 80]
  graph.add(node)
  return node
}

function addGroup(graph: LGraph, bounds: Rect): LGraphGroup {
  const group = new LGraphGroup('Group')
  group._bounding.set(bounds)
  graph.add(group)
  return group
}

describe('useSelectionToolboxPosition', () => {
  let graph: LGraph
  let canvas: LGraphCanvas

  beforeEach(() => {
    LiteGraph.vueNodesMode = false
    graph = new LGraph()
    canvas = createCanvas(graph)
    useCanvasStore().canvas = markRaw(canvas)
  })

  function renderToolbox(anchorRect = new DOMRect()) {
    const anchor = document.createElement('div')
    const toolbox = document.createElement('div')
    anchor.append(toolbox)
    const measureAnchor = vi
      .spyOn(anchor, 'getBoundingClientRect')
      .mockReturnValue(anchorRect)
    let visible: Ref<boolean> | undefined
    const TestHarness = defineComponent({
      setup() {
        visible = useSelectionToolboxPosition(ref(anchor), ref(toolbox)).visible
        return () => h('div')
      }
    })

    const wrapper = render(TestHarness)
    if (!visible) throw new Error('Toolbox was not initialized')

    return { anchor, toolbox, visible, measureAnchor, unmount: wrapper.unmount }
  }

  it('positions groups from their unchanged bounds', () => {
    const group = addGroup(graph, [100, 200, 160, 80])
    canvas.select(group)

    const { toolbox, unmount } = renderToolbox()

    expect(toolbox.style.translate).toBe('180px 190px')
    unmount()
  })

  it('positions nodes from bounds that include the title bar', () => {
    canvas.select(addNode(graph, 100, 200))

    const { toolbox, unmount } = renderToolbox()

    expect(toolbox.style.translate).toBe(
      `180px ${190 - LiteGraph.NODE_TITLE_HEIGHT}px`
    )
    unmount()
  })

  it.for([
    { surface: 'web', anchor: [0, 0], expectedX: 379, canvasOffsetY: 66 },
    { surface: 'embedded', anchor: [12, 39], expectedX: 367, canvasOffsetY: 27 }
  ])(
    'keeps the toolbox above the node on the $surface surface when zoomed',
    async ({ anchor: [x, y], expectedX, canvasOffsetY }) => {
      vi.spyOn(canvas.canvas, 'getBoundingClientRect').mockReturnValue(
        new DOMRect(91, 66, 600, 400)
      )
      canvas.ds.scale = 1.5
      canvas.ds.offset = [12, -20]
      canvas.select(addNode(graph, 100, 200))

      const { toolbox, unmount } = renderToolbox(new DOMRect(x, y))
      await new Promise(requestAnimationFrame)

      expect(toolbox.style.translate).toBe(
        `${expectedX}px ${(170 - LiteGraph.NODE_TITLE_HEIGHT) * 1.5 + canvasOffsetY}px`
      )
      unmount()
    }
  )

  it('updates the toolbox after a resize without moving its measured anchor', async () => {
    const measureCanvas = vi
      .spyOn(canvas.canvas, 'getBoundingClientRect')
      .mockReturnValue(new DOMRect(20, 55, 600, 400))
    canvas.select(addNode(graph, 100, 200))
    const { anchor, toolbox, measureAnchor, unmount } = renderToolbox(
      new DOMRect(0, 39)
    )

    measureCanvas.mockReturnValue(new DOMRect(35, 65, 700, 400))
    measureAnchor.mockReturnValue(new DOMRect(0, 42))
    window.dispatchEvent(new Event('resize'))
    await nextTick()

    expect(toolbox.style.translate).toBe(
      `215px ${213 - LiteGraph.NODE_TITLE_HEIGHT}px`
    )
    expect(anchor.getAttribute('style')).toBeNull()
    unmount()
  })

  it('shows while the canvas selection is non-empty', async () => {
    const node = addNode(graph, 100, 200)
    const { visible, unmount } = renderToolbox()
    expect(visible.value).toBe(false)

    canvas.select(node)
    await nextTick()
    expect(visible.value).toBe(true)

    canvas.deselectAll()
    await nextTick()
    expect(visible.value).toBe(false)
    unmount()
  })

  it('follows a selected node that moves without a selection change', async () => {
    const node = addNode(graph, 100, 200)
    canvas.select(node)
    const { toolbox, unmount } = renderToolbox()
    const initialPosition = toolbox.style.translate

    node.pos = [100, 400]
    await nextTick()

    expect(toolbox.style.translate).toBe(
      `180px ${390 - LiteGraph.NODE_TITLE_HEIGHT}px`
    )
    expect(toolbox.style.translate).not.toBe(initialPosition)
    unmount()
  })

  it('observes direct LiteGraph drag state writes and returns after drag', async () => {
    const node = addNode(graph, 100, 200)
    canvas.select(node)
    const { visible, unmount } = renderToolbox()
    expect(visible.value).toBe(true)

    canvas.state.draggingItems = true
    node.pos = [100, 400]
    await nextTick()
    expect(visible.value).toBe(false)

    canvas.isDragging = false
    await new Promise(requestAnimationFrame)
    expect(visible.value).toBe(true)
    unmount()
  })
})
