<script setup lang="ts">
import { computed, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useSettingsDialog } from '@/platform/settings/composables/useSettingsDialog'

import Button from '@/components/ui/button/Button.vue'
import Dialog from '@/components/ui/dialog/Dialog.vue'
import DialogClose from '@/components/ui/dialog/DialogClose.vue'
import DialogContent from '@/components/ui/dialog/DialogContent.vue'
import DialogDescription from '@/components/ui/dialog/DialogDescription.vue'
import DialogOverlay from '@/components/ui/dialog/DialogOverlay.vue'
import DialogPortal from '@/components/ui/dialog/DialogPortal.vue'
import DialogTitle from '@/components/ui/dialog/DialogTitle.vue'
import { flushStorage, persistenceState } from './persistentStorage'
import { outputTaskRequest } from './outputSession'
import { useNexusOutputStore } from './nexusOutputStore'
import NexusTaskDetails from './NexusTaskDetails.vue'
import NexusPlacement from './NexusPlacement.vue'

const { t } = useI18n()
const output = useNexusOutputStore()
const settings = useSettingsDialog()
const open = computed({
  get: () => outputTaskRequest.value !== null,
  set: (value) => {
    if (!value) outputTaskRequest.value = null
  }
})
watch(outputTaskRequest, (id) => {
  if (id) {
    settings.hide()
    void output.refresh()
  }
})
</script>

<template>
  <NexusPlacement />
  <Teleport to="#nexus-save-status">
    <span v-if="persistenceState.status === 'saving'" role="status">{{
      t('nexus.savingDraft')
    }}</span>
    <button
      v-else-if="persistenceState.status === 'error'"
      type="button"
      :title="persistenceState.message"
      @click="flushStorage"
    >
      {{ t('nexus.retrySave') }}
    </button>
  </Teleport>
  <Dialog v-model:open="open">
    <DialogPortal>
      <DialogOverlay />
      <DialogContent
        size="lg"
        class="max-h-[85vh] space-y-4 overflow-y-auto p-6"
      >
        <DialogTitle>{{ t('nexus.taskDetails') }}</DialogTitle>
        <DialogDescription>{{
          t('nexus.outputDescription')
        }}</DialogDescription>
        <NexusTaskDetails
          v-if="outputTaskRequest"
          :key="outputTaskRequest"
          :task-id="outputTaskRequest"
        />
        <DialogClose as-child
          ><Button>{{ t('g.close') }}</Button></DialogClose
        >
      </DialogContent>
    </DialogPortal>
  </Dialog>
</template>
