<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { onBeforeRouteLeave, useRoute } from "vue-router";
import { api } from "../api.js";
import { applyInterfaceSettings, hasPersonalPreferences } from "../preferences.js";
import { fields } from "./settings-fields.js";
import { applySetting, diffValues, settingDisabled } from "./logic.js";
import { useAdmin } from "./useAdmin.js";
import Feedback from "./Feedback.vue";
import ModelSettings from "./ModelSettings.vue";

const route = useRoute();
const { label: l, valueLabel: v, run, busy, error, notice } = useAdmin();
const groups = {
  models: ["models."],
  search: ["channels.", "search."],
  pipeline: ["pipeline."],
  entry: [],
  security: ["security."],
  interface: ["ui."],
  integrations: ["mcp."],
};
const group = computed(() =>
  Object.hasOwn(groups, route.params.section) ? route.params.section : "models",
);
const original = ref({}),
  draft = ref({}),
  checks = ref({}),
  entry = ref(null),
  kbs = ref([]),
  folderError = ref(""),
  state = ref(null),
  ready = ref(false);
const delta = computed(() => diffValues(original.value, draft.value));
const dirty = computed(() => Object.keys(delta.value).length > 0);
const keys = computed(() =>
  Object.keys(fields).filter(
    (k) =>
      groups[group.value].some((prefix) => k.startsWith(prefix)) &&
      k !== "channels.graph.enabled",
  ),
);
const checkTargets = computed(
  () =>
    ({
      entry: ["entry"],
      search: ["qdrant", "opensearch"],
    })[group.value] || [],
);
const url = window.location.origin + "/mcp";
const environmentKeys = ref([]);
const readonly = (key) =>
  fields[key].readOnly || environmentKeys.value.includes(key);
