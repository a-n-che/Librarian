<script setup>
import { useI18n } from 'vue-i18n'
import { session } from '../api.js'
import HistoryList from './HistoryList.vue'
import '../search-ui.css'
const { t } = useI18n()
</script>
<template>
  <main class="rs-history-page">
    <h1>{{ t('research.history') }}</h1>
    <HistoryList v-if="session.me && !session.me.anonymous" />
    <div v-else>
      <p>{{ t('research.privateHistory') }}</p>
      <button class="rs-btn" @click="session.loginOpen = true">
        {{ t('research.login') }}
      </button>
    </div>
  </main>
</template>
