<script setup>
import { useI18n } from "vue-i18n";
import { pageSize } from "./logic.js";
defineProps({ offset: Number, total: Number, busy: Boolean });
defineEmits(["page"]);
const { t } = useI18n();
</script>
<template>
  <nav
    v-if="total > pageSize"
    class="admin-actions"
    :aria-label="t('admin.pages')"
  >
    <button
      type="button"
      :disabled="offset === 0 || busy"
      @click="$emit('page', offset - pageSize)"
    >
      {{ t("admin.previous") }}
    </button>
    <span
      >{{ offset + 1 }}–{{ Math.min(total, offset + pageSize) }} /
      {{ total }}</span
    >
    <button
      type="button"
      :disabled="offset + pageSize >= total || busy"
      @click="$emit('page', offset + pageSize)"
    >
      {{ t("admin.next") }}
    </button>
  </nav>
</template>
