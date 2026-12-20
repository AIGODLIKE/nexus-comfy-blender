import { isNexusHost } from '@/nexus/environment'
import { t } from '@/i18n'
import { useToast } from '@/components/ui/toast/toastStore'
import QueueClearHistoryDialog from '@/components/queue/dialogs/QueueClearHistoryDialog.vue'
import { useDialogStore } from '@/stores/dialogStore'

export const useQueueClearHistoryDialog = () => {
  const dialogStore = useDialogStore()

  const showQueueClearHistoryDialog = () => {
    if (isNexusHost()) {
      useToast().warning(t('nexus.cloudOperationUnavailable'))
      return
    }
    dialogStore.showDialog({
      key: 'queue-clear-history',
      component: QueueClearHistoryDialog,
      dialogComponentProps: {
        headless: true,
        closable: false,
        dismissOnPointerDownOutside: true
      }
    })
  }

  return {
    showQueueClearHistoryDialog
  }
}
