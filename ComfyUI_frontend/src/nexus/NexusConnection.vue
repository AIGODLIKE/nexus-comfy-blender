<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { storeToRefs } from 'pinia'
import { useI18n } from 'vue-i18n'

import Button from '@/components/ui/button/Button.vue'
import Input from '@/components/ui/input/Input.vue'
import { desktopHostUser } from '@/platform/auth/desktopHost/desktopHostSession'
import {
  nexusCanRun,
  nexusAuthMessage,
  nexusAuthPending,
  restoreNexusAuth
} from './authSession'
import { outputAuthMode, outputConnected, outputRunning } from './outputSession'
import { useNexusOutputStore } from './nexusOutputStore'

const { t } = useI18n()
const output = useNexusOutputStore()
const { busy, status } = storeToRefs(output)
const key = ref('')
onMounted(() => {
  void output.refresh()
})

async function connectKey() {
  const value = key.value
  key.value = ''
  await output.connect({ key: value })
}
</script>

<template>
  <section class="space-y-4" :aria-label="t('nexus.cloudConnection')">
    <h3 class="text-base font-medium">{{ t('nexus.cloudConnection') }}</h3>
    <p role="status" class="text-sm text-muted-foreground">
      {{ t(`nexus.connection_${status?.connection ?? 'disconnected'}`) }}
      <span v-if="outputConnected">
        ·
        {{
          t(
            outputAuthMode === 'account'
              ? 'nexus.accountConnection'
              : 'nexus.apiConnection'
          )
        }}</span
      >
    </p>
    <p v-if="status?.message" role="alert" class="text-sm text-destructive">
      {{ status.message }}
    </p>
    <p class="text-sm text-muted-foreground">
      {{ t('nexus.accountDefault') }}
    </p>
    <Button
      v-if="desktopHostUser && nexusCanRun"
      :disabled="busy || outputRunning"
      @click="output.connect({ account: true })"
      >{{ t('nexus.connectAccount') }}</Button
    >
    <p
      v-if="nexusAuthMessage"
      role="alert"
      class="text-sm text-muted-foreground"
    >
      {{ nexusAuthMessage }}
    </p>
    <Button
      v-if="!desktopHostUser && nexusAuthMessage"
      :disabled="busy || nexusAuthPending"
      @click="restoreNexusAuth"
    >
      {{ t('nexus.restoreAccount') }}
    </Button>
    <p v-if="outputAuthMode === 'api'" class="text-sm text-muted-foreground">
      {{ t('nexus.apiIdentityHelp') }}
    </p>
    <Button
      v-if="outputAuthMode === 'api' && status?.connection !== 'disconnected'"
      :disabled="busy || outputRunning"
      variant="secondary"
      @click="output.connect({ disconnect: true })"
    >
      {{ t('nexus.disconnectKey') }}
    </Button>
    <div class="space-y-2">
      <label for="nexus-output-key" class="block text-sm">{{
        t('nexus.cloudKey')
      }}</label>
      <Input
        id="nexus-output-key"
        v-model="key"
        type="password"
        autocomplete="off"
        :disabled="busy"
      />
      <p class="text-sm text-muted-foreground">
        {{ t('nexus.keySessionOnly') }}
      </p>
      <Button
        :disabled="
          busy ||
          outputRunning ||
          !key.trim() ||
          status?.connection === 'connecting'
        "
        @click="connectKey"
        >{{ t('nexus.connectCloud') }}</Button
      >
    </div>
  </section>
</template>
