<script setup lang="ts">
import { computed } from 'vue'
import { NConfigProvider, NMessageProvider, NDialogProvider, NNotificationProvider, NLoadingBarProvider, NGlobalStyle, darkTheme, ruRU, dateRuRU } from 'naive-ui'
import AppShell from './components/AppShell.vue'
import { useApp } from './stores/app'
import { darkOverrides, lightOverrides } from './lib/theme'

const app = useApp()
const theme = computed(() => (app.dark ? darkTheme : null))
const overrides = computed(() => (app.dark ? darkOverrides : lightOverrides))
</script>

<template>
  <n-config-provider :theme="theme" :theme-overrides="overrides" :locale="ruRU" :date-locale="dateRuRU">
    <n-global-style />
    <n-loading-bar-provider>
      <n-message-provider placement="top">
        <n-notification-provider placement="bottom-right">
          <n-dialog-provider>
            <AppShell />
          </n-dialog-provider>
        </n-notification-provider>
      </n-message-provider>
    </n-loading-bar-provider>
  </n-config-provider>
</template>
