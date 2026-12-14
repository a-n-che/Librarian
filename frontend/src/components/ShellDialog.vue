<script setup>
import { Dialog, DialogPanel, DialogTitle } from '@headlessui/vue'
import UiIcon from './UiIcon.vue'
defineProps({ title: { type: String, required: true }, locked: Boolean })
const emit = defineEmits(['close'])
</script>
<template>
  <Dialog :open="true" class="shell-dialog" @close="!locked && emit('close')">
    <div class="dialog-bg" aria-hidden="true" />
    <div class="dialog-wrap">
      <DialogPanel class="dialog-card">
        <div class="dialog-header">
          <DialogTitle as="h2">{{ title }}</DialogTitle>
          <button
            v-if="!locked"
            type="button"
            class="icon-btn"
            :aria-label="$t('shell.close')"
            :title="$t('shell.close')"
            @click="emit('close')"
          >
            <UiIcon name="x" />
          </button>
        </div>
        <slot />
      </DialogPanel>
    </div>
  </Dialog>
</template>
