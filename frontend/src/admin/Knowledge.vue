<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, session } from "../api.js";
import { useAdmin } from "./useAdmin.js";
import { pageSize, query, unavailableJobComponents } from "./logic.js";
import { fields } from "./settings-fields.js";
import Pager from "./Pager.vue";
import Feedback from "./Feedback.vue";
import UiIcon from "../components/UiIcon.vue";

const route = useRoute(),
  router = useRouter();
const {
  label: l,
  valueLabel: v,
  date,
  run,
  busy,
  error,
  notice,
  getVersioned,
  updateVersioned,
} = useAdmin();
const list = ref([]),
  kb = ref(null),
  draft = ref({}),
  alternateSource = ref(""),
  settings = ref({}),
  users = ref([]),
  acl = ref([]);
const folders = ref([]),
  folderError = ref(""),
  etag = ref(""),
  tab = ref("main"),
  filter = ref(""),
  sort = ref("name");
const docs = ref({ documents: [], errors: [], total: 0 }),
  onlyErrors = ref(false),
  docStatus = ref(""),
  docQuery = ref(""),
  offset = ref(0),
  events = ref({}),
  streamState = ref("");
const tabs = ["main", "indexing", "access", "documents", "latest"];
const activeStatuses = ["SCANNING", "INDEXING", "IN_QUEUE", "CONVERTING"];
const stageProgress = computed(() => {
  if (events.value.stage !== "index" || !activeStatuses.includes(kb.value?.status) || streamState.value === "done") return null;
  const { processed_files: done, total_files: total } = events.value;
  return Number.isSafeInteger(done) && Number.isSafeInteger(total) && total > 0 && done >= 0 && done <= total
    ? { done, total, percent: Math.round(100 * done / total) } : null;
});
const stageStatus = {
  scan: "SCANNING",
  convert: "CONVERTING",
  index: "INDEXING",
};
const channels = ["vector", "fulltext", "summary", "graph"];
const docStatuses = [
  "NEW",
  "QUEUED",
  "CONVERTING",
  "CONVERTED",
  "INDEXING",
  "INDEXED",
  "ERROR",
  "SKIPPED",
  "MISSING",
];
const base = "/api/admin/kbs";
const id = computed(
  () => route.params.id || route.path.match(/\/kbs\/([^/]+)/)?.[1] || "",
);
const creating = computed(() => id.value === "new");
const sourceDisplay = computed(() => {
  if (!kb.value) return "";
  const root = settings.value["entry.path"];
  if (kb.value.source_kind !== "SUBFOLDER" || !root)
    return kb.value.source_path;
  return root.replace(/\/+$/, "") + "/" + kb.value.source_path;
});
function switchSource() {
  const previous = draft.value.source_path;
  draft.value.source_path = alternateSource.value;
  alternateSource.value = previous;
  draft.value.source_kind =
    draft.value.source_kind === "FULL_PATH" ? "SUBFOLDER" : "FULL_PATH";
}
const formReady = ref(false);
const startImmediately = ref(true);
const healthError = ref("");
const checkingHealth = ref(false);
const canCheck = computed(
  () => session.me?.role === "ADMIN" && !session.expired,
);
const blocks = computed(() => {
  const readings =
    !healthError.value && !session.offline && canCheck.value
      ? session.state?.components
      : [];
  return {
    rescan: unavailableJobComponents(readings, "rescan"),
    reindex: unavailableJobComponents(readings, "reindex"),
  };
});
watch(
  () => session.state,
  () => {
    healthError.value = "";
  },
);
async function checkJobs() {
  if (!canCheck.value) return false;
  checkingHealth.value = true;
  try {
    const state = await api("/api/system/state");
    if (!canCheck.value) return false;
    session.state = state;
    healthError.value = "";
    return true;
  } catch (e) {
    healthError.value = e.message || l("failed");
    return false;
  } finally {
    checkingHealth.value = false;
  }
}
const grantFilter = ref("");
const originalIndex = ref("{}");
const pendingIndexSettings = computed(() => !!kb.value &&
  JSON.stringify(draft.value.indexing_settings) !== originalIndex.value);
