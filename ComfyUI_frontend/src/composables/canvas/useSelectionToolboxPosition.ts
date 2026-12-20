import { useElementBounding, useEventListener, useRafFn } from '@vueuse/core'
import { computed, onUnmounted, ref, watch, watchEffect } from 'vue'
import type { Ref } from 'vue'

import { useSelectedLiteGraphItems } from '@/composables/canvas/useSelectedLiteGraphItems'
import { useVueFeatureFlags } from '@/composables/useVueFeatureFlags'
import type { ReadOnlyRect, Rect } from '@/lib/litegraph/src/interfaces'
import { getSelectedLinksAnchor } from '@/lib/litegraph/src/canvas/linkSelection'
import { LGraphGroup, LGraphNode } from '@/lib/litegraph/src/litegraph'
import { useCanvasStore } from '@/renderer/core/canvas/canvasStore'
import { layoutStore } from '@/renderer/core/layout/store/layoutStore'
import type { Point } from '@/renderer/core/layout/types'
import { useLinkSelectionStore } from '@/stores/linkSelectionStore'
import { isLGraphGroup, isLGraphNode } from '@/utils/litegraphUtil'
import { computeUnionBounds } from '@/utils/mathUtil'

/**
 * Manages the position of the selection toolbox independently.
 * Measures the fixed anchor separately from the moving toolbox.
 */

// Shared signals for auxiliary UI (e.g., MoreOptions) to coordinate hide/restore
const moreOptionsOpen = ref(false)
const forceCloseMoreOptionsSignal = ref(0)
const restoreMoreOptionsSignal = ref(0)
const moreOptionsRestorePending = ref(false)
let moreOptionsWasOpenBeforeDrag = false
let moreOptionsSelectionSignature: string | null = null

function buildSelectionSignature(
  store: ReturnType<typeof useCanvasStore>
): string | null {
  const c = store.canvas
  if (!c) return null
  const items = Array.from(c.selectedItems)
  if (items.length !== 1) return null
  const item = items[0]
  if (isLGraphNode(item)) return `N:${item.id}`
  if (isLGraphGroup(item)) return `G:${item.id}`
  return null
}

function currentSelectionMatchesSignature(
  store: ReturnType<typeof useCanvasStore>
) {
  if (!moreOptionsSelectionSignature) return false
  return buildSelectionSignature(store) === moreOptionsSelectionSignature
}

function getSelectionBounds(item: LGraphNode | LGraphGroup): ReadOnlyRect {
  if (item instanceof LGraphGroup) return item.boundingRect

  const bounds: Rect = [0, 0, 0, 0]
  item.measure(bounds)
  return bounds
}

const SELECTION_BOUNDS_PADDING = 10
const LINK_ANCHOR_GAP = 10

