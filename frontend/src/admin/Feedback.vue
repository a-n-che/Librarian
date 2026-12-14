<script setup>
import { useI18n } from "vue-i18n";
defineProps({ error: String, notice: String, busy: Boolean });
const { t } = useI18n();
</script>
<template>
  <p v-if="error" role="alert" class="admin-message warning">{{ error }}</p>
  <p v-else-if="notice || busy" role="status" class="admin-message">
    {{ busy ? t("admin.loading") : notice }}
  </p>
</template>
