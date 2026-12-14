<script setup>
import { computed, ref, watch, nextTick, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { api, session, refreshSession } from '../api.js'
import {
  applyEvent,
  replaceRetriedBlock,
  kbSelection,
  questionGroups,
  sharedSearch,
  searchLocation,
} from '../search-model.js'
import HistoryList from './HistoryList.vue'
import SearchBlock from './SearchBlock.vue'
import DocumentView from './DocumentView.vue'
import '../search-ui.css'

const { t, locale } = useI18n(),
  route = useRoute(),
  router = useRouter()
function inputError(e) {
  return e.status === 413 ? t('research.requestTooLarge') : e.message
}
const draft = ref(''),
  title = ref(''),
  editing = ref(true),
  textarea = ref(null)
const kbMode = ref('AUTO'),
  selected = ref([]),
  picker = ref(false),
  filter = ref(''),
  nextMode = ref('AUTO'),
  nextIds = ref([])
const busy = ref(false),
  reconnecting = ref(false),
  stopped = ref(false),
  error = ref(''),
  historyRefresh = ref(0)
const sessionId = ref(''),
  sessionChoice = ref(null),
  revisions = ref([]),
  revisionNo = ref(0),
  viewingSnapshot = ref(false),
  fetchingSnapshot = ref(false)
const finding = ref(null),
  wide = ref(false),
  diag = ref(false),
  busyBlock = ref(''),
  anonymousBases = ref(null),
  failedBlock = ref(null)
const empty = () => ({
  mode: '',
  blocks: [],
  sub_questions: [],
  used_kb_ids: [],
  degraded: false,
  elapsed_ms: null,
})
const snapshot = ref(empty())
const degradedNotice = computed(() => {
  const reason = snapshot.value.degraded_reason
  const fallback = t('research.degraded')
  return ['timeout', 'unavailable', 'invalid_response', 'context_length'].includes(reason)
    ? t('research.degraded_' + reason) + ' ' + fallback
    : fallback
})
const showFirst = ref(3)
const groups = computed(() =>
  questionGroups(
    snapshot.value.sub_questions,
    snapshot.value.blocks,
    title.value,
  ),
)
const authenticated = computed(() =>
  Boolean(session.me && !session.me.anonymous),
)
const revision = computed(() => revisions.value[revisionNo.value])
const latest = computed(
  () =>
    !viewingSnapshot.value || revisionNo.value === revisions.value.length - 1,
)
const currentKbs = computed(() => session.kbs || [])
const accessibleIds = computed(() => new Set(currentKbs.value.map((kb) => kb.id)))
const expandedAccess = computed(() => authenticated.value && anonymousBases.value &&
  currentKbs.value.some((kb) => !anonymousBases.value.has(kb.id)))
const blockNumbers = computed(() => Object.fromEntries(groups.value.map((group, i) => [group.root.id, i + 1])))
const visibleBases = computed(() =>
  currentKbs.value.filter((k) =>
    k.name
      .toLocaleLowerCase()
      .includes(filter.value.trim().toLocaleLowerCase()),
  ),
)
const selectedName = computed(() =>
  kbMode.value === 'EXPLICIT'
    ? t('research.explicit', { count: selected.value.length })
    : t(kbMode.value === 'ALL' ? 'research.all' : 'research.auto'),
)
const usedNames = computed(() =>
  snapshot.value.used_kb_ids
    .map(
      (id) =>
        currentKbs.value.find((k) => k.id === id)?.name ||
        snapshot.value.blocks
          .flatMap((b) => b.findings)
          .find((f) => f.kb_id === id)?.kb_name,
    )
    .filter(Boolean)
    .join(', '),
)
let serial = 0,
  source = null,
  controller = null
let writtenUrl = ''
function cancelOutstanding() {
  ++serial
  source?.close()
  source = null
  controller?.abort()
  controller = null
  reconnecting.value = false
  busy.value = false
  busyBlock.value = ''
  fetchingSnapshot.value = false
}
function reset() {
  cancelOutstanding()
  draft.value = ''
  title.value = ''
  editing.value = true
  error.value = ''
  stopped.value = false
  revisions.value = []
  revisionNo.value = 0
  sessionId.value = ''
  sessionChoice.value = null
  viewingSnapshot.value = false
  snapshot.value = empty()
  showFirst.value = 3
  kbMode.value = 'AUTO'
  selected.value = []
  picker.value = false
  finding.value = null
  wide.value = false
  anonymousBases.value = null
  failedBlock.value = null
  diag.value = false
}
function newQuestion() {
  reset()
  if (route.hash || Object.keys(route.query).length)
    router.push({ name: 'search' })
  nextTick(() => textarea.value?.focus())
}
function displayRevision(index) {
  const rev = revisions.value[index]
  if (!rev) return
  revisionNo.value = index
  draft.value = rev.question
  title.value = rev.question
  snapshot.value = rev.answer_snapshot || empty()
  const selection = snapshot.value.kb_mode ? snapshot.value : sessionChoice.value
  if (selection) {
    kbMode.value = selection.kb_mode
    selected.value = selection.kb_ids || []
  }
  editing.value = false
  viewingSnapshot.value = true
  error.value = ''
  finding.value = null
  wide.value = false
}
async function selectRevision(index) {
  displayRevision(index)
  if (!sessionId.value || !revision.value) return
  const target = { name: 'search', query: { session: sessionId.value, revision: revision.value.id } }
  writtenUrl = router.resolve(target).fullPath
  await router.replace(target)
}
async function openSnapshot(id, requestedRevision = route.query.revision) {
  reset()
  fetchingSnapshot.value = true
  const op = serial
  try {
    const detail = await api('/api/search/sessions/' + encodeURIComponent(id))
    if (op !== serial) return
    sessionId.value = detail.id
    if (Number.isInteger(detail.show_first)) showFirst.value = detail.show_first
    revisions.value = detail.revisions || []
    sessionChoice.value = { kb_mode: detail.kb_mode || 'AUTO', kb_ids: detail.kb_ids || [] }
    kbMode.value = detail.kb_mode || 'AUTO'
    selected.value = detail.kb_ids || []
    const index = requestedRevision
      ? revisions.value.findIndex((rev) => rev.id === requestedRevision)
      : revisions.value.length - 1
    if (index < 0) {
      error.value = t('research.revisionMissing')
      return
    }
    displayRevision(index)
  } catch (e) {
    if (op === serial) error.value = e.message
  } finally {
    if (op === serial) fetchingSnapshot.value = false
  }
}
function startPicker() {
  nextMode.value = kbMode.value
  nextIds.value = [...selected.value]
  filter.value = ''
  picker.value = !picker.value
}
function toggleKb(kb) {
  nextIds.value = nextIds.value.includes(kb)
    ? nextIds.value.filter((id) => id !== kb)
    : [...nextIds.value, kb]
  nextMode.value = nextIds.value.length ? 'EXPLICIT' : 'AUTO'
}
function applyPicker() {
  kbMode.value = nextMode.value
  selected.value = kbMode.value === 'EXPLICIT' ? [...nextIds.value] : []
  picker.value = false
}
function editQuestion() {
  draft.value = title.value
  editing.value = true
  nextTick(() => textarea.value?.focus())
}
function cancelEdit() {
  editing.value = false
  draft.value = title.value
}
function closePreview() {
  finding.value = null
  wide.value = false
}
function stop() {
  cancelOutstanding()
  stopped.value = true
}
function watchStream(id, op, newSessionId) {
  // The URL is constructed from the server-issued identifier on our origin.
  const stream = new EventSource(
    '/api/search/' + encodeURIComponent(id) + '/events',
  )
  source = stream
  stream.onopen = () => {
    if (op === serial) reconnecting.value = false
  }
  stream.onerror = () => {
    if (op !== serial) return
    if (stream.readyState === EventSource.CLOSED) {
      busy.value = false
      error.value = t('research.connectionError')
    } else reconnecting.value = true
  }
  const finish = () => {
    stream.close()
    source = null
    busy.value = false
    reconnecting.value = false
  }
  for (const name of [
    'search.accepted',
    'search.framework',
    'search.block',
    'search.done',
    'search.failed',
  ]) {
    stream.addEventListener(name, async (event) => {
      if (op !== serial) return
      try {
        const data = JSON.parse(event.data)
        if (name === 'search.failed') {
          error.value = data.message || t('research.connectionError')
          finish()
          return
        }
        snapshot.value = applyEvent(snapshot.value, name, data)
        if (name === 'search.framework' && Number.isInteger(data.show_first)) {
          showFirst.value = data.show_first
        }
        if (name === 'search.done') {
          finish()
          // A first search is persisted at completion. A failed or stopped
          // first attempt must be retried through POST /api/search.
          if (newSessionId) sessionId.value = newSessionId
          if (authenticated.value && sessionId.value) {
            ++historyRefresh.value
            try {
              const saved = await api(
                '/api/search/sessions/' + encodeURIComponent(sessionId.value),
              )
              if (op === serial) {
                revisions.value = saved.revisions || []
                sessionChoice.value = { kb_mode: saved.kb_mode || 'AUTO', kb_ids: saved.kb_ids || [] }
                revisionNo.value = Math.max(0, revisions.value.length - 1)
              }
            } catch (e) {
              if (op === serial && e.status !== 404) error.value = e.message
            }
          }
        }
      } catch {
        if (op === serial) {
          error.value = t('research.connectionError')
          finish()
        }
      }
    })
  }
}
async function run({ close = false } = {}) {
  const question = draft.value.trim()
  if (!question || busy.value) return
  cancelOutstanding()
  const op = serial
  controller = new AbortController()
  const existing = authenticated.value && sessionId.value && !close
  const body = { question, ...kbSelection(kbMode.value, selected.value) }
  const url = existing
    ? '/api/search/sessions/' +
      encodeURIComponent(sessionId.value) +
      '/question'
    : '/api/search' + (close ? '?show_close=true' : '')
  busy.value = true
  error.value = ''
  stopped.value = false
  anonymousBases.value = authenticated.value ? null : new Set(accessibleIds.value)
  failedBlock.value = null
  viewingSnapshot.value = false
  title.value = question
  editing.value = false
  picker.value = false
  finding.value = null
  wide.value = false
  snapshot.value = empty()
  try {
    const reply = await api(url, {
      method: 'POST',
      body,
      signal: controller.signal,
    })
    if (op !== serial) return
    if (!existing) sessionId.value = ''
    watchStream(
      reply.search_id,
      op,
      !existing && authenticated.value ? reply.search_id : null,
    )
    if (!route.query.session) {
      const kbs =
        kbMode.value === 'EXPLICIT'
          ? selected.value.join(',')
          : kbMode.value === 'ALL'
            ? 'all'
            : ''
      const target = searchLocation(question, kbs)
      const url = router.resolve(target).fullPath
      if (route.fullPath !== url) {
        writtenUrl = url
        try {
          await router.replace(target)
        } catch {
          // The search has already started. A browser URL-size limit must
          // not interrupt the event stream for a long question.
          writtenUrl = ''
        }
      }
    }
  } catch (e) {
    if (op === serial) {
      busy.value = false
      error.value = inputError(e)
      editing.value = true
    }
  }
}
async function retryBlock(group, questions, close = false) {
  if (busyBlock.value || busy.value || !latest.value) return
  const op = serial
  busyBlock.value = group.root.id
  failedBlock.value = null
  error.value = ''
  try {
    const updatedQuestions = group.questions.map((q) => {
      const edit = questions?.find((item) => item.id === q.id)
      if (!edit || edit.text === q.text) return q
      const next = { ...q, text: edit.text, original_text: q.original_text ?? q.text }
      delete next.search_hint
      delete next.kb_hints
      return next
    })
    let data, usedBases = []
    if (sessionId.value && authenticated.value) {
      data = await api('/api/search/sessions/' + encodeURIComponent(sessionId.value) +
        '/blocks/' + encodeURIComponent(group.root.id) + '/retry', {
        method: 'POST', body: {
          ...(questions ? { sub_questions: questions } : {}),
          ...(close ? { show_close: true } : {}),
        },
      })
    } else {
      const block = updatedQuestions.map(({ id, type, text, parent, search_hint, kb_hints }) => ({
        id, type, text, parent, search_hint, kb_hints,
      }))
      const answer = await api('/api/search' + (close ? '?show_close=true' : ''), {
        method: 'POST', body: {
          question: title.value, ...kbSelection(kbMode.value, selected.value), block, stream: false,
        },
      })
      data = answer.blocks[0]
      usedBases = answer.used_kb_ids || []
    }
    if (op !== serial) return
    const updated = replaceRetriedBlock(snapshot.value, data, updatedQuestions, usedBases)
    snapshot.value = updated
    if (revision.value) revision.value.answer_snapshot = updated
  } catch (e) {
    if (op === serial) {
      failedBlock.value = { group, questions, close }
      error.value = inputError(e)
    }
  } finally {
    if (op === serial) busyBlock.value = ''
  }
}
function setOnly(id) {
  kbMode.value = id ? 'EXPLICIT' : 'ALL'
  selected.value = id ? [id] : []
  draft.value = title.value
  run()
}
function keydown(e) {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    run()
  }
  if (e.key === 'Escape' && title.value) {
    editing.value = false
    draft.value = title.value
  }
}
async function loadRoute() {
  if (!session.ready || route.name !== 'search') return
  if (writtenUrl && writtenUrl === route.fullPath) {
    writtenUrl = ''
    return
  }
  if (route.query.session) {
    if (authenticated.value) await openSnapshot(String(route.query.session))
    else {
      reset()
      session.loginOpen = true
    }
    return
  }
  reset()
  const link = sharedSearch(route.fullPath, route.query)
  if (!link.q) return
  const question = String(link.q)
  const all = link.kbs === 'all'
  const tokens = String(all ? '' : link.kbs || '')
    .split(',')
    .filter(Boolean)
  const ids = tokens
    .map(
      (token) =>
        currentKbs.value.find((k) => k.id === token || k.name === token)?.id,
    )
    .filter(Boolean)
  if (tokens.length && tokens.length !== ids.length) {
    draft.value = question
    error.value = t('research.inaccessibleBases')
    return
  }
  draft.value = question
  kbMode.value = ids.length ? 'EXPLICIT' : all ? 'ALL' : 'AUTO'
  selected.value = ids
  if (authenticated.value) {
    const op = serial
    try {
      // Question text stays out of request targets and proxy access logs.
      const saved = await api('/api/search/sessions/resolve', {
        method: 'POST', body: { question, ...kbSelection(kbMode.value, ids) },
      })
      if (op !== serial) return
      await router.replace({ name: 'search', query: { session: saved.session_id, revision: saved.revision_id } })
      return
    } catch (e) {
      if (op !== serial) return
      if (e.status !== 404) {
        error.value = e.message
        return
      }
    }
  }
  await run()
}
watch(
  () => [
    session.ready,
    route.name,
    route.query.session,
    route.query.revision,
    route.query.q,
    route.query.kbs,
    route.hash,
  ],
  loadRoute,
  { immediate: true },
)
watch(
  () => session.me?.username,
  (now, old) => {
    if (old && old !== now) {
      reset()
      if (route.hash || Object.keys(route.query).length)
        router.replace({ name: 'search' })
    } else if (now && !old) {
      if (route.query.session) openSnapshot(String(route.query.session))
    }
  },
)
onMounted(() => window.addEventListener('librarian:new-question', newQuestion))
watch(
  () => Boolean(finding.value),
  (open) => {
    window.dispatchEvent(new CustomEvent('librarian:preview', { detail: open }))
  },
)
onUnmounted(() => {
  window.dispatchEvent(new CustomEvent('librarian:preview', { detail: false }))
  window.removeEventListener('librarian:new-question', newQuestion)
  cancelOutstanding()
})
</script>

