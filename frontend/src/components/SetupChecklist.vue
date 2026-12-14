<script setup>
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { refreshSession, session } from '../api.js'
import UiIcon from './UiIcon.vue'
const { t } = useI18n(),
  router = useRouter()
const checks = computed(() => {
  const components = session.state?.components || []
  const ok = (n) => components.some((c) => c.name === n && c.state === 'ok')
  function channelReady(name) {
    const channel = components.find((component) => component.name === name)
    return channel?.enabled === false || channel?.state === 'ok'
  }
  return [
    { key: 'account', ok: !session.setup, required: true },
    {
      key: 'stores',
      ok: ok('db') && channelReady('qdrant') && channelReady('opensearch'),
      required: true,
    },
    { key: 'embedding', ok: ok('embedding'), required: true,
      to: '/admin/settings/models#s_models_embedding_mode', action: 'chooseEmbedding' },
    { key: 'llm', ok: ok('llm'), to: '/admin/settings/models#s_models_llm_mode', action: 'connectLlm' },
    { key: 'entry', ok: ok('entry'), to: '/admin/settings/entry', action: 'connectEntry' },
  ]
})
// Use the aggregate and component rows from the same completed monitor poll.
const canFinish = computed(
  () =>
    ['ready', 'limited'].includes(session.state?.server_state) &&
    checks.value.every((check) => !check.required || check.ok),
)
const emit = defineEmits(['finish'])
function finish() {
  emit('finish')
  router.push('/search')
}
</script>
<template>
  <section class="setup-checklist">
    <h2>{{ t('shell.checklist') }}</h2>
    <p class="muted">
      {{
        t('shell.progress', {
          done: checks.filter((c) => c.ok).length,
          total: checks.length,
        })
      }}
    </p>
    <ul>
      <li v-for="check in checks" :key="check.key">
        <UiIcon :name="check.ok ? 'check' : 'alert'" /><span>{{
          t('shell.' + check.key)
        }}</span
        ><small>{{
          check.ok
            ? ''
            : t(check.required ? 'shell.required' : 'shell.optional')
        }}</small>
        <RouterLink v-if="!check.ok && check.to" :to="check.to">{{ t('shell.' + check.action) }}</RouterLink>
      </li>
    </ul>
    <div class="toolbar">
      <button class="btn primary" :disabled="!canFinish" @click="finish">
        {{ t('shell.finish') }}
      </button>
      <button class="btn" @click="refreshSession">
        {{ t('shell.retry') }}
      </button>
    </div>
  </section>
</template>
