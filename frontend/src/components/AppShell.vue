<script setup lang="ts">
import { computed, h, onMounted, ref, type Component } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'
import { NLayout, NLayoutSider, NLayoutHeader, NLayoutContent, NMenu, NButton, NIcon, NTag, NDrawer, NDrawerContent, NTooltip, NBadge, NAlert, type MenuOption } from 'naive-ui'
import { SpeedometerOutline, StatsChartOutline, GitNetworkOutline, LayersOutline, LinkOutline, HardwareChipOutline, SettingsOutline, MoonOutline, SunnyOutline, MenuOutline, LockClosedOutline, AlertCircle } from '@vicons/ionicons5'
import { useApp } from '@/stores/app'
import { useOrch } from '@/stores/orch'

const app = useApp()
const orch = useOrch()
const route = useRoute()
const collapsed = ref(localStorage.getItem('sider') === 'collapsed')
const drawer = ref(false)

const icon = (c: Component) => () => h(NIcon, null, { default: () => h(c) })
const item = (name: string, label: string, ic: Component, to: string): MenuOption => ({
  key: name, icon: icon(ic),
  label: () => h(RouterLink, { to, onClick: () => { drawer.value = false } }, { default: () => label }),
})
const menu = computed<MenuOption[]>(() => [
  item('overview', 'Обзор', SpeedometerOutline, '/'),
  item('usage', 'Расход', StatsChartOutline, '/usage'),
  {
    ...item('orch', 'Оркестратор', GitNetworkOutline, '/orchestrator'),
    extra: orch.open.length ? () => h(NBadge, { value: orch.open.length, type: 'error' }) : undefined,
  },
  item('schemes', 'Схемы', LayersOutline, '/schemes'),
  item('engines', 'Движки', HardwareChipOutline, '/engines'),
  item('connections', 'Подключения', LinkOutline, '/connections'),
  item('settings', 'Настройки', SettingsOutline, '/settings'),
])
const active = computed(() => String(route.meta.parent || route.name || ''))
const title = computed(() => String(route.meta.title || ''))
const tzText = computed(() => {
  const m = app.who?.tz_offset_min ?? 240
  return `${app.who?.tz_label ?? 'Самара'} · UTC${m >= 0 ? '+' : '−'}${Math.abs(m / 60)}`
})
const liveText = computed(() => ({ sse: 'онлайн', poll: 'опрос 10 с', off: 'нет связи' })[orch.live])
const liveColor = computed(() => ({ sse: '#36c5a0', poll: '#f5a524', off: '#e5596b' })[orch.live])

function toggleSider(v: boolean) {
  collapsed.value = v
  localStorage.setItem('sider', v ? 'collapsed' : 'open')
}

onMounted(() => {
  void app.loadWho()
  orch.start()
})
</script>

