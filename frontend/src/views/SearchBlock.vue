<script setup>
import { computed, ref, nextTick, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { documentLinks, highlights } from '../search-model.js'
import UiIcon from '../components/UiIcon.vue'

const props = defineProps({
  group: Object,
  number: Number,
  original: String,
  asIs: Boolean,
  editable: Boolean,
  accessibleIds: Set,
  blockNumbers: Object,
  busy: Boolean,
  interrupted: Boolean,
  diagnostics: Boolean,
  scores: Object,
  showFirst: { type: Number, default: 3 },
})
const emit = defineEmits([
  'retry',
  'view',
  'filter',
  'close-matches',
  'broaden',
  'edit-question',
])
const { t } = useI18n()
const expanded = ref(false),
  edits = ref(null),
  submitted = ref(false),
  editor = ref(null)
const findings = computed(() =>
  (props.group.block?.findings || []).map((finding) => ({
    ...finding,
    access: documentLinks(finding.document_id, finding.links?.anchor, 'light', {
      source: finding.available && !!finding.links?.source,
      md: finding.available && !!finding.links?.md,
    }),
  })),
)
const names = computed(() =>
  [...new Set(findings.value.map((f) => f.kb_name).filter(Boolean))].join(', '),
)
const docCount = computed(
  () => new Set(findings.value.map((f) => f.document_id)).size,
)
const valid = computed(() => edits.value?.every((q) => q.text.trim()))
const words = computed(
  () => [props.original, ...props.group.questions.map((q) => q.text)].join(' '),
)
watch(
  () => [props.group.root.id, props.group.block?.findings.map((f) => f.chunk_id).join(',')].join('/'),
  () => {
    expanded.value = false
  },
)
watch(() => props.group.block, () => {
  if (submitted.value) {
    edits.value = null
    submitted.value = false
  }
})
function edit() {
  if (props.asIs) return emit('edit-question')
  edits.value = props.group.questions.map(({ id, type, text, parent }) => ({
    id,
    type,
    text,
    parent: parent ?? null,
  }))
  nextTick(() => editor.value?.querySelector('input')?.focus())
}
function send() {
  if (!valid.value || props.busy) return
  const questions = edits.value.map((q) => ({ ...q, text: q.text.trim() }))
  submitted.value = true
  emit('retry', questions)
}
</script>

<template>
  <article class="rs-block">
    <header class="rs-block-head">
      <form
        v-if="edits"
        ref="editor"
        class="rs-edit"
        @submit.prevent="send"
        @keydown.esc.prevent="edits = null"
      >
        <label v-for="(q, idx) in edits" :key="q.id"
          ><span>{{
            t('research.subLabel', { number: number + '.' + (idx + 1) })
          }}</span
          ><input v-model="q.text" :disabled="busy" required
        /></label>
        <div class="rs-actions">
          <button class="rs-btn primary" :disabled="!valid || busy">
            {{ t('research.save') }}</button
          ><button class="rs-btn" type="button" @click="edits = null">
            {{ t('research.cancel') }}
          </button>
        </div>
      </form>
      <template v-else>
        <div class="rs-lines">
          <strong v-if="asIs">{{ t('research.asIs') }}</strong>
          <div
            v-for="(q, idx) in group.questions"
            v-else
            :key="q.id"
            :class="{ 'rs-refinement': idx }"
          >
            <span class="rs-number">{{
              group.questions.length === 1 ? number : number + '.' + (idx + 1)
            }}</span
            ><span>{{ q.text }}</span>
          </div>
        </div>
        <button
          v-if="editable && !busy"
          class="rs-btn quiet"
          :title="t('research.editSubs')"
          @click="edit"
        >
          <UiIcon name="pencil" />
          {{ t('research.edit') }}
        </button>
      </template>
    </header>
    <div v-if="busy || !group.block" class="rs-pending" role="status">
      <span v-if="!interrupted" class="spin" aria-hidden="true"></span>
      {{ t(interrupted ? 'research.incomplete' : 'research.searching') }}
      <div v-if="!interrupted" class="rs-skeleton" aria-hidden="true"><i></i><i></i><i></i></div>
    </div>
    <div v-else class="rs-block-body">
      <div class="rs-result-meta">
        <strong><UiIcon :name="{found: 'check', partial: 'half', not_found: 'dash'}[group.block.status]" />
          {{ t('research.' + group.block.status) }}</strong
        ><span v-if="findings.length"
          >{{ t('research.documents', { count: docCount })
          }}<template v-if="names"> · {{ names }}</template></span
        >
      </div>
      <p v-if="group.block.refinement_note" class="rs-muted">
        {{ t('research.refineMissing') }}
      </p>
      <template v-if="!findings.length">
        <p>{{ t('research.emptyBlock') }}</p>
        <div v-if="editable" class="rs-actions">
          <button class="rs-btn" @click="emit('close-matches')">
            {{ t('research.showClose') }}
          </button>
          <button class="rs-btn" @click="edit">
            {{
              asIs
                ? t('research.edit')
                : t('research.editSubs')
            }}
          </button>
          <button class="rs-btn" @click="emit('broaden')">
            {{ t('research.broaden') }}
          </button>
        </div>
      </template>
      <div
        v-for="finding in expanded ? findings : findings.slice(0, showFirst)"
        :key="finding.chunk_id"
        class="rs-finding"
        :class="{
          'rs-unavailable': !finding.access.source && !finding.access.preview,
        }"
      >
        <strong class="rs-file-name">{{
          finding.document_name || t('research.document')
        }}</strong>
        <div class="rs-crumb">
          <button
            v-if="
              accessibleIds?.has(finding.kb_id) &&
              finding.kb_name &&
              editable
            "
            class="rs-link"
            @click="emit('filter', finding.kb_id)"
          >
            {{ finding.kb_name }}</button
          ><span v-else>{{ finding.kb_name }}</span
          ><template v-for="(heading, i) in finding.heading_chain" :key="i">
            / {{ heading }}</template
          >
        </div>
        <p class="rs-fragment">
          <template
            v-for="(part, i) in highlights(finding.fragment, words)"
            :key="i"
            ><mark v-if="part.match">{{ part.value }}</mark
            ><template v-else>{{ part.value }}</template></template
          >
        </p>
        <div v-if="finding.also_in_sub_question_id" class="rs-muted">
          {{
            t('research.alsoIn', {
              id: blockNumbers[finding.also_in_sub_question_id] ?? finding.also_in_sub_question_id,
            })
          }}
        </div>
        <div v-if="finding.kb_updating" class="rs-muted">
          {{ t('research.updating') }}
        </div>
        <div v-if="diagnostics" class="rs-muted">
          {{ t('research.rankScore', { score: finding.score?.toFixed(5) }) }}
          <template v-if="scores?.[finding.chunk_id]">
            · {{ t('research.vectorScore') }}
            {{ scores[finding.chunk_id].vector?.toFixed(3) ?? '—' }} ·
            {{ t('research.textScore') }}
            {{ scores[finding.chunk_id].fulltext?.toFixed(3) ?? '—' }} ·
            {{
              t(
                scores[finding.chunk_id].record_type === 'SUMMARY'
                  ? 'research.summaryChunk'
                  : 'research.textChunk',
              )
            }}
          </template>
        </div>
        <div
          v-if="finding.access.source || finding.access.preview"
          class="rs-actions"
        >
          <button
            v-if="finding.access.preview"
            class="rs-btn"
            @click="emit('view', finding)"
          >
            <UiIcon name="eye" />{{ t('research.view') }}</button
          ><a
            v-if="finding.access.source"
            class="rs-btn"
            :href="finding.access.source"
            download
            ><UiIcon name="download" />{{ t('research.download') }}</a
          >
        </div>
        <small v-else>{{ t('research.unavailable') }}</small>
      </div>
      <button
        v-if="findings.length > showFirst"
        class="rs-btn quiet rs-more"
        :aria-expanded="expanded"
        @click="expanded = !expanded"
      >
        {{
          expanded
            ? t('research.less')
            : t('research.more', { count: findings.length - showFirst })
        }}
      </button>
    </div>
  </article>
</template>