export function useSelectionToolboxPosition(
  anchorRef: Ref<HTMLElement | undefined>,
  toolboxRef: Ref<HTMLElement | undefined>
) {
  const canvasStore = useCanvasStore()
  const lgCanvas = canvasStore.getCanvas()
  const { getSelectableItems } = useSelectedLiteGraphItems()
  const { shouldRenderVueNodes } = useVueFeatureFlags()
  const isDraggingLiteGraphItems = ref(lgCanvas.isDragging)
  const linkSelectionStore = useLinkSelectionStore()

  useEventListener(
    lgCanvas.canvas,
    'litegraph:dragging-items-changed',
    (event: CustomEvent<{ dragging: boolean }>) => {
      isDraggingLiteGraphItems.value = event.detail.dragging
    }
  )

  // World position of selection center
  const worldPosition = ref({ x: 0, y: 0 })

  const visible = ref(false)

  // Use VueUse to reactively track canvas bounding rect
  const { left: canvasLeft, top: canvasTop } = useElementBounding(
    lgCanvas.canvas
  )
  // The fixed anchor can have an origin inside an embedded editor.
  const { left: anchorLeft, top: anchorTop } = useElementBounding(anchorRef)

  // Unified dragging state - combines both LiteGraph and Vue node dragging
  const isDragging = computed((): boolean => {
    const vueNodeDragging =
      shouldRenderVueNodes.value && layoutStore.isDraggingVueNodes.value
    return isDraggingLiteGraphItems.value || vueNodeDragging
  })

  function itemsAnchor(items: Set<unknown>): Point | undefined {
    const bounds = computeUnionBounds(
      [...items].flatMap((item) =>
        item instanceof LGraphNode || item instanceof LGraphGroup
          ? [getSelectionBounds(item)]
          : []
      )
    )
    return bounds
      ? {
          x: bounds.x + bounds.width / 2,
          y: bounds.y - SELECTION_BOUNDS_PADDING
        }
      : undefined
  }

  function selectionAnchor(): Point | undefined {
    const items = getSelectableItems()
    if (items.size) return itemsAnchor(items)
    const linkAnchor = lgCanvas.graph && getSelectedLinksAnchor(lgCanvas.graph)
    return linkAnchor
      ? { x: linkAnchor.x, y: linkAnchor.y - LINK_ANCHOR_GAP }
      : undefined
  }

  const updateSelectionBounds = () => {
    const anchor = selectionAnchor()

    if (!anchor || isDragging.value) {
      visible.value = false
      return
    }

    visible.value = true
    worldPosition.value = anchor

    updateTransform()
  }

  let lastPosition: { toolbox: HTMLElement; x: number; y: number } | undefined
  const updateTransform = () => {
    const toolbox = toolboxRef.value
    if (!toolbox) {
      lastPosition = undefined
      return
    }
    if (!visible.value) return

    const { scale, offset } = lgCanvas.ds

    const x =
      (worldPosition.value.x + offset[0]) * scale +
      (canvasLeft.value - anchorLeft.value)
    const y =
      (worldPosition.value.y + offset[1]) * scale +
      (canvasTop.value - anchorTop.value)
    if (
      lastPosition?.toolbox === toolbox &&
      lastPosition.x === x &&
      lastPosition.y === y
    )
      return
    toolbox.style.translate = `${x}px ${y}px`
    lastPosition = { toolbox, x, y }
  }

  watch(
    [toolboxRef, canvasLeft, canvasTop, anchorLeft, anchorTop],
    updateTransform,
    { flush: 'post' }
  )

  // Sync with canvas transform
  const { resume: startSync, pause: stopSync } = useRafFn(updateTransform)

  watchEffect(() => {
    if (visible.value) {
      startSync()
    } else {
      stopSync()
    }
  })

  const handleSelectionMembershipChange = () => {
    if (!moreOptionsRestorePending.value && !moreOptionsSelectionSignature)
      return

    moreOptionsRestorePending.value = false
    moreOptionsWasOpenBeforeDrag = false
    moreOptionsSelectionSignature = moreOptionsOpen.value
      ? buildSelectionSignature(canvasStore)
      : null
  }

  watch(
    [
      () => canvasStore.selectedItems,
      () => layoutStore.layoutVersion,
      () => linkSelectionStore.selection
    ],
    ([selectedItems], [previousSelectedItems]) => {
      if (selectedItems !== previousSelectedItems)
        handleSelectionMembershipChange()
      updateSelectionBounds()
    },
    { immediate: true }
  )
  watch(
    () => moreOptionsOpen.value,
    (v) => {
      if (v) {
        moreOptionsSelectionSignature = buildSelectionSignature(canvasStore)
      } else if (!isDraggingLiteGraphItems.value) {
        moreOptionsSelectionSignature = null
        if (moreOptionsRestorePending.value)
          moreOptionsRestorePending.value = false
      }
    }
  )

  const handleDragStateChange = (dragging: boolean) => {
    if (dragging) {
      handleDragStart()
      return
    }

    handleDragEnd()
  }

  const handleDragStart = () => {
    visible.value = false

    // Early return if more options wasn't open
    if (!moreOptionsOpen.value) {
      moreOptionsRestorePending.value = false
      moreOptionsWasOpenBeforeDrag = false
      return
    }

    // Handle more options cleanup
    const currentSig = buildSelectionSignature(canvasStore)
    const selectionChanged = currentSig !== moreOptionsSelectionSignature

    if (selectionChanged) {
      moreOptionsSelectionSignature = null
    }
    moreOptionsOpen.value = false
    moreOptionsWasOpenBeforeDrag = true
    moreOptionsRestorePending.value = !!moreOptionsSelectionSignature

    if (moreOptionsRestorePending.value) {
      forceCloseMoreOptionsSignal.value++
      return
    }

    moreOptionsWasOpenBeforeDrag = false
  }

  const handleDragEnd = () => {
    requestAnimationFrame(() => {
      updateSelectionBounds()

      const selectionMatches = currentSelectionMatchesSignature(canvasStore)
      const shouldRestore =
        moreOptionsWasOpenBeforeDrag &&
        visible.value &&
        moreOptionsRestorePending.value &&
        selectionMatches

      // Single point of assignment for each ref
      moreOptionsRestorePending.value =
        shouldRestore && moreOptionsRestorePending.value
      moreOptionsWasOpenBeforeDrag = false

      if (shouldRestore) {
        restoreMoreOptionsSignal.value++
      }
    })
  }

  watch(isDragging, handleDragStateChange)

  onUnmounted(() => {
    resetMoreOptionsState()
  })

  return {
    visible
  }
}

// External cleanup utility to be called when SelectionToolbox component unmounts
function resetMoreOptionsState() {
  moreOptionsOpen.value = false
  moreOptionsRestorePending.value = false
  moreOptionsWasOpenBeforeDrag = false
  moreOptionsSelectionSignature = null
}