function clone(data) {
  return JSON.parse(JSON.stringify(data));
}
function fieldName(k) {
  return "s_" + k.replaceAll(".", "_");
}
const problem = computed(() => {
  const values = draft.value;
  if (values["search.parent_weight"] === 0 && values["search.refinement_weight"] === 0)
    return "weightError";
  if (values["search.threshold_partial"] > values["search.threshold_found"])
    return "thresholdError";
  if (values["pipeline.chunking.overlap"] >= values["pipeline.chunking.target_size"])
    return "overlapError";
  if (Object.entries(delta.value).some(([key, value]) => fields[key]?.type === "integer" && typeof value === "string" && value !== ""))
    return "integerPrecisionError";
  return "";
});
async function load() {
  await run(async () => {
    const values = await api("/api/admin/settings", {
      onResponse: (response) => {
        environmentKeys.value = (
          response.headers.get("X-Librarian-Environment-Keys") || ""
        )
          .split(",")
          .map((k) => k.trim())
          .filter(Boolean);
      },
    });
    original.value = clone(values);
    draft.value = clone(values);
    ready.value = true;
    const [components, folders, bases] = await Promise.allSettled([
      api("/api/system/state"),
      api("/api/admin/entry/folders"),
      api("/api/admin/kbs"),
    ]);
    if (components.status === "fulfilled") state.value = components.value;
    if (folders.status === "fulfilled") {
      entry.value = folders.value;
      folderError.value = "";
    } else folderError.value = folders.reason.message;
    if (bases.status === "fulfilled") kbs.value = bases.value;
  });
}
function change(key, value) {
  const spec = fields[key];
  if (spec.nullable && value === "") value = null;
  if (value !== "" && value !== null && ["number", "integer"].includes(spec.type)) {
    const numeric = Number(value);
    if (spec.type !== "integer" || !Number.isInteger(numeric) || Number.isSafeInteger(numeric))
      value = numeric;
  }
  applySetting(draft.value, key, value);
}
async function refreshEmbeddingInfo(result) {
  const dimension = "models.embedding.dim", metric = "models.embedding.metric";
  let latest = { [dimension]: result.details?.dim };
  try {
    latest = await api("/api/admin/settings");
  } catch {
    // The probe already returned the dimension; a later load refreshes the metric.
  }
  for (const key of [dimension, metric]) {
    if (latest[key] === undefined) continue;
    original.value[key] = latest[key];
    draft.value[key] = latest[key];
  }
}
async function save() {
  await run(async () => {
    const result = await api("/api/admin/settings", {
      method: "PATCH",
      body: delta.value,
    });
    const full = { ...original.value, ...result };
    if (Object.keys(delta.value).some(key => key.startsWith('ui.'))) applyInterfaceSettings(full);
    original.value = clone(full);
    draft.value = clone(full);
    checks.value = {};
  }, "saved");
}
async function check(target) {
  await run(async () => {
    try {
      checks.value[target] = await api("/api/admin/settings/check", {
        method: "POST",
        body: { target },
      });
      if (target === "embedding" && checks.value[target].ok) await refreshEmbeddingInfo(checks.value[target]);
    } catch (e) {
      checks.value[target] = { ok: false, message: e.message };
    }
  });
}
function guard(e) {
  if (dirty.value) {
    e.preventDefault();
    e.returnValue = "";
  }
}
onMounted(() => {
  load();
  window.addEventListener("beforeunload", guard);
});
onBeforeUnmount(() => window.removeEventListener("beforeunload", guard));
onBeforeRouteLeave(() => !dirty.value || window.confirm(l("leaveWarning")));
</script>
<template>
  <Teleport to="#section-nav"
    ><nav class="admin-nav">
      <h2>{{ l("settings") }}</h2>
      <RouterLink
        v-for="(_, section) in groups"
        :key="section"
        :to="'/admin/settings/' + section"
        :aria-current="group === section ? 'page' : undefined"
        class="admin-nav-item"
        >{{ l(section) }}</RouterLink
      >
    </nav></Teleport
  >
  <header class="admin-heading">
    <h1>{{ l(group) }}</h1>
  </header>
  <Feedback :error="error" :notice="notice" :busy="busy" /><button
    v-if="!ready && error"
    @click="load"
  >
    {{ l("retry") }}
  </button>
  <template v-if="ready">
    <p v-if="group === 'interface' && hasPersonalPreferences" class="muted">{{ $t('shell.personalSettingsHint') }}</p>
    <form id="settings-edit-form" class="admin-form" @submit.prevent="save">
      <ModelSettings v-if="group === 'models'" :values="draft" :original="original" :locks="environmentKeys" :checks="checks"
        :dirty="dirty" :busy="busy" @change="change" @check="check" />
      <template v-for="k in group === 'models' ? [] : keys" :key="k">
        <label v-if="fields[k].type === 'boolean'" class="admin-check"
          ><input
            type="checkbox"
            :checked="draft[k]"
            :disabled="readonly(k) || settingDisabled(k, draft)"
            @change="change(k, $event.target.checked)"
          />{{ l(fieldName(k))
          }}<small
            v-if="k === 'channels.summary.enabled' && settingDisabled(k, draft)"
            >{{ l("summaryNeeds") }}</small
          ></label
        >
        <fieldset v-else-if="fields[k].type === 'array'">
          <legend>{{ l(fieldName(k)) }}</legend>
          <label
            class="admin-check"
            v-for="option in fields[k].options"
            :key="option"
            ><input type="checkbox" v-model="draft[k]" :value="option" />{{
              v(option)
            }}</label
          >
        </fieldset>
        <label v-else
          >{{ l(fieldName(k)) }}
          <select
            v-if="fields[k].options"
            :value="draft[k]"
            @change="change(k, $event.target.value)"
            :disabled="readonly(k)"
          >
            <option v-for="opt in fields[k].options" :key="opt" :value="opt">
              {{ v(opt) }}
            </option>
          </select>
          <input
            v-else
            :value="draft[k] ?? ''"
            :readonly="readonly(k)"
            :type="
              k.endsWith('api_key')
                ? 'password'
                : k.endsWith('.url')
                  ? 'url'
                  : ['integer', 'number'].includes(fields[k].type)
                    ? 'number'
                    : 'text'
            "
            :required="!readonly(k) && (!fields[k].nullable || k.endsWith('.url'))"
            :step="fields[k].type === 'number' ? 'any' : undefined"
            :min="fields[k].min"
            :max="k === 'pipeline.chunking.overlap' ? draft['pipeline.chunking.target_size'] - 1 : fields[k].max"
            autocomplete="off"
            @input="change(k, $event.target.value)"
          /><small v-if="k === 'ui.default_language'">{{ $t('shell.siteLanguageHint') }}</small>
          <small v-if="k === 'search.refinement_weight'">{{ l("relativeWeights") }}</small>
          <small v-if="['pipeline.max_file_size_mb', 'pipeline.max_unpacked_mb', 'pipeline.time_per_file_s', 'pipeline.concurrency'].includes(k)">{{ l("zeroUnlimited") }}</small>
          <small v-if="environmentKeys.includes(k)">{{
            l("deploymentHint")
          }}</small>
        </label></template
      >
      <p v-if="dirty && problem" role="alert">{{ l(problem) }}</p>
    </form>
    <Teleport v-if="keys.length" defer to="#workspace-actions">
      <footer class="admin-work admin-actionbar">
        <button form="settings-edit-form" type="submit" class="btn primary" :disabled="busy || !dirty || Boolean(problem)">
          {{ l("save") }}
        </button>
        <button type="button" v-if="dirty" @click="draft = clone(original)">
          {{ l("discard") }}
        </button>
        <span v-if="dirty" class="badge">{{ l("unsaved") }}</span>
      </footer>
    </Teleport>
    <section v-if="group === 'entry'">
      <p class="muted">{{ l("entryMountHint") }}</p>
      <p v-if="folderError" role="alert">{{ folderError }}</p>
      <template v-if="entry"
        ><code>{{ entry.entry_path }}</code>
        <h2>{{ l("freeFolders") }}</h2>
        <ul>
          <li v-for="f in entry.folders" :key="f.name">
            {{ f.name }} · {{ f.file_count }}
          </li>
        </ul>
        <p v-if="!entry.folders.length">{{ l("empty") }}</p></template
      >
      <h2>{{ l("kbs") }}</h2>
      <ul>
        <li v-for="kb in kbs" :key="kb.id">
          <RouterLink :to="'/admin/kbs/' + kb.id">{{ kb.name }}</RouterLink> ·
          {{ kb.source_path }}
        </li>
      </ul>
    </section>
    <section v-if="group === 'search' && state" class="admin-card">
      <h2>{{ l("connections") }}</h2>
      <p
        v-for="c in state.components.filter((c) =>
          ['db', 'queue', 'qdrant', 'opensearch'].includes(c.name),
        )"
        :key="c.name"
      >
        {{ v(c.name) }} · {{ v(c.state) }} <small>{{ c.version }}</small>
      </p>
      <p class="muted">{{ l("deploymentHint") }}</p>
    </section>
    <section v-if="checkTargets.length" class="admin-card">
      <h2>{{ l("checks") }}</h2>
      <p v-if="dirty">{{ l("saveBeforeCheck") }}</p>
      <div v-for="target in checkTargets" :key="target" class="admin-line">
        <button :disabled="busy || dirty" @click="check(target)">
          {{ l("check") }} · {{ v(target) }}
        </button>
        <span role="status" v-if="checks[target]"
          >{{ l(checks[target].ok ? "ok" : "failed") }} ·
          {{ checks[target].message }}</span
        >
      </div>
    </section>
    <section v-if="group === 'integrations'" class="admin-card">
      <h2>MCP</h2>
      <p>{{ l("connectAgent") }}</p>
      <code>{{ url }}</code>
      <p>
        <a href="/api/openapi.json" target="_blank" rel="noopener">OpenAPI</a>
      </p>
    </section>
  </template>
</template>
