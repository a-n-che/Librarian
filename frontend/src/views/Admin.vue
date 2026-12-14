<script setup>
import { computed } from "vue";
import { useRoute } from "vue-router";
import Knowledge from "../admin/Knowledge.vue";
import Users from "../admin/Users.vue";
import Settings from "../admin/Settings.vue";
import Operations from "../admin/Operations.vue";
import "../admin/admin.css";
const route = useRoute();
const selected = computed(() => {
  const path = route.path.replace(/^\/admin(?=\/|$)/, "").split("/")[1];
  return (
    { kbs: Knowledge, users: Users, settings: Settings }[path] || Operations
  );
});
</script>
<template>
  <main class="admin-work"><component :is="selected" /></main>
</template>