<template>
  <n-layout has-sider position="absolute">
    <n-layout-sider
      v-if="!app.isMobile" bordered collapse-mode="width" :collapsed-width="64" :width="224" show-trigger="bar"
      :collapsed="collapsed" :native-scrollbar="false" @update:collapsed="toggleSider"
    >
      <div class="brand" :class="{ collapsed }">
        <img src="/favicon.svg" alt="" width="28" height="28" />
        <div v-if="!collapsed" class="brand-text">
          <div class="brand-name">Team Orchestrator</div>
          <div class="brand-sub">m11 · orchd</div>
        </div>
      </div>
      <n-menu :value="active" :options="menu" :collapsed="collapsed" :collapsed-width="64" :collapsed-icon-size="20" :indent="18" />
      <div v-if="!collapsed" class="sider-foot">
        <a href="/legacy" class="muted small">Старый интерфейс (/legacy)</a>
      </div>
    </n-layout-sider>

    <n-layout :native-scrollbar="false" content-style="min-height: 100%; display:flex; flex-direction:column">
      <n-layout-header class="topbar" bordered>
        <div class="row" style="gap: 10px; min-width: 0">
          <n-button v-if="app.isMobile" quaternary circle @click="drawer = true" aria-label="Меню">
            <template #icon><n-icon :component="MenuOutline" /></template>
          </n-button>
          <h1 class="page-title ellipsis">{{ title }}</h1>
        </div>
        <div class="row" style="gap: 6px; flex-wrap: nowrap">
          <n-tooltip>
            <template #trigger>
              <span class="live"><span class="dot" :style="{ background: liveColor }" /> <span class="hide-mobile">{{ liveText }}</span></span>
            </template>
            События orchd: {{ orch.live === 'sse' ? 'поток SSE' : orch.live === 'poll' ? 'опрос каждые 10 секунд' : 'нет связи' }}
          </n-tooltip>
          <router-link v-if="orch.open.length" to="/orchestrator" class="esc-pill">
            <n-tag type="error" size="small" round :bordered="false">
              <template #icon><n-icon :component="AlertCircle" /></template>
              {{ orch.open.length }}<span class="hide-mobile">&nbsp;эскалац.</span>
            </n-tag>
          </router-link>
          <n-tooltip v-if="app.readonly">
            <template #trigger>
              <n-tag size="small" round type="warning" :bordered="false">
                <template #icon><n-icon :component="LockClosedOutline" /></template>
                <span class="hide-mobile">только чтение</span>
              </n-tag>
            </template>
            Открыто не с этого компьютера (Tailscale): изменения отключены, их можно делать только с localhost.
          </n-tooltip>
          <n-tag size="small" round :bordered="false" class="hide-mobile">{{ tzText }}</n-tag>
          <n-button quaternary circle @click="app.dark = !app.dark" :aria-label="app.dark ? 'Светлая тема' : 'Тёмная тема'">
            <template #icon><n-icon :component="app.dark ? SunnyOutline : MoonOutline" /></template>
          </n-button>
        </div>
      </n-layout-header>
      <n-layout-content :content-style="{ padding: app.isMobile ? '12px' : '20px 24px 32px' }" style="flex: 1">
        <n-alert v-if="app.whoError" type="error" title="Сервис недоступен" style="margin-bottom: 12px">{{ app.whoError }}</n-alert>
        <router-view v-slot="{ Component }">
          <component :is="Component" :key="route.path" />
        </router-view>
      </n-layout-content>
    </n-layout>

    <n-drawer v-model:show="drawer" placement="left" :width="260">
      <n-drawer-content body-content-style="padding: 0">
        <div class="brand"><img src="/favicon.svg" alt="" width="28" height="28" />
          <div class="brand-text"><div class="brand-name">Team Orchestrator</div><div class="brand-sub">{{ tzText }}</div></div>
        </div>
        <n-menu :value="active" :options="menu" :indent="18" />
        <div class="sider-foot"><a href="/legacy" class="muted small">Старый интерфейс (/legacy)</a></div>
      </n-drawer-content>
    </n-drawer>
  </n-layout>
</template>

<style scoped>
.brand { display: flex; align-items: center; gap: 10px; padding: 18px 18px 14px; }
.brand.collapsed { justify-content: center; padding: 18px 0 14px; }
.brand-name { font-weight: 650; font-size: 14.5px; letter-spacing: .1px; }
.brand-sub { font-size: 11.5px; opacity: .55; }
.sider-foot { padding: 16px 20px; }
.sider-foot a { color: inherit; text-decoration: none; }
.topbar { position: sticky; top: 0; z-index: 20; display: flex; align-items: center; justify-content: space-between; gap: 8px;
  height: 56px; padding: 0 16px 0 20px; backdrop-filter: saturate(160%) blur(10px); }
.page-title { font-size: 18px; font-weight: 650; margin: 0; }
.live { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; opacity: .8; padding: 0 4px; }
.dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; box-shadow: 0 0 0 3px rgba(127,127,127,.12); }
.esc-pill { text-decoration: none; }
@media (max-width: 767px) { .topbar { padding: 0 8px; height: 52px; } .page-title { font-size: 16.5px; } }
</style>
