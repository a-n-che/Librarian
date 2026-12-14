<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useRoute } from "vue-router";
import { api, session } from "../api.js";
import { auditActions, pageSize, query } from "./logic.js";
import { useAdmin } from "./useAdmin.js";
import Pager from "./Pager.vue";
import Feedback from "./Feedback.vue";
import UiIcon from "../components/UiIcon.vue";

const route = useRoute();
const { locale } = useI18n();
const { label: l, valueLabel: v, date, run, busy, error, notice } = useAdmin();
const section = computed(() =>
  /\/(audit|logs)$/.test(route.path)
    ? "audit"
    : /\/errors$/.test(route.path)
      ? "errors"
      : "monitoring",
);
const state = ref(session.state),
  stale = ref(false),
  people = ref([]),
  bases = ref([]),
  filters = ref({}),
  applied = ref({});
const rows = ref([]),
  total = ref(0),
  offset = ref(0);
const componentNames = [
  "app",
  "db",
  "queue",
  "workers_convert",
  "workers_index",
  "qdrant",
  "opensearch",
  "embedding",
  "llm",
  "entry",
];
const healthIcons = { ok: "check", degraded: "half", down: "alert" };
const components = computed(() => {
  const readings = new Map(
    (state.value?.components || []).map((item) => [item.name, item]),
  );
  return [...new Set([...componentNames, ...readings.keys()])].map(
    (name) => readings.get(name) || { name },
  );
});
const disk = computed(() => state.value?.disk || {});
const metric = (n) =>
  Number.isFinite(n)
    ? n.toLocaleString(locale.value, { maximumFractionDigits: 1 })
    : "—";
const diskRead = computed(() => !disk.value.stale || !!disk.value.checked_at);
const activeFilters = computed(() => {
  const args = { ...applied.value };
  if (args.from || args.to)
    args.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  return args;
});
let timer,
  version = 0;
