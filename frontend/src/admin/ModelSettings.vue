<script setup>
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useRoute } from "vue-router";
import { api } from "../api.js";
import { fields } from "./settings-fields.js";
import { useAdmin } from "./useAdmin.js";

const props = defineProps({
  values: { type: Object, required: true },
  original: { type: Object, required: true },
  locks: { type: Array, default: () => [] },
  checks: { type: Object, required: true },
  dirty: Boolean,
  busy: Boolean,
});
const emit = defineEmits(["change", "check"]);
const { label: l, valueLabel: v } = useAdmin();
const { locale } = useI18n();
const route = useRoute();
watch(
  () => route.hash,
  async (hash) => {
    if (!["#s_models_llm_mode", "#s_models_embedding_mode"].includes(hash))
      return;
    await nextTick();
    const control = document.getElementById(hash.slice(1));
    if (control) {
      (control.disabled ? control.closest("fieldset") : control)?.focus({
        preventScroll: true,
      });
      control.scrollIntoView({ block: "nearest" });
    }
  },
  { immediate: true, flush: "post" },
);
const kinds = ["llm", "embedding"];
const builtIn = { llm: "Qwen/Qwen2.5-7B-Instruct", embedding: "BAAI/bge-m3" };
const imageValue = { llm: null, embedding: "bge-m3" };
const uses = ["use_decomposition", "use_kb_pick", "use_summarization"];
const numeric = ["max_subquestions", "timeout_s"];
const key = (kind, part) => `models.${kind}.${part}`;
const fieldLabel = (kind, part) => l(`s_models_${kind}_${part}`);
const value = (kind, part) => props.values[key(kind, part)];
const set = (kind, part, next) => emit("change", key(kind, part), next);
const locked = (kind, part) => props.locks.includes(key(kind, part));
const source = (kind) => value(kind, "source") || "image";
const sources = (kind) =>
  source(kind) === "network"
    ? ["image", "file", "cache", "network"]
    : ["image", "file", "cache"];
const modelMemory = new Map();
function modelContext(kind) {
  return value(kind, "mode") === "local" ? source(kind) : value(kind, "mode");
}
function switchSetting(kind, part, next) {
  const old = modelContext(kind);
  const previousName = value(kind, "model");
  if (old !== "off") modelMemory.set(kind + "." + old, previousName);
  const context =
    part === "source" ? next : next === "local" ? source(kind) : next;
  set(kind, part, next);
  if (context === "off" || locked(kind, "model")) return;
  const memoryKey = kind + "." + context;
  let name = modelMemory.get(memoryKey);
  if (!modelMemory.has(memoryKey)) {
    if (context === "image") name = imageValue[kind];
    else if (props.original[key(kind, "mode")] === "api" && context === "api")
      name = props.original[key(kind, "model")];
    else name = kind === "llm" && context === "api" ? null : "";
  }
  set(kind, "model", name);
}
watch(
  () => props.values,
  () => modelMemory.clear(),
);

const endpoint = "/api/admin/models/downloads";
const catalog = ref({ jobs: [], installed: [] });
const catalogError = ref("");
const checking = ref(false);
const requested = reactive({ llm: "", embedding: "" });
const sending = reactive({ llm: false, embedding: false });
const sendError = reactive({ llm: "", embedding: "" });
const local = computed(() =>
  kinds.some((kind) => value(kind, "mode") === "local"),
);
let timer,
  requestVersion = 0;
const recent = computed(() => {
  const result = {};
  for (const job of catalog.value.jobs) {
    if (!result[job.kind] || job.created_at > result[job.kind].created_at)
      result[job.kind] = job;
  }
  return result;
});
const latest = (kind) => recent.value[kind];
const active = (job) => ["queued", "downloading"].includes(job?.status);
const installed = (kind) =>
  catalog.value.installed.filter((item) => item.kinds.includes(kind));
function stopPolling() {
  ++requestVersion;
  clearTimeout(timer);
}
async function refresh() {
  stopPolling();
  const version = requestVersion;
  checking.value = true;
  try {
    const result = await api(endpoint);
    if (version === requestVersion) {
      catalog.value = result;
      catalogError.value = "";
    }
  } catch (e) {
    if (version === requestVersion) catalogError.value = e.message;
  } finally {
    if (version === requestVersion) {
      checking.value = false;
      if (catalog.value.jobs.some(active))
        timer = setTimeout(refresh, catalogError.value ? 4000 : 1000);
    }
  }
}
watch(
  local,
  (needed) => {
    if (needed) refresh();
    else stopPolling();
  },
  { immediate: true },
);
onBeforeUnmount(stopPolling);
let mounted = true;
onBeforeUnmount(() => {
  mounted = false;
});
async function download(kind) {
  const repo = requested[kind].trim();
  if (!repo || sending[kind] || active(latest(kind))) return;
  sending[kind] = true;
  sendError[kind] = "";
  try {
    const job = await api(endpoint, {
      method: "POST",
      body: { kind, repo_id: repo },
    });
    if (mounted && local.value) {
      catalog.value = {
        ...catalog.value,
        jobs: [job, ...catalog.value.jobs.filter((item) => item.id !== job.id)],
      };
      await refresh();
    }
  } catch (e) {
    sendError[kind] = e.message;
    if (e.status === 409 && mounted && local.value) await refresh();
  } finally {
    sending[kind] = false;
  }
}
function choose(kind, model) {
  switchSetting(kind, "source", "cache");
  set(kind, "model", model);
}
const bytes = (n) => new Intl.NumberFormat(locale.value).format(n);
</script>

