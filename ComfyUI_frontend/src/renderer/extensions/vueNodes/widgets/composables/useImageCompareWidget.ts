import { defineAsyncComponent } from 'vue'

import type { LGraphNode } from '@/lib/litegraph/src/litegraph'
import type { IBaseWidget } from '@/lib/litegraph/src/types/widgets'
import { ComponentWidgetImpl, addWidget } from '@/scripts/domWidget'
import type {
  ImageCompareInputSpec,
  InputSpec as InputSpecV2
} from '@/schemas/nodeDef/nodeDefSchemaV2'
import type { ComfyWidgetConstructorV2 } from '@/types/widgetConstructor'

const WidgetImageCompare = defineAsyncComponent(
  () =>
    import('@/renderer/extensions/vueNodes/widgets/components/WidgetImageCompare.vue')
)

export const useImageCompareWidget = (): ComfyWidgetConstructorV2 => {
  return (node: LGraphNode, inputSpec: InputSpecV2): IBaseWidget => {
    const { name, options = {} } = inputSpec as ImageCompareInputSpec
    const value: string[] = []

    const widget = new ComponentWidgetImpl<string[]>({
      node,
      name,
      type: 'imagecompare',
      component: WidgetImageCompare,
      inputSpec,
      props: { nodeId: node.id },
      options: {
        ...options,
        getValue: () => value,
        getMinHeight: () => 200,
        serialize: false,
        hideInPanel: true
      }
    })

    widget.serialize = false
    addWidget(node, widget)

    return widget
  }
}
