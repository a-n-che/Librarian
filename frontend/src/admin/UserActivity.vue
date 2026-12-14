<script setup>
import { onMounted, ref } from "vue";
import { api } from "../api.js";
import { pageSize, query } from "./logic.js";
import { useAdmin } from "./useAdmin.js";
import Feedback from "./Feedback.vue";
import Pager from "./Pager.vue";

const props = defineProps({ userId: { type: String, required: true } });
const { label: l, valueLabel: v, date, run, busy, error } = useAdmin();
const rows = ref([]),
  total = ref(0),
  offset = ref(0),
  requested = ref(0);
function load(page = 0) {
  requested.value = page;
  return run(async () => {
    const data = await api(
      "/api/admin/audit" +
        query({ actor_id: props.userId, limit: pageSize, offset: page }),
    );
    rows.value = data.items;
    total.value = data.total;
    offset.value = page;
  });
}
onMounted(() => load());
</script>

<template>
  <section :aria-label="l('userActivity')">
    <Feedback :error="error" :busy="busy" />
    <button v-if="error" @click="load(requested)">{{ l("retry") }}</button>
    <div v-if="rows.length" class="admin-scroll">
      <table>
        <thead>
          <tr>
            <th>{{ l("when") }}</th>
            <th>{{ l("action") }}</th>
            <th>{{ l("object") }}</th>
            <th>{{ l("address") }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="event in rows" :key="event.id">
            <td>{{ date(event.occurred_at) }}</td>
            <td>{{ v(event.action) }}</td>
            <td>
              {{
                [event.object_type, event.object_id]
                  .filter(Boolean)
                  .join(" ") || "—"
              }}
            </td>
            <td>{{ event.address || "—" }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else-if="!error && !busy">{{ l("empty") }}</p>
    <Pager :total="total" :offset="offset" :busy="busy" @page="load" />
  </section>
</template>
