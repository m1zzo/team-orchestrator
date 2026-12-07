import { createRouter, createWebHistory } from 'vue-router'

export const router = createRouter({
  history: createWebHistory('/'),
  scrollBehavior: () => ({ top: 0 }),
  routes: [
    { path: '/', name: 'overview', component: () => import('./pages/Overview.vue'), meta: { title: 'Обзор' } },
    { path: '/usage', name: 'usage', component: () => import('./pages/Usage.vue'), meta: { title: 'Расход' } },
    { path: '/orchestrator', name: 'orch', component: () => import('./pages/Orchestrator.vue'), meta: { title: 'Оркестратор' } },
    { path: '/orchestrator/run/:run', name: 'run', component: () => import('./pages/RunDetail.vue'), meta: { title: 'Прогон', parent: 'orch' } },
    { path: '/schemes', name: 'schemes', component: () => import('./pages/Schemes.vue'), meta: { title: 'Схемы' } },
    { path: '/schemes/:name', name: 'scheme', component: () => import('./pages/SchemeEdit.vue'), meta: { title: 'Схема', parent: 'schemes' } },
    { path: '/engines', name: 'engines', component: () => import('./pages/Engines.vue'), meta: { title: 'Движки' } },
    { path: '/connections', name: 'connections', component: () => import('./pages/Connections.vue'), meta: { title: 'Подключения' } },
    { path: '/settings', name: 'settings', component: () => import('./pages/Settings.vue'), meta: { title: 'Настройки' } },
    { path: '/:pathMatch(.*)*', name: 'notfound', component: () => import('./pages/NotFound.vue'), meta: { title: 'Не найдено' } },
  ],
})

router.afterEach(to => {
  document.title = `${String(to.meta.title || '')} · Team Orchestrator`
})