onBeforeUnmount(() => {
  version++;
  clearInterval(timer);
});
async function monitor() {
  const current = version;
  try {
    const snapshot = await api("/api/system/state");
    if (current === version) {
      state.value = snapshot;
      session.state = snapshot;
      stale.value = false;
    }
  } catch (e) {
    if (current === version) stale.value = true;
    throw e;
  }
}
async function loadPage() {
  const current = version;
  const audit = section.value === "audit";
  const filters = {
    ...activeFilters.value,
    offset: offset.value,
    limit: pageSize,
  };
  const result = await api(
    (audit ? "/api/admin/audit" : "/api/admin/pipeline-errors") +
      query(filters),
  );
  if (current === version) {
    if (offset.value && offset.value >= result.total) {
      offset.value = Math.max(
        0,
        Math.floor((result.total - 1) / pageSize) * pageSize,
      );
      return loadPage();
    }
    rows.value = result.items;
    total.value = result.total;
  }
}
async function reload() {
  const current = ++version;
  clearInterval(timer);
  filters.value =
    section.value === "errors"
      ? { kb_id: route.query.kb_id || "", stage: "", status: "" }
      : { actor_id: "", action: "" };
  applied.value = { ...filters.value };
  offset.value = 0;
  rows.value = [];
  total.value = 0;
  if (section.value === "monitoring") {
    timer = setInterval(() => {
      if (!busy.value) run(monitor);
    }, 60000);
    await run(monitor);
    return;
  }
  await run(async () => {
    const filterItems =
      section.value === "audit"
        ? await api("/api/admin/users")
        : await api("/api/admin/kbs");
    if (current !== version) return;
    if (section.value === "audit") people.value = filterItems;
    else bases.value = filterItems;
    await loadPage();
  });
}
watch(() => [section.value, route.query.kb_id], reload, { immediate: true });
function filter() {
  version++;
  applied.value = { ...filters.value };
  offset.value = 0;
  run(loadPage);
}
function page(n) {
  offset.value = n;
  run(loadPage);
}
async function mutate(item, act) {
  if (act === "IGNORED" && !window.confirm(l("ignoreWarning"))) return;
  await run(
    async () => {
      if (act === "retry")
        await api("/api/admin/documents/" + item.document_id + "/reprocess", {
          method: "POST",
        });
      else
        await api("/api/admin/pipeline-errors/" + item.id + "/status", {
          method: "POST",
          body: { status: act },
        });
      await loadPage();
    },
    act === "retry" ? "queued" : "saved",
  );
}
</script>
<template>
  <header class="admin-heading">
    <h1>{{ l(section) }}</h1>
    <button
      v-if="section === 'monitoring'"
      :disabled="busy"
      @click="run(monitor)"
    >
      {{ l("refresh") }}
    </button>
  </header>
  <nav class="admin-tabs" :aria-label="l('sections')">
    <RouterLink
      v-for="s in ['monitoring', 'audit', 'errors']"
      :key="s"
      :aria-current="section === s ? 'page' : undefined"
      :to="'/admin/' + s"
      >{{ l(s === "monitoring" ? "components" : s) }}</RouterLink
    >
  </nav>
  <Feedback :error="error" :notice="notice" :busy="busy" />
  <template v-if="section === 'monitoring'"
    ><p v-if="stale || session.offline" role="status">
      {{ l("snapshotWarning") }}
    </p>
    <p class="admin-subhead">
      <strong>{{ v(state?.server_state) }}</strong> ·
      {{ date(state?.checked_at) }} · {{ l("monitorPolling") }}
    </p>
    <p v-if="disk.warning" class="admin-message warning" role="alert">
      {{
        l("diskWarning", {
          used: disk.usage_percent,
          limit: disk.warning_percent,
        })
      }}
      <span v-if="disk.checked_at">{{ date(disk.checked_at) }}</span>
    </p>
    <p v-if="disk.stale" role="status">
      {{ l("diskStale") }}
      <span v-if="disk.checked_at">{{ date(disk.checked_at) }}</span>
    </p>
    <div class="admin-metrics">
      <div
        v-for="[key, val] in [
          ['queue_depth', metric(state?.queue?.depth)],
          ['queue_active', metric(state?.queue?.active)],
          ['searches', metric(state?.metrics_today?.searches)],
          ['errors_today', metric(state?.metrics_today?.errors_today)],
          [
            'monitorDiskUsage',
            diskRead && Number.isFinite(disk.usage_percent)
              ? (disk.usage_percent / 100).toLocaleString(locale, {
                  style: 'percent',
                })
              : '—',
          ],
          [
            'archiveSize',
            diskRead && Number.isFinite(disk.results_bytes)
              ? l('monitorArchiveMiB', {
                  n: metric(disk.results_bytes / 1048576),
                })
              : '—',
          ],
        ]"
        :key="key"
      >
        <small>{{ l(key) }}</small
        ><strong>{{ val }}</strong>
      </div>
    </div>
    <div class="admin-scroll">
      <table :aria-label="l('components')">
        <thead>
          <tr>
            <th>{{ l("component") }}</th>
            <th>{{ l("status") }}</th>
            <th>{{ l("latency") }}</th>
            <th>{{ l("version") }}</th>
            <th>{{ l("details") }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="c in components" :key="c.name">
            <td>{{ v(c.name) }}</td>
            <td>
              <span v-if="healthIcons[c.state]" class="ops-health"
                ><UiIcon :name="healthIcons[c.state]" />{{ v(c.state) }}</span
              >
              <span v-else :title="l('unknown')">—</span>
              <small v-if="c.enabled === false">{{
                l("disabledInSettings")
              }}</small>
            </td>
            <td>{{ metric(c.latency_ms) }}</td>
            <td>{{ c.version || "—" }}</td>
            <td>{{ c.details || "—" }}</td>
          </tr>
        </tbody>
      </table>
    </div></template
  >
  <template v-else
    ><form class="admin-filters" @submit.prevent="filter">
      <template v-if="section === 'audit'">
        <label
          >{{ l("actor")
          }}<select v-model="filters.actor_id" :aria-label="l('actor')">
            <option value="">{{ l("all") }}</option>
            <option v-for="u in people" :key="u.id" :value="u.id">
              {{ u.full_name }} ({{ u.username }})
            </option>
          </select></label
        >
        <label
          >{{ l("action")
          }}<select v-model="filters.action" :aria-label="l('action')">
            <option value="">{{ l("all") }}</option>
            <option v-for="a in auditActions" :key="a" :value="a">
              {{ v(a) }}
            </option>
          </select></label
        > </template
      ><template v-else>
        <label
          >{{ l("kb")
          }}<select v-model="filters.kb_id" :aria-label="l('kb')">
            <option value="">{{ l("all") }}</option>
            <option v-for="b in bases" :key="b.id" :value="b.id">
              {{ b.name }}
            </option>
          </select></label
        >
        <label
          >{{ l("stage")
          }}<select v-model="filters.stage" :aria-label="l('stage')">
            <option value="">{{ l("all") }}</option>
            <option
              v-for="a in ['SCAN', 'CONVERT', 'INDEX']"
              :key="a"
              :value="a"
            >
              {{ v(a) }}
            </option>
          </select></label
        >
        <label
          >{{ l("status")
          }}<select v-model="filters.status" :aria-label="l('status')">
            <option value="">{{ l("all") }}</option>
            <option
              v-for="a in ['NEW', 'QUEUED_RETRY', 'RESOLVED', 'IGNORED']"
              :key="a"
              :value="a"
            >
              {{ v(a) }}
            </option>
          </select></label
        >
        <label
          >{{ l("tool")
          }}<input v-model.trim="filters.tool" list="pipeline-tools" /><datalist
            id="pipeline-tools"
          >
            <option
              v-for="a in ['docling', 'ocrmypdf', 'pandoc', 'ddjvu', 'indexer']"
              :key="a"
              :value="a"
            /></datalist
        ></label>
      </template>
      <label
        >{{ l("from")
        }}<input type="date" v-model="filters.from" :max="filters.to" /></label
      ><label
        >{{ l("to")
        }}<input type="date" v-model="filters.to" :min="filters.from"
      /></label>
      <button class="btn primary" :disabled="busy">{{ l("apply") }}</button>
      <a
        v-if="section === 'audit'"
        class="btn"
        :href="'/api/admin/audit/export.csv' + query(activeFilters)"
        download="audit.csv"
        >{{ l("exportCsv") }}</a
      >
    </form>
    <div class="admin-scroll">
      <table v-if="section === 'audit'">
        <thead>
          <tr>
            <th>{{ l("when") }}</th>
            <th>{{ l("actor") }}</th>
            <th>{{ l("action") }}</th>
            <th>{{ l("object") }}</th>
            <th>{{ l("address") }}</th>
            <th>{{ l("result") }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in rows" :key="item.id">
            <td>{{ date(item.occurred_at) }}</td>
            <td>{{ item.actor_name }}</td>
            <td>{{ v(item.action) }}</td>
            <td>
              {{
                [item.object_type, item.object_id].filter(Boolean).join(" ") ||
                "—"
              }}
            </td>
            <td>{{ item.address || "—" }}</td>
            <td>{{ v(item.result) }}</td>
          </tr>
        </tbody>
      </table>
      <table v-else>
        <thead>
          <tr>
            <th>{{ l("file") }}</th>
            <th>{{ l("kb") }}</th>
            <th>{{ l("stage") }}</th>
            <th>{{ l("status") }}</th>
            <th>{{ l("updated") }}</th>
            <th>{{ l("actions") }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in rows" :key="item.id">
            <td>
              {{ item.file_path
              }}<small>{{ v(item.error_code) }} · {{ item.message }}</small>
            </td>
            <td>
              {{ bases.find((b) => b.id === item.kb_id)?.name || item.kb_id }}
            </td>
            <td>{{ v(item.stage) }} · {{ item.tool }}</td>
            <td>{{ v(item.status) }}</td>
            <td>{{ date(item.last_seen_at) }}</td>
            <td>
              <button
                v-if="
                  item.document_id && ['NEW', 'IGNORED'].includes(item.status)
                "
                :disabled="busy"
                @click="mutate(item, 'retry')"
              >
                {{ l("reprocess") }}
              </button>
              <button
                v-if="item.status === 'IGNORED'"
                :disabled="busy"
                @click="mutate(item, 'NEW')"
              >
                {{ l("reopen") }}</button
              ><button
                v-if="item.status === 'NEW'"
                :disabled="busy"
                @click="mutate(item, 'IGNORED')"
              >
                {{ l("ignore") }}
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="!rows.length && !busy && !error">{{ l("empty") }}</p>
    <Pager :offset="offset" :total="total" :busy="busy" @page="page"
  /></template>
</template>
<style scoped>
.ops-health {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
}
</style>
