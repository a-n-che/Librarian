<script setup>
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { documentLinks } from '../search-model.js'
import { session } from '../api.js'
import { effectiveTheme } from '../preferences.js'
import '../search-ui.css'
const props = defineProps({
  finding: { type: Object, default: null },
  wide: Boolean,
})
const emit = defineEmits(['close', 'resize'])
const { t } = useI18n(),
  route = useRoute(),
  router = useRouter()
const frame = ref(null),
  headings = ref([]),
  error = ref(false),
  busy = ref(true),
  currentHeading = ref(''),
  sourcePath = ref(''),
  docName = ref('')
const sourceAvailable = ref(null),
  archiveAvailable = ref(null)
const id = computed(() => props.finding?.document_id || route.params.id || '')
const anchor = computed(
  () => props.finding?.links?.anchor || route.query.anchor || '',
)
const name = computed(
  () =>
    props.finding?.document_name ||
    docName.value ||
    route.query.name ||
    t('research.document'),
)
const links = computed(() => {
  const found = props.finding
  const hasMd = !found || (found.available && !!found.links?.md)
  const listedSource = found && found.available && !!found.links?.source
  return documentLinks(id.value, anchor.value, effectiveTheme.value, {
    md: hasMd,
    source: found
      ? listedSource && sourceAvailable.value !== false
      : sourceAvailable.value === true,
    archive: archiveAvailable.value === true,
  })
})
const separate = computed(
  () =>
    router.resolve({
      name: 'document',
      params: { id: id.value },
      query: {
        anchor: String(anchor.value).replace(/^#/, ''),
        name: name.value,
      },
    }).href,
)
watch(
  () => links.value.preview,
  () => {
    error.value = false
    headings.value = []
    currentHeading.value = ''
    busy.value = true
    sourcePath.value = ''
    docName.value = ''
    sourceAvailable.value = null
    archiveAvailable.value = null
  },
)
function loaded() {
  busy.value = false
  try {
    const page = frame.value.contentDocument
    if (
      !page ||
      page.contentType !== 'text/html' ||
      !page.body ||
      page.location.pathname !==
        '/api/documents/md/' + encodeURIComponent(id.value) + '/'
    )
      throw Error()
    docName.value = page.title
    sourceAvailable.value =
      page.head.querySelector('meta[name="source-available"]')?.content ===
      'true'
    archiveAvailable.value =
      page.head.querySelector('meta[name="archive-available"]')?.content ===
      'true'
    headings.value = [
      ...page.querySelectorAll('h1[id],h2[id],h3[id],h4[id],h5[id],h6[id]'),
    ]
      .map((h) => ({ id: h.id, text: h.textContent.trim() }))
      .filter((h) => h.text)
    sourcePath.value =
      page.querySelector('meta[name="source-path"]')?.content || ''
    const hash = links.value.preview.split('#')[1]
    if (hash) page.getElementById(hash)?.scrollIntoView({ block: 'center' })
  } catch {
    error.value = true
  }
}
function jump() {
  if (currentHeading.value)
    frame.value?.contentDocument
      ?.getElementById(currentHeading.value)
      ?.scrollIntoView()
}
</script>
<template>
  <section class="rs-document" :aria-label="t('research.preview')">
    <div class="rs-document-controls">
      <header>
        <h2 :title="name">{{ name }}</h2>
        <span
          v-if="sourcePath && session.me?.role === 'ADMIN'"
          class="rs-muted rs-doc-path" :title="sourcePath"
          >{{ sourcePath }}</span
        >
        <div class="rs-actions">
          <button v-if="finding" class="rs-btn rs-expand" @click="emit('resize')">
            {{ t(wide ? 'research.shrink' : 'research.expand') }}
          </button>
          <a
            v-if="finding && links.preview && !error"
            class="rs-btn"
            :href="separate"
            target="_blank"
            rel="noopener noreferrer"
            >{{ t('research.anotherTab') }} ↗</a
          >
          <button v-if="finding" class="rs-btn" @click="emit('close')">
            {{ t('research.close') }}
          </button>
        </div>
      </header>
      <div class="rs-doc-tools">
        <label v-if="headings.length"
          >{{ t('research.contents') }}
          <select v-model="currentHeading" @change="jump">
            <option value="">—</option>
            <option v-for="h in headings" :key="h.id" :value="h.id">
              {{ h.text }}
            </option>
          </select></label
        >
        <a v-if="links.source" class="rs-link" :href="links.source" download>{{
          t('research.sourceDownload')
        }}</a>
        <a
          v-if="links.archive && !error"
          class="rs-link"
          :href="links.archive"
          download
          >{{ t('research.mdDownload') }}</a
        >
      </div>
    </div>
    <p v-if="error || !links.preview" role="alert">
      {{ t('research.docError') }}
    </p>
    <p v-else-if="busy" role="status">{{ t('research.loading') }}</p>
    <iframe
      v-if="!error && links.preview"
      :key="links.preview"
      ref="frame"
      :src="links.preview"
      :title="t('research.preview') + ' — ' + name"
      sandbox="allow-same-origin"
      referrerpolicy="no-referrer"
      @load="loaded"
    ></iframe>
  </section>
</template>