<template>
  <Teleport v-if="authenticated && !finding" to="#section-nav"
    ><HistoryList
      :selected-id="sessionId"
      :refresh="historyRefresh"
      @new="newQuestion"
      @removed="
        (id) => {
          if (id === '*' || id === sessionId) newQuestion()
        }
      "
  /></Teleport>
  <div class="rs-layout" :class="{ 'with-doc': finding, 'doc-wide': wide }">
    <main class="rs-search">
      <p v-if="fetchingSnapshot" role="status">{{ t('research.loading') }}</p>
      <template v-else>
        <form v-if="editing" class="rs-ask" @submit.prevent="run()">
          <div class="rs-compose">
            <textarea
              ref="textarea"
              v-model="draft"
              rows="3"
              :aria-label="t('research.question')"
              :placeholder="t('research.questionPlaceholder')"
              @keydown="keydown"
            ></textarea>
            <div class="rs-ask-foot">
              <div
                class="rs-picker"
                @keydown.esc.stop.prevent="picker = false"
                @focusout="
                  (e) => {
                    if (!e.currentTarget.contains(e.relatedTarget))
                      picker = false
                  }
                "
              >
                <button
                  type="button"
                  class="rs-btn quiet"
                  :aria-expanded="picker"
                  @click="startPicker"
                >
                  {{ t('research.selectBases') }}: {{ selectedName }} ⌄
                </button>
                <div
                  v-if="picker"
                  class="rs-menu"
                  role="group"
                  :aria-label="t('research.selectBases')"
                >
                  <label
                    ><input
                      type="radio"
                      value="AUTO"
                      v-model="nextMode"
                      @change="nextIds = []"
                    />{{ t('research.auto') }}</label
                  >
                  <label
                    ><input
                      type="radio"
                      value="ALL"
                      v-model="nextMode"
                      @change="nextIds = []"
                    />{{ t('research.all') }} ({{ currentKbs.length }})</label
                  >
                  <div class="rs-picker-label">
                    {{ t('research.selectManually') }}
                  </div>
                  <input
                    type="search"
                    v-model="filter"
                    :aria-label="t('research.baseSearch')"
                    :placeholder="t('research.baseSearch')"
                    class="rs-input"
                  />
                  <div class="rs-kbs">
                    <label
                      v-for="kb in visibleBases"
                      :key="kb.id"
                      :title="kb.description"
                      ><input
                        type="checkbox"
                        :checked="nextIds.includes(kb.id)"
                        @change="toggleKb(kb.id)"
                      />{{ kb.name }}</label
                    ><small v-if="!visibleBases.length">{{
                      t('research.noMatches')
                    }}</small>
                  </div>
                  <div class="rs-actions">
                    <button
                      type="button"
                      class="rs-btn"
                      @click="picker = false"
                    >
                      {{ t('research.cancel') }}</button
                    ><button
                      type="button"
                      class="rs-btn primary"
                      @click="applyPicker"
                    >
                      {{ t('research.apply') }}
                    </button>
                  </div>
                </div>
              </div>
              <div class="rs-actions">
                <button
                  v-if="title"
                  type="button"
                  class="rs-btn quiet"
                  @click="cancelEdit"
                >
                  {{ t('research.cancel') }}
                </button>
                <button
                  class="rs-btn primary"
                  :disabled="!draft.trim() || busy || !currentKbs.length"
                >
                  {{ t(title ? 'research.save' : 'research.ask') }}
                </button>
              </div>
            </div>
          </div>
          <div class="rs-ask-meta">
            <span>{{ t('research.example') }}</span
            ><span>{{
              t('research.characters', { count: [...draft].length })
            }}</span>
          </div>
        </form>
        <header v-if="title && !editing" class="rs-question">
          <div>
            <h1>{{ title }}</h1>
            <button
              v-if="!busy && !busyBlock"
              class="rs-btn quiet"
              @click="editQuestion"
            >
              {{ t('research.edit') }}
            </button>
          </div>
          <nav
            v-if="revisions.length > 1 && !busy && !busyBlock"
            :aria-label="t('research.history')"
          >
            <button
              class="rs-btn"
              :disabled="revisionNo === 0"
              :aria-label="t('research.prev')"
              @click="selectRevision(revisionNo - 1)"
            >
              ‹</button
            ><span>{{
              t('research.revisions', {
                n: revisionNo + 1,
                total: revisions.length,
              })
            }}</span
            ><button
              class="rs-btn"
              :disabled="revisionNo === revisions.length - 1"
              :aria-label="t('research.next')"
              @click="selectRevision(revisionNo + 1)"
            >
              ›
            </button>
          </nav>
          <p v-if="usedNames" class="rs-muted">
            {{ t('research.basesUsed', { names: usedNames }) }}
          </p>
        </header>
        <div v-if="session.kbsError && !title" class="rs-notice" role="alert">
          {{ t('research.loadError') }}
          <button class="rs-btn" @click="refreshSession">
            {{ t('research.repeat') }}
          </button>
        </div>
        <div
          v-else-if="!currentKbs.length && session.ready && !title"
          class="rs-notice"
        >
          <strong>{{
            t(authenticated ? 'research.noBases' : 'research.noPublic')
          }}</strong
          ><button
            v-if="!authenticated"
            class="rs-btn"
            @click="session.loginOpen = true"
          >
            {{ t('research.login') }}
          </button>
        </div>
        <div v-if="expandedAccess" class="rs-notice">
          <button class="rs-btn" @click="run()">
            {{ t('research.expandedAccess') }}
          </button>
        </div>
        <div v-if="viewingSnapshot && revision" class="rs-notice">
          <span
            >{{
              t('research.snapshot', {
                date: new Date(revision.created_at).toLocaleString(locale),
              })
            }}<template v-if="revision.bases_updated">
              · {{ t('research.stale') }}</template
            ></span
          ><button class="rs-btn" @click="run()">
            {{ t('research.askAgain') }}
          </button>
        </div>
        <div v-if="busy" class="rs-notice" role="status">
          <span class="rs-progress"><span class="spin" aria-hidden="true"></span>{{
            t(
              reconnecting
                ? 'research.disconnected'
                : groups.length
                  ? 'research.searching'
                  : 'research.analysing',
            )
          }}</span
          ><button class="rs-btn" @click="stop">
            {{ t('research.stop') }}
          </button>
        </div>
        <div v-if="stopped" class="rs-notice" role="status">
          <span>{{ t('research.stopped') }}</span
          ><button class="rs-btn" @click="run()">
            {{ t('research.askAgain') }}
          </button>
        </div>
        <div v-if="error" class="rs-notice" role="alert">
          <span>{{ error }}</span
          ><button
            class="rs-btn"
            @click="failedBlock ? retryBlock(failedBlock.group, failedBlock.questions, failedBlock.close)
              : route.query.session && !title ? loadRoute() : run()"
          >
            {{ t('research.repeat') }}
          </button>
        </div>
        <p v-if="snapshot.degraded" class="rs-notice">
          {{ degradedNotice }}
        </p>
        <SearchBlock
          v-for="(group, index) in groups"
          :key="group.root.id"
          :group="group"
          :number="index + 1"
          :original="title"
          :show-first="showFirst"
          :as-is="snapshot.mode === 'as_is'"
          :accessible-ids="accessibleIds"
          :block-numbers="blockNumbers"
          :editable="!busy && !stopped && latest && !busyBlock"
          :busy="busyBlock === group.root.id"
          :interrupted="!busy && (stopped || !!error)"
          :diagnostics="diag && session.me?.role === 'ADMIN'"
          :scores="snapshot.diagnostics?.[group.root.id]"
          @view="
            (item) => {
              finding = item
              wide = false
            }
          "
          @filter="setOnly"
          @broaden="setOnly(null)"
          @edit-question="editQuestion"
          @close-matches="retryBlock(group, null, true)"
          @retry="(questions) => retryBlock(group, questions)"
        />
        <footer v-if="snapshot.elapsed_ms != null && !busy" class="rs-end">
          <span>{{
            t('research.elapsed', {
              seconds: new Intl.NumberFormat(locale, {
                maximumFractionDigits: 2,
              }).format(snapshot.elapsed_ms / 1000),
            })
          }}</span>
          <button
            v-if="session.me?.role === 'ADMIN'"
            class="rs-btn quiet"
            :aria-pressed="diag"
            @click="diag = !diag"
          >
            {{ t('research.diagnostics') }}
          </button>
        </footer>
      </template>
    </main>
    <DocumentView
      v-if="finding"
      :finding="finding"
      :wide="wide"
      @resize="wide = !wide"
      @close="closePreview"
    />
  </div>
</template>
