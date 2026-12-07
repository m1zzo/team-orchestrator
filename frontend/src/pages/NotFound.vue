<script setup lang="ts">
import { NResult, NButton } from 'naive-ui'
</script>
<template>
  <n-result status="404" title="Страница не найдена" description="Такого раздела нет." style="margin-top: 60px">
    <template #footer><n-button @click="$router.push('/')">На обзор</n-button></template>
  </n-result>
</template>
