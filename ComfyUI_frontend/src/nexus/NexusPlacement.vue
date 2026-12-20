<script setup lang="ts">
import { computed, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import Button from '@/components/ui/button/Button.vue'
import Dialog from '@/components/ui/dialog/Dialog.vue'
import DialogContent from '@/components/ui/dialog/DialogContent.vue'
import DialogDescription from '@/components/ui/dialog/DialogDescription.vue'
import DialogOverlay from '@/components/ui/dialog/DialogOverlay.vue'
import DialogPortal from '@/components/ui/dialog/DialogPortal.vue'
import DialogTitle from '@/components/ui/dialog/DialogTitle.vue'
import { useToast } from '@/components/ui/toast/toastStore'
import { useWorkflowStore } from '@/platform/workflow/management/stores/workflowStore'
import { useCloudMediaList } from './useCloudMedia'
import { usePlacementStore } from './placement'
import { outputIdentity, outputPlacementError } from './outputSession'

const { t } = useI18n()
const placement = usePlacementStore()
const previews = useCloudMediaList(
  computed(() =>
    placement.state.phase === 'choosing'
      ? placement.state.selection.files.map((file) =>
          file.placement?.media === 'image' ? (file.url ?? '') : ''
        )
      : []
  )
)
const workflows = useWorkflowStore()
const toast = useToast()
const open = computed({
  get: () => placement.state.phase === 'choosing',
  set: (value) => {
    if (!value) placement.cancelChoice()
  }
})
watch(
  () => [workflows.activeWorkflow?.path, outputIdentity.value],
  () => void placement.synchronizeContext()
)
watch(outputPlacementError, (error) => {
  if (error) toast.error(error.message)
})
</script>

<template>
  <Dialog v-model:open="open">
    <DialogPortal>
      <DialogOverlay />
      <DialogContent
        size="sm"
        class="max-h-[70vh] space-y-3 overflow-y-auto p-4"
      >
        <DialogTitle>{{ t('nexus.placementChoose') }}</DialogTitle>
        <DialogDescription>{{
          t('nexus.placementInstructions')
        }}</DialogDescription>
        <div
          v-if="placement.state.phase === 'choosing'"
          class="grid grid-cols-2 gap-2"
        >
          <Button
            v-for="(file, index) in placement.state.selection.files"
            :key="`${file.task}:${file.asset}:${file.node}:${index}`"
            variant="secondary"
            class="h-auto flex-col p-3"
            @click="placement.choose(file)"
          >
            <img
              v-if="previews[index] && file.placement?.media === 'image'"
              :src="previews[index]"
              alt=""
              class="h-24 w-full object-contain"
            />
            <i v-else class="icon-[lucide--file] size-8" aria-hidden="true" />
            <span class="w-full truncate"
              >{{
                file.side
                  ? t(
                      file.side === 'before'
                        ? 'imageCompare.batchLabelA'
                        : 'imageCompare.batchLabelB'
                    )
                  : ''
              }}{{ file.name }}</span
            >
          </Button>
        </div>
        <Button @click="placement.cancelChoice()">{{ t('g.cancel') }}</Button>
      </DialogContent>
    </DialogPortal>
  </Dialog>
</template>
