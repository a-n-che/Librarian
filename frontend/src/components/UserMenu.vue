<script setup>
import { Menu, MenuButton, MenuItem, MenuItems } from '@headlessui/vue'
import { session } from '../api.js'
import UiIcon from './UiIcon.vue'
defineProps({ compact: Boolean })
defineEmits(['logout'])
</script>
<template>
  <Menu as="div" class="user-menu" :class="{ compact }"
    ><MenuButton
      :class="compact ? 'icon-btn' : 'user-button'"
      :aria-label="$t('shell.userMenu')"
      :title="$t('shell.userMenu')"
    >
      <UiIcon name="user" /><span v-if="!compact">{{
        session.me.full_name || session.me.username
      }}</span
      ><UiIcon v-if="!compact" name="chev-d" /> </MenuButton
    ><MenuItems class="user-options">
      <span class="muted small"
        >{{ session.me.full_name || session.me.username }} ·
        {{ $t('shell.' + session.me.role) }}</span
      >
      <MenuItem v-slot="{ active }"
        ><button :class="{ active }" @click="session.profileOpen = true">
          <UiIcon name="user" />{{ $t('shell.profile') }}
        </button></MenuItem
      >
      <MenuItem v-slot="{ active }"
        ><button :class="{ active }" @click="$emit('logout')">
          <UiIcon name="logout" />{{ $t('shell.signOut') }}
        </button></MenuItem
      >
    </MenuItems></Menu
  >
</template>