<template>
  <fieldset v-for="kind in kinds" :key="kind" tabindex="-1" class="model-group">
    <legend>{{ v(kind) }}</legend>
    <label
      >{{ fieldLabel(kind, "mode") }}
      <select
        :id="'s_models_' + kind + '_mode'"
        :name="key(kind, 'mode')"
        :value="value(kind, 'mode')"
        :disabled="locked(kind, 'mode')"
        @change="switchSetting(kind, 'mode', $event.target.value)"
      >
        <option
          v-for="mode in fields[key(kind, 'mode')].options"
          :key="mode"
          :value="mode"
        >
          {{ v(mode) }}
        </option>
      </select>
    </label>
    <small v-if="locked(kind, 'mode')" class="muted">{{
      l("modelModeLocked")
    }}</small>
    <p v-if="value(kind, 'mode') === 'off'" class="muted">
      {{ l("modelOffHint") }}
    </p>
    <template v-else>
      <template v-if="value(kind, 'mode') === 'api'">
        <label
          >{{ fieldLabel(kind, "url") }}
          <input
            type="url"
            :name="key(kind, 'url')"
            :value="value(kind, 'url')"
            required
            :readonly="locked(kind, 'url')"
            @input="set(kind, 'url', $event.target.value)"
          />
        </label>
        <label
          >{{ fieldLabel(kind, "model") }}
          <input
            :name="key(kind, 'model')"
            :value="value(kind, 'model')"
            :required="kind === 'embedding'"
            :readonly="locked(kind, 'model')"
            @input="set(kind, 'model', $event.target.value)"
          />
        </label>
        <label
          >{{ fieldLabel(kind, "api_key") }}
          <input
            type="password"
            autocomplete="new-password"
            :name="key(kind, 'api_key')"
            :value="value(kind, 'api_key')"
            :readonly="locked(kind, 'api_key')"
            @input="set(kind, 'api_key', $event.target.value)"
          />
        </label>
        <p class="admin-message warning">
          {{ l(kind === "llm" ? "llmApiData" : "embeddingApiData") }}
        </p>
      </template>
      <template v-else>
        <label
          >{{ l("localModelSource") }}
          <select
            :name="key(kind, 'source')"
            :value="source(kind)"
            :disabled="locked(kind, 'source')"
            @change="switchSetting(kind, 'source', $event.target.value)"
          >
            <option
              v-for="option in sources(kind)"
              :key="option"
              :value="option"
            >
              {{ l("modelSource_" + option) }}
            </option>
          </select>
        </label>
        <label
          >{{ l(source(kind) === "file" ? "modelFolder" : "localModelName") }}
          <input
            v-if="source(kind) === 'image'"
            :name="key(kind, 'model')"
            :value="builtIn[kind]"
            readonly
          />
          <select
            v-else-if="source(kind) === 'cache'"
            :name="key(kind, 'model')"
            :value="value(kind, 'model') || ''"
            required
            :disabled="locked(kind, 'model')"
            @change="set(kind, 'model', $event.target.value)"
          >
            <option disabled value="">{{ l("selectModel") }}</option>
            <option
              v-if="
                value(kind, 'model') &&
                !installed(kind).some((i) => i.model === value(kind, 'model'))
              "
              :value="value(kind, 'model')"
            >
              {{ value(kind, "model") }}
            </option>
            <option
              v-for="item in installed(kind)"
              :key="item.model"
              :value="item.model"
            >
              {{ item.model }}
            </option>
          </select>
          <input
            v-else
            :name="key(kind, 'model')"
            :value="value(kind, 'model')"
            :readonly="source(kind) === 'network' || locked(kind, 'model')"
            required
            :pattern="source(kind) === 'file' ? '/.*' : undefined"
            :placeholder="source(kind) === 'file' ? '/models/…' : undefined"
            @input="set(kind, 'model', $event.target.value)"
          />
        </label>
        <small v-if="source(kind) === 'file'" class="muted">{{
          l("modelFolderHint")
        }}</small>
        <div class="model-download">
          <label
            >{{ l("hubRepository") }}
            <input
              :name="kind + '.repo_id'"
              v-model="requested[kind]"
              :placeholder="builtIn[kind]"
              autocomplete="off"
              spellcheck="false"
              :disabled="sending[kind] || active(latest(kind))"
              @keydown.enter.prevent="download(kind)"
            />
          </label>
          <button
            type="button"
            :disabled="
              !requested[kind].trim() || sending[kind] || active(latest(kind))
            "
            @click="download(kind)"
          >
            {{ l("downloadModel") }}
          </button>
        </div>
        <p v-if="sendError[kind]" role="alert">{{ sendError[kind] }}</p>
        <div v-if="latest(kind)" class="model-job" aria-live="polite">
          <strong>{{ latest(kind).repo_id }}</strong>
          <span>{{ l("modelJob_" + latest(kind).status) }}</span>
          <template v-if="active(latest(kind))">
            <progress
              :aria-label="l('downloadModel')"
              :max="latest(kind).total_bytes || undefined"
              :value="
                latest(kind).total_bytes
                  ? latest(kind).downloaded_bytes
                  : undefined
              "
            />
            <small
              >{{ bytes(latest(kind).downloaded_bytes)
              }}<template v-if="latest(kind).total_bytes">
                / {{ bytes(latest(kind).total_bytes) }}</template
              >
              {{ l("bytes") }}</small
            >
          </template>
          <span v-if="latest(kind).status === 'failed'" role="alert">{{
            latest(kind).error
          }}</span>
          <template
            v-if="latest(kind).status === 'ready' && latest(kind).model"
          >
            <button
              v-if="
                source(kind) !== 'cache' ||
                value(kind, 'model') !== latest(kind).model
              "
              type="button"
              :disabled="locked(kind, 'source') || locked(kind, 'model')"
              @click="choose(kind, latest(kind).model)"
            >
              {{ l("useModel") }}
            </button>
            <small
              v-if="
                source(kind) === 'cache' &&
                value(kind, 'model') === latest(kind).model &&
                dirty
              "
              >{{ l("saveModelChoice") }}</small
            >
          </template>
        </div>
        <label v-if="kind === 'embedding'"
          >{{ fieldLabel(kind, "device") }}
          <select
            :name="key(kind, 'device')"
            :value="value(kind, 'device')"
            :disabled="locked(kind, 'device')"
            @change="set(kind, 'device', $event.target.value)"
          >
            <option
              v-for="device in fields[key(kind, 'device')].options"
              :key="device"
              :value="device"
            >
              {{ v(device) }}
            </option>
          </select>
        </label>
      </template>
      <template v-if="kind === 'llm'">
        <label v-for="part in numeric" :key="part"
          >{{ fieldLabel(kind, part) }}
          <input
            type="number"
            step="1"
            required
            :name="key(kind, part)"
            :min="fields[key(kind, part)].min"
            :max="fields[key(kind, part)].max"
            :value="value(kind, part)"
            :readonly="locked(kind, part)"
            @input="set(kind, part, $event.target.value)"
          />
        </label>
        <label v-for="part in uses" :key="part" class="admin-check">
          <input
            type="checkbox"
            :name="key(kind, part)"
            :checked="value(kind, part)"
            :disabled="locked(kind, part)"
            @change="set(kind, part, $event.target.checked)"
          />{{ fieldLabel(kind, part) }}
        </label>
      </template>
      <template v-else>
        <dl class="admin-facts">
          <dt>{{ fieldLabel(kind, "dim") }}</dt>
          <dd>{{ value(kind, "dim") ?? "—" }}</dd>
          <dt>{{ fieldLabel(kind, "metric") }}</dt>
          <dd>{{ value(kind, "metric") ?? "—" }}</dd>
        </dl>
        <small class="muted">{{ l("embeddingWarning") }}</small>
      </template>
      <small
        v-if="
          locks.some(
            (item) =>
              item.startsWith('models.' + kind + '.') &&
              item !== key(kind, 'mode'),
          )
        "
        class="muted"
        >{{ l("deploymentHint") }}</small
      >
      <div class="admin-line">
        <button
          type="button"
          :disabled="busy || dirty"
          @click="emit('check', kind)"
        >
          {{ l("check") }} · {{ v(kind) }}
        </button>
        <small v-if="dirty">{{ l("saveBeforeCheck") }}</small>
        <span v-if="checks[kind]" role="status"
          >{{ l(checks[kind].ok ? "ok" : "failed") }} ·
          {{ checks[kind].message }}</span
        >
      </div>
    </template>
  </fieldset>
  <div v-if="local && catalogError" class="admin-message warning">
    <p role="alert">{{ l("modelCatalogFailed") }} {{ catalogError }}</p>
    <button type="button" :disabled="checking" @click="refresh">
      {{ l("retry") }}
    </button>
  </div>
</template>

<style scoped>
.model-group,
.model-job {
  display: grid;
  gap: 0.65rem;
}
.model-group legend {
  font-weight: 650;
}
.model-group p,
.model-group dl {
  margin-block: 0;
}
.model-download {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: end;
}
.model-download label {
  flex: 1 1 15rem;
}
.model-job {
  justify-items: start;
  overflow-wrap: anywhere;
}
.model-job progress {
  max-width: 100%;
}
</style>
