<script setup>
import { computed, ref, watch, onUnmounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { api, session } from '../api.js'
import UiIcon from '../components/UiIcon.vue'
import ShellDialog from '../components/ShellDialog.vue'
const props = defineProps({
  refresh: { type: Number, default: 0 },
  selectedId: { type: String, default: '' },
})
const emit = defineEmits(['new', 'removed', 'select'])
const { t, locale } = useI18n(),
  route = useRoute(),
  router = useRouter()
const filter = ref(''),
  items = ref([]),
  total = ref(0),
  busy = ref(false),
  error = ref(''),
  confirm = ref(null),
  removing = ref(false),
  removeError = ref('')
let serial = 0,
  timer = null,
  retryAppend = false
const activeId = computed(() => props.selectedId || route.query.session)
const dateFormat = computed(
  () =>
    new Intl.DateTimeFormat(locale.value, {
      day: 'numeric',
      month: 'long',
      year: 'numeric',
    }),
)
const timeFormat = computed(
  () =>
    new Intl.DateTimeFormat(locale.value, {
      hour: '2-digit',
      minute: '2-digit',
    }),
)
function day(date) {
  const today = new Date(),
    yesterday = new Date(today)
  yesterday.setDate(yesterday.getDate() - 1)
  if (date.toDateString() === today.toDateString()) return t('research.today')
  if (date.toDateString() === yesterday.toDateString())
    return t('research.yesterday')
  return dateFormat.value.format(date)
}
const groups = computed(() => {
  const days = new Map()
  const sorted = [...items.value].sort(
    (a, b) => Date.parse(b.created_at) - Date.parse(a.created_at),
  )
  for (const row of sorted) {
    const label = day(new Date(row.created_at))
    if (!days.has(label)) days.set(label, [])
    days.get(label).push(row)
  }
  return [...days.entries()]
})
async function load(append = false) {
  const current = ++serial
  busy.value = true
  error.value = ''
  try {
    const params = new URLSearchParams({
      limit: '50',
      offset: String(append ? items.value.length : 0),
      q: filter.value,
    })
    const page = await api('/api/search/sessions?' + params)
    if (serial !== current) return
    items.value = append ? [...items.value, ...page.items] : page.items
    total.value = page.total
  } catch (e) {
    if (current === serial) {
      retryAppend = append
      error.value = e.message
    }
  } finally {
    if (current === serial) busy.value = false
  }
}
watch(
  [filter, () => props.refresh, () => session.me?.username],
  () => {
    clearTimeout(timer)
    ++serial
    confirm.value = null
    error.value = ''
    items.value = []
    total.value = 0
    if (session.me && !session.me.anonymous) {
      busy.value = true
      timer = setTimeout(() => load(), filter.value ? 180 : 0)
    }
  },
  { immediate: true },
)
onUnmounted(() => {
  clearTimeout(timer)
  ++serial
})
function askRemove(id) {
  removeError.value = ''
  confirm.value = id
}
async function remove() {
  if (removing.value) return
  const id = confirm.value
  removing.value = true
  removeError.value = ''
  try {
    await api(
      '/api/search/sessions' + (id === '*' ? '' : '/' + encodeURIComponent(id)),
      { method: 'DELETE' },
    )
    confirm.value = null
    emit('removed', id)
    if (route.name === 'search' && (id === '*' || route.query.session === id))
      await router.push({ name: 'search' })
    await load()
  } catch (e) {
    removeError.value = e.message
  } finally {
    removing.value = false
  }
}
function newQuestion() {
  window.dispatchEvent(new Event('librarian:history-navigate'))
  emit('new')
  router.push({ name: 'search' })
}
function select(id) {
  window.dispatchEvent(new Event('librarian:history-navigate'))
  emit('select')
  router.push({ name: 'search', query: { session: id } })
}
</script>
<template>
  <section class="rs-history" :aria-label="t('research.history')">
    <div class="rs-history-head">
      <button class="rs-btn rs-new" @click="newQuestion">
        <UiIcon name="plus" /> {{ t('research.newQuestion') }}
      </button>
      <input
        v-model="filter"
        class="rs-input"
        type="search"
        :placeholder="t('research.historySearch')"
        :aria-label="t('research.historySearch')"
      />
    </div>
    <div class="rs-history-scroll">
      <div v-if="error" class="rs-history-message" role="alert">
        {{ t('research.loadError') }}
        <span>{{ error }}</span>
        <button class="rs-link" @click="load(retryAppend)">
          {{ t('research.repeat') }}
        </button>
      </div>
      <div
        v-if="busy && !items.length"
        class="rs-history-skeleton"
        role="status"
        :aria-label="t('research.loading')"
      >
        <span v-for="n in 4" :key="n" aria-hidden="true"></span>
      </div>
      <p
        v-else-if="!items.length && !error"
        class="rs-muted rs-history-message"
        aria-live="polite"
      >
        {{ filter ? t('research.noMatches') : t('research.emptyHistory') }}
      </p>
      <div v-for="[label, rows] in groups" :key="label" class="rs-history-day">
        <h3>{{ label }}</h3>
        <div
          v-for="item in rows"
          :key="item.id"
          class="rs-history-item"
          :class="{ active: activeId === item.id }"
        >
          <button
            class="rs-history-select"
            :title="item.question"
            :aria-current="activeId === item.id ? 'true' : undefined"
            @click="select(item.id)"
          >
            <time :datetime="item.created_at">{{
              timeFormat.format(new Date(item.created_at))
            }}</time
            ><span>{{ item.question }}</span>
          </button>
          <button
            class="rs-delete"
            :aria-label="t('research.delete') + ' — ' + item.question"
            :title="t('research.delete')"
            @click="askRemove(item.id)"
          >
            <UiIcon name="trash" />
          </button>
        </div>
      </div>
      <button
        v-if="items.length < total && !error"
        class="rs-btn"
        :disabled="busy"
        @click="load(true)"
      >
        {{ t('research.pageMore') }}
      </button>
      <button
        v-if="items.length && !confirm"
        class="rs-btn quiet"
        @click="askRemove('*')"
      >
        {{ t('research.clear') }}
      </button>
    </div>
    <ShellDialog
      v-if="confirm"
      :title="confirm === '*' ? t('research.clear') : t('research.delete')"
      :locked="removing"
      @close="confirm = null"
    >
      <p>
        {{
          t(confirm === '*' ? 'research.confirmClear' : 'research.confirmOne')
        }}
      </p>
      <p v-if="confirm !== '*'" class="rs-history-target">
        {{ items.find((item) => item.id === confirm)?.question }}
      </p>
      <p v-if="removeError" role="alert">{{ removeError }}</p>
      <div class="rs-actions">
        <button class="rs-btn" :disabled="removing" @click="confirm = null">
          {{ t('research.cancel') }}</button
        ><button class="rs-btn primary" :disabled="removing" @click="remove">
          {{ t('research.delete') }}
        </button>
      </div>
    </ShellDialog>
  </section>
</template>