const grantUsers = computed(() =>
  users.value.filter(
    (user) =>
      user.role !== "ADMIN" &&
      (user.full_name + " " + user.username)
        .toLocaleLowerCase()
        .includes(grantFilter.value.toLocaleLowerCase()),
  ),
);
const hasChanges = computed(
  () => creating.value || (!!kb.value && Object.keys(payload()).length > 0),
);
const visible = computed(() =>
  list.value
    .filter((k) =>
      k.name.toLocaleLowerCase().includes(filter.value.toLocaleLowerCase()),
    )
    .sort((a, b) =>
      sort.value === "date"
        ? String(
            b.updated_at ?? b.last_run?.finished_at ?? b.created_at,
          ).localeCompare(
            String(a.updated_at ?? a.last_run?.finished_at ?? a.created_at),
          )
        : a.name.localeCompare(b.name),
    ),
);
let epoch = 0,
  docEpoch = 0,
  searchTimer,
  stream;
function closeStream() {
  if (stream) {
    stream.close();
    stream = null;
  }
}
onBeforeUnmount(() => {
  ++epoch;
  ++docEpoch;
  clearTimeout(searchTimer);
  closeStream();
});
const fieldKey = (ch) => "channels." + ch + ".enabled";
function fill(item) {
  kb.value = item;
  const overrides = { ...(item?.indexing_settings || {}) };
  for (const ch of channels) {
    const key = fieldKey(ch);
    if (overrides[key] === undefined)
      overrides[key] =
        ch === "summary"
          ? !!settings.value["channels.summary.enabled"] &&
            !!settings.value["channels.summary.default_for_new_kbs"] &&
            !!settings.value["channels.vector.enabled"]
          : !!settings.value[key];
  }
  for (const k of ["strategy", "target_size", "overlap"]) {
    const key = "pipeline.chunking." + k;
    overrides[key] ??= settings.value[key];
  }
  delete overrides["channels.graph.enabled"];
  originalIndex.value = JSON.stringify(overrides);
  draft.value = {
    name: item?.name || "",
    description: item?.description || "",
    source_kind: item?.source_kind || "SUBFOLDER",
    source_path: item?.source_path || "",
    is_public: !!item?.is_public,
    indexing_settings: overrides,
  };
  acl.value = [...(item?.permitted_user_ids || [])];
  formReady.value = true;
}
async function refreshList() {
  list.value = await api(base);
}
async function load() {
  const request = ++epoch,
    selected = id.value;
  ++docEpoch;
  clearTimeout(searchTimer);
  closeStream();
  kb.value = null;
  formReady.value = false;
  startImmediately.value = true;
  grantFilter.value = "";
  tab.value = "main";
  docs.value = { documents: [], errors: [], total: 0 };
  events.value = {};
  streamState.value = "";
  etag.value = "";
  folderError.value = "";
  folders.value = [];
  offset.value = 0;
  onlyErrors.value = false;
  docStatus.value = "";
  docQuery.value = "";
  alternateSource.value = "";
  await run(async () => {
    const [items, config, people] = await Promise.all([
      api(base),
      api("/api/admin/settings"),
      selected ? api("/api/admin/users") : [],
    ]);
    if (request !== epoch) return;
    list.value = items;
    settings.value = config;
    users.value = people;
    if (!selected) {
      if (items.length) await router.replace("/admin/kbs/" + items[0].id);
      return;
    }
    if (selected === "new") {
      fill(null);
      try {
        const res = await api("/api/admin/entry/folders");
        if (request === epoch) folders.value = res.folders;
      } catch (e) {
        if (request === epoch) folderError.value = e.message;
      }
    } else {
      const detail = await getVersioned(base + "/" + selected);
      if (request !== epoch) return;
      etag.value = detail.etag;
      fill(detail.body);
      if (activeStatuses.includes(detail.body.status)) watchStream();
    }
  });
}
watch(id, load, { immediate: true });
async function fetchDocs() {
  if (!kb.value) return;
  const req = ++docEpoch;
  const res = await api(
    base +
      "/" +
      id.value +
      "/documents" +
      query({
        offset: offset.value,
        limit: pageSize,
        has_errors: onlyErrors.value ? true : "",
        status: docStatus.value,
        q: docQuery.value,
      }),
  );
  if (req === docEpoch) docs.value = res;
}
function showTab(t) {
  tab.value = t;
  if (t === "documents") run(fetchDocs);
}
function watchStream() {
  closeStream();
  const current = id.value,
    request = epoch;
  streamState.value = "connecting";
  const live = new EventSource(base + "/" + current + "/events");
  stream = live;
  live.onopen = () => {
    if (request === epoch) streamState.value = "live";
  };
  live.onerror = () => {
    if (request === epoch) streamState.value = "reconnecting";
  };
  for (const kind of ["kb.stage", "kb.progress", "kb.file", "kb.done"])
    live.addEventListener(kind, async (ev) => {
      if (request !== epoch || live !== stream) return;
      let data;
      try {
        data = JSON.parse(ev.data);
      } catch {
        return;
      }
      const wasStage = events.value.stage;
      const previousJob = events.value.job_id;
      events.value = { ...events.value, ...data };
      if (kind === "kb.stage" && (data.stage !== wasStage || previousJob !== data.job_id)) {
        delete events.value.file_name;
        delete events.value.processed_files;
        delete events.value.total_files;
      }
      if (kind === "kb.stage" && stageStatus[data.stage]) {
        kb.value.status = stageStatus[data.stage];
        const item = list.value.find((item) => item.id === current);
        if (item) item.status = kb.value.status;
      }
      if (kind === "kb.done") {
        closeStream();
        streamState.value = "done";
        await run(async () => {
          const fresh = await api(base + "/" + current);
          if (epoch !== request) return;
          kb.value = {
            ...kb.value,
            status: fresh.status,
            last_run: fresh.last_run,
            statistics: fresh.statistics,
          };
          await refreshList();
          if (tab.value === "documents") await fetchDocs();
        });
      }
    });
}
function payload() {
  const body = {
    ...draft.value,
    indexing_settings: { ...draft.value.indexing_settings },
  };
  body.name = body.name.trim();
  body.description = body.description.trim();
  delete body.indexing_settings["channels.graph.enabled"];
  if (creating.value) {
    body.start_immediately = startImmediately.value;
    if (!body.is_public) body.permitted_user_ids = acl.value;
  } else {
    delete body.source_kind;
    delete body.source_path;
    delete body.is_public;
    if (body.name === kb.value.name) delete body.name;
    if (body.description === kb.value.description) delete body.description;
    if (JSON.stringify(body.indexing_settings) === originalIndex.value)
      delete body.indexing_settings;
    if (
      kb.value.permitted_user_ids &&
      JSON.stringify(acl.value) !== JSON.stringify(kb.value.permitted_user_ids)
    )
      body.permitted_user_ids = acl.value;
  }
  return body;
}
async function save() {
  if (
    creating.value &&
    draft.value.is_public &&
    !window.confirm(l("publishWarning"))
  )
    return;
  await run(async () => {
    if (creating.value) {
      const added = await api(base, { method: "POST", body: payload() });
      await router.push("/admin/kbs/" + added.id);
    } else {
      const oldId = id.value;
      await updateVersioned(base + "/" + oldId, payload(), etag.value);
      const fresh = await getVersioned(base + "/" + oldId);
      if (oldId === id.value) {
        etag.value = fresh.etag;
        fill(fresh.body);
        await refreshList();
      }
    }
  }, "saved");
}
async function togglePublic(e) {
  const value = e.target.checked;
  if (!window.confirm(l(value ? "publishWarning" : "unpublishWarning"))) {
    e.target.checked = !value;
    return;
  }
  const request = epoch;
  let saved = false;
  draft.value.is_public = value;
  await run(async () => {
    const path = base + "/" + id.value;
    await updateVersioned(path, { is_public: value }, etag.value);
    saved = true;
    const fresh = await getVersioned(path);
    if (epoch !== request) return;
    etag.value = fresh.etag;
    kb.value = fresh.body;
    draft.value.is_public = fresh.body.is_public;
    await refreshList();
  }, "saved");
  if (!saved && request === epoch) draft.value.is_public = kb.value.is_public;
}
function selectChannel(ch, enabled) {
  draft.value.indexing_settings[fieldKey(ch)] = enabled;
  if (ch === "vector" && !enabled)
    draft.value.indexing_settings[fieldKey("summary")] = false;
}
async function action(type) {
  const current = id.value;
  if (
    type === "delete" &&
    !window.confirm(l("deleteKbWarning") + " «" + kb.value.name + "»?")
  )
    return;
  if (type === "reindex" && !window.confirm(l("reindexWarning"))) return;
  if (type !== "delete" && (!(await checkJobs()) || blocks.value[type].length))
    return;
  await run(
    async () => {
      if (type === "delete") {
        await api(base + "/" + current, { method: "DELETE" });
        await router.push("/admin/kbs");
        return;
      }
      await api(base + "/" + current + "/" + type, { method: "POST" });
      tab.value = "latest";
      events.value = {};
      watchStream();
      await refreshList();
    },
    type === "delete" ? "deleted" : "queued",
  );
}
async function reprocess(doc) {
  await run(async () => {
    await api("/api/admin/documents/" + doc + "/reprocess", { method: "POST" });
    await fetchDocs();
  }, "queued");
}
function filterDocs() {
  clearTimeout(searchTimer);
  offset.value = 0;
  run(fetchDocs);
}
function searchDocs() {
  ++docEpoch;
  offset.value = 0;
  clearTimeout(searchTimer);
  searchTimer = setTimeout(filterDocs, 250);
}
function changePage(value) {
  offset.value = value;
  run(fetchDocs);
}
</script>
<template>
  <Teleport to="#section-nav">
    <div class="admin-nav">
      <h2>{{ l("kbs") }}</h2>
      <RouterLink class="btn primary" to="/admin/kbs/new">{{
        l("newKb")
      }}</RouterLink>
      <label>{{ l("findName") }}<input type="search" v-model="filter" /></label>
      <label
        >{{ l("sort")
        }}<select v-model="sort">
          <option value="name">{{ l("name") }}</option>
          <option value="date">{{ l("updated") }}</option>
        </select></label
      >
      <RouterLink
        v-for="k in visible"
        :key="k.id"
        :to="'/admin/kbs/' + k.id"
        class="admin-nav-item"
      >
        <strong
          ><span :title="v(k.status)"
            ><UiIcon
              :name="
                k.status === 'READY'
                  ? 'check'
                  : ['ERROR', 'READY_WITH_ERRORS'].includes(k.status)
                    ? 'alert'
                    : 'clock'
              " /></span
          ><span :title="l(k.is_public ? 'public' : 'private')"
            ><UiIcon :name="k.is_public ? 'globe' : 'lock'" /></span
          >{{ k.name }}</strong
        ><small
          ><span :title="v(k.status)">{{ v(k.status) }}</span> ·
          {{ l(k.is_public ? "public" : "private") }} ·
          {{ k.statistics?.documents ?? k.document_count ?? 0 }}</small
        >
        <small v-if="k.last_run?.finished_at"
          >{{ l("updated") }} · {{ date(k.last_run.finished_at) }}</small
        >
        <small
          v-if="
            k.id === id && activeStatuses.includes(k.status) && events.file_name
          "
        >
          {{ events.file_name }}
        </small>
        <small v-if="k.id === id && stageProgress">{{ l("indexFileProgress", stageProgress) }}</small>
        <progress
          v-if="activeStatuses.includes(k.status)"
          :aria-label="v(k.status)"
          :value="k.id === id ? stageProgress?.done : undefined"
          :max="k.id === id ? stageProgress?.total : undefined"
        />
      </RouterLink>
      <p v-if="!visible.length">{{ l("empty") }}</p>
    </div>
  </Teleport>
  <header class="admin-heading">
    <h1>{{ creating ? l("newKb") : kb?.name || l("kbs") }}</h1>
  </header>
  <section
    v-if="kb && blocks.rescan.length"
    class="admin-message"
    role="status"
  >
    <p>{{ l("jobUnavailable") }}</p>
    <p>
      {{
        healthError ||
        (canCheck ? blocks.rescan.map(v).join(", ") : l("adminRequired"))
      }}
    </p>
    <button
      v-if="canCheck"
      type="button"
      :disabled="checkingHealth || busy"
      @click="checkJobs"
    >
      {{ l("checkAgain") }}
    </button>
  </section>
  <Feedback :error="error" :notice="notice" :busy="busy" />
  <button v-if="error && !kb && !creating" @click="load">
    {{ l("retry") }}
  </button>
  <template v-if="formReady && (creating || kb)">
    <nav v-if="kb" class="admin-tabs" :aria-label="l('sections')">
      <button
        v-for="t in tabs"
        :key="t"
        type="button"
        :aria-current="tab === t ? 'page' : undefined"
        @click="showTab(t)"
      >
        {{ l(t) }}
      </button>
    </nav>
    <form
      v-if="['main', 'indexing', 'access'].includes(tab)"
      id="kb-edit-form"
      class="admin-form"
      @submit.prevent="save"
    >
      <template v-if="tab === 'main'"
        ><label>{{ l("name") }}<input required v-model="draft.name" /></label>
        <label
          >{{ l("description")
          }}<textarea required v-model="draft.description" rows="3"></textarea
          ><small>{{ l("descriptionHint") }}</small></label
        >
        <template v-if="creating">
          <label v-if="draft.source_kind === 'SUBFOLDER'"
            >{{ l("folder")
            }}<select
              required
              v-model="draft.source_path"
              :aria-label="l('folder')"
            >
              <option value="">{{ l("choose") }}</option>
              <option v-for="f in folders" :key="f.name" :value="f.name">
                {{ f.name }} ({{ f.file_count }})
              </option>
            </select></label
          >
          <button
            type="button"
            aria-controls="kb-full-source"
            :aria-expanded="draft.source_kind === 'FULL_PATH'"
            @click="switchSource"
          >
            {{
              l(
                draft.source_kind === "FULL_PATH"
                  ? "useEntryFolder"
                  : "enterFullPath",
              )
            }}
          </button>
          <div id="kb-full-source" v-if="draft.source_kind === 'FULL_PATH'">
            <label
              >{{ l("fullPath") }}<input required v-model="draft.source_path"
            /></label>
            <small>{{ l("folderHint") }}</small>
          </div>
          <p v-if="folderError">
            {{ folderError }}
            <RouterLink to="/admin/settings">{{ l("settings") }}</RouterLink>
          </p>
          <label class="admin-check"
            ><input type="checkbox" v-model="draft.is_public" />{{
              l("public")
            }}</label
          >
          <label class="admin-check"
            ><input type="checkbox" v-model="startImmediately" />{{
              l("startNow")
            }}</label
          ></template
        >
        <template v-else
          ><label
            >{{ l("source") }}<input readonly :value="sourceDisplay"
          /></label>
          <dl class="admin-facts">
            <template
              v-for="key in [
                'documents',
                'chunks',
                'indexed',
                'skipped',
                'errors',
                'size_bytes',
              ]"
              :key="key"
              ><dt>{{ l(key) }}</dt>
              <dd>{{ kb.statistics?.[key] ?? "—" }}</dd></template
            >
            <dt>{{ l("updated") }}</dt>
            <dd>{{ date(kb.last_run?.finished_at) }}</dd>
          </dl></template
        ></template
      >
      <template v-if="creating || tab === 'indexing'"
        ><fieldset>
          <legend>{{ l("channels") }}</legend>
          <label v-for="ch in channels" :key="ch" class="admin-check"
            ><input
              type="checkbox"
              :checked="draft.indexing_settings[fieldKey(ch)]"
              @change="selectChannel(ch, $event.target.checked)"
              :disabled="
                ch === 'graph' ||
                !settings[fieldKey(ch)] ||
                (ch === 'summary' &&
                  !draft.indexing_settings[fieldKey('vector')])
              "
            />{{ l(ch) }}
            <small v-if="!settings[fieldKey(ch)]">{{
              l("disabledInSettings")
            }}</small></label
          >
        </fieldset>
        <details>
          <summary>{{ l("chunking") }}</summary>
          <label
            >{{ l("strategy")
            }}<input
              readonly
              :value="v(draft.indexing_settings['pipeline.chunking.strategy'])"
          /></label>
          <label v-for="k in ['target_size', 'overlap']" :key="k"
            >{{ l(k)
            }}<input
              required
              type="number"
              :min="fields['pipeline.chunking.' + k].min"
              :max="
                k === 'overlap'
                  ? draft.indexing_settings['pipeline.chunking.target_size'] - 1
                  : undefined
              "
              v-model.number="
                draft.indexing_settings['pipeline.chunking.' + k]
              "
          /></label>
        </details>
        <p v-if="!creating">{{ l(pendingIndexSettings ? "saveBeforeReindex" : "reindexHint") }}</p></template
      >
      <template v-if="tab === 'access'"
        ><label class="admin-check"
          ><input
            type="checkbox"
            :checked="draft.is_public"
            :disabled="busy"
            @change="togglePublic"
          />{{ l("public") }}</label
        >
        <p v-if="kb.last_public_change">
          {{ v(kb.last_public_change.action) }} ·
          {{ kb.last_public_change.actor_name }} ·
          {{ date(kb.last_public_change.occurred_at) }}
        </p>
      </template>
      <fieldset
        v-if="
          (creating && !draft.is_public) ||
          (tab === 'access' && !kb.is_public && kb.permitted_user_ids)
        "
      >
        <legend>{{ l("permittedUsers") }} · {{ acl.length }}</legend>
        <label
          >{{ l("findName") }}<input type="search" v-model="grantFilter"
        /></label>
        <label v-for="u in grantUsers" :key="u.id" class="admin-check"
          ><input type="checkbox" :value="u.id" v-model="acl" />{{
            u.full_name
          }}
          ({{ u.username }})</label
        >
      </fieldset>
    </form>
    <Teleport defer to="#workspace-actions">
      <footer class="admin-work admin-actionbar">
        <button
          v-if="['main', 'indexing', 'access'].includes(tab)"
          form="kb-edit-form"
          class="btn primary"
          :disabled="busy || !hasChanges"
          type="submit"
        >
          {{ l(creating ? "create" : "save") }}
        </button>
        <template v-if="kb">
          <button
            :disabled="busy || checkingHealth || blocks.rescan.length > 0"
            @click="action('rescan')"
          >
            {{ l("rescan") }}
          </button>
          <button
            :disabled="busy || checkingHealth || pendingIndexSettings || blocks.reindex.length > 0"
            @click="action('reindex')"
          >
            {{ l("reindex") }}
          </button>
          <button class="danger" :disabled="busy" @click="action('delete')">
            {{ l("delete") }}
          </button>
        </template>
      </footer>
    </Teleport>
    <section v-if="tab === 'documents'">
      <label
        >{{ l("findDocument") }}
        <input
          type="search"
          v-model="docQuery"
          @input="searchDocs"
          @keydown.enter.prevent="filterDocs"
        />
      </label>
      <label
        >{{ l("status") }}
        <select v-model="docStatus" @change="filterDocs">
          <option value="">{{ l("all") }}</option>
          <option v-for="s in docStatuses" :value="s" :key="s">
            {{ v(s) }}
          </option>
        </select>
      </label>
      <label class="admin-check"
        ><input type="checkbox" v-model="onlyErrors" @change="filterDocs" />{{
          l("onlyErrors")
        }}</label
      >
      <div class="admin-scroll">
        <table>
          <thead>
            <tr>
              <th>{{ l("file") }}</th>
              <th>{{ l("format") }}</th>
              <th>{{ l("status") }}</th>
              <th>{{ l("actions") }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="d in docs.documents" :key="d.id">
              <td>{{ d.file_name }}</td>
              <td>{{ d.format }}</td>
              <td>
                {{ v(d.status) }}<small>{{ d.error_note }}</small>
              </td>
              <td>
                <RouterLink
                  v-if="['CONVERTED', 'INDEXING', 'INDEXED'].includes(d.status)"
                  class="btn"
                  target="_blank"
                  rel="noopener noreferrer"
                  :title="$t('research.anotherTab')"
                  :to="{
                    name: 'document',
                    params: { id: d.id },
                    query: { name: d.file_name },
                  }"
                  >{{ l("preview") }}</RouterLink
                >
                <a
                  v-if="d.status !== 'MISSING'"
                  class="btn"
                  :href="
                    '/api/documents/' + encodeURIComponent(d.id) + '/source'
                  "
                  download
                  >{{ l("download") }}</a
                >
                <button
                  v-if="d.can_reprocess"
                  :disabled="busy"
                  @click="reprocess(d.id)"
                >
                  {{ l("reprocess") }}
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="!docs.documents.length">
        {{
          l(onlyErrors || docStatus || docQuery ? "empty" : "noProcessedFiles")
        }}
      </p>
      <Pager
        :total="docs.total"
        :offset="offset"
        :busy="busy"
        @page="changePage"
      />
      <h2>{{ l("errors") }}</h2>
      <p v-for="e in docs.errors" :key="e.id">
        {{ e.file_path }} · {{ v(e.error_code) }} · {{ e.message }}
      </p>
      <RouterLink :to="{ path: '/admin/errors', query: { kb_id: id } }">{{
        l("allErrors")
      }}</RouterLink>
    </section>
    <section v-if="tab === 'latest'">
      <p>
        {{ v(kb.status) }}
        <span v-if="streamState">· {{ l(streamState) }}</span>
      </p>
      <p v-if="events.stage && streamState !== 'done'">
        {{ v(events.stage) }} <span v-if="events.file_name">· {{ events.file_name }}</span>
      </p>
      <p v-if="stageProgress">{{ l("indexFileProgress", stageProgress) }}</p>
      <dl class="admin-facts">
        <dt>{{ l("updated") }}</dt>
        <dd>{{ date(kb.last_run?.finished_at) }}</dd>
        <template
          v-for="k in ['added', 'changed', 'removed', 'errors', 'duration_ms']"
          :key="k"
          ><dt>{{ l(k === "removed" ? "removedFromSource" : k) }}</dt>
          <dd>
            {{ events.counters?.[k] ?? events[k] ?? kb.last_run?.[k] ?? "—" }}
          </dd></template
        >
      </dl>
    </section>
  </template>
  <p v-else-if="!busy && !error">
    {{ l("noKbs") }}
    <RouterLink to="/admin/kbs/new">{{ l("newKb") }}</RouterLink>
  </p>
</template>
