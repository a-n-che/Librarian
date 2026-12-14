<script setup>
import { onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api, refreshSession, session } from '../api.js'
import {
  effectiveTheme,
  hasPersonalPreferences,
  resetPreferences,
  setPreference,
} from '../preferences.js'
import UiIcon from './UiIcon.vue'
const { t, locale } = useI18n()
const mode = ref(session.me.must_change_password ? 'password' : 'info')
const current = ref(''),
  password = ref(''),
  repeat = ref(''),
  secret = ref(''),
  notice = ref(''),
  error = ref(''),
  busy = ref(false)
const confirmation = ref('')
function navigate(next) {
  mode.value = next
  secret.value = confirmation.value = ''
  notice.value = error.value = ''
}
async function run(fn) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    await fn()
  } catch (e) {
    error.value = e.message || t('shell.failed')
  } finally {
    busy.value = false
  }
}
function changePassword() {
  if (password.value !== repeat.value) {
    error.value = t('shell.mismatch')
    return
  }
  run(async () => {
    const response = await api('/api/me/password', {
      method: 'POST',
      body: { current_password: current.value, new_password: password.value },
    })
    if (response?.csrf_token) session.me.csrf_token = response.csrf_token
    current.value = password.value = repeat.value = ''
    session.me.must_change_password = false
    await refreshSession()
    navigate('info')
    notice.value = 'shell.changed'
  })
}
function createKey() {
  run(async () => {
    await api('/api/me/key', { method: 'POST' })
    navigate('info')
    notice.value = 'shell.created'
  })
}
async function copyValue(value) {
  if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(value)
  else {
    secret.value = value
    throw new Error(t('shell.copyManually'))
  }
  notice.value = 'shell.copied'
}
function reveal() {
  run(async () => {
    const action = mode.value
    const value = (
      await api('/api/me/key/reveal', {
        method: 'POST',
        body: { password: confirmation.value },
      })
    ).value
    navigate('info')
    if (action === 'copy') await copyValue(value)
    else secret.value = value
  })
}
onUnmounted(() => {
  secret.value =
    current.value =
    password.value =
    repeat.value =
    confirmation.value =
      ''
})
</script>
<template>
  <div class="stack">
    <template v-if="mode === 'password'">
      <p v-if="session.me.must_change_password">{{ t('shell.mustChange') }}</p>
      <form class="stack" @submit.prevent="changePassword">
        <label class="field"
          >{{ t('shell.current')
          }}<input
            v-model="current"
            class="input"
            required
            type="password"
            autocomplete="current-password"
        /></label>
        <label class="field"
          >{{ t('shell.newPassword')
          }}<input
            v-model="password"
            class="input"
            required
            type="password"
            autocomplete="new-password"
        /></label>
        <label class="field"
          >{{ t('shell.repeat')
          }}<input
            v-model="repeat"
            class="input"
            required
            type="password"
            autocomplete="new-password"
        /></label>
        <div class="toolbar">
          <button :disabled="busy" class="btn primary">
            {{ t('shell.passwordChange') }}
          </button>
          <button
            v-if="!session.me.must_change_password"
            type="button"
            class="btn"
            @click="navigate('info')"
          >
            {{ t('shell.cancel') }}
          </button>
        </div>
      </form>
    </template>
    <template v-else-if="mode === 'key'">
      <p>{{ t('shell.keyWarning') }}</p>
      <div class="toolbar">
        <button :disabled="busy" class="btn primary" @click="createKey">
          {{ t('shell.confirm') }}
        </button>
        <button class="btn" @click="navigate('info')">
          {{ t('shell.cancel') }}
        </button>
      </div>
    </template>
    <form
      v-else-if="mode === 'copy' || mode === 'reveal'"
      class="stack"
      @submit.prevent="reveal"
    >
      <label class="field"
        >{{ t('shell.current')
        }}<input
          v-model="confirmation"
          class="input"
          type="password"
          required
          autocomplete="current-password"
      /></label>
      <div class="toolbar">
        <button :disabled="busy" class="btn primary">
          {{ t('shell.confirm') }}
        </button>
        <button class="btn" type="button" @click="navigate('info')">
          {{ t('shell.cancel') }}
        </button>
      </div>
    </form>
    <template v-else>
      <div>
        <strong>{{ session.me.full_name || session.me.username }}</strong>
        <p class="muted">
          {{ session.me.username }} · {{ t('shell.' + session.me.role) }}
        </p>
      </div>
      <fieldset class="fieldset">
        <legend>{{ t('shell.theme') }}</legend>
        <div class="seg">
          <label v-for="choice in ['light', 'dark']" :key="choice"
            ><input
              type="radio"
              name="theme"
              :checked="effectiveTheme === choice"
              @change="setPreference('theme', choice)"
            /><span>{{ t('shell.' + choice) }}</span></label
          >
        </div>
      </fieldset>
      <label class="field"
        >{{ t('shell.language')
        }}<select
          class="input"
          :value="locale"
          @change="setPreference('language', $event.target.value)"
        >
          <option v-for="lang in session.languages" :key="lang" :value="lang">
            {{ t('shell.' + lang) }}
          </option>
        </select></label
      >
      <button
        v-if="hasPersonalPreferences"
        type="button"
        class="btn-link standalone"
        @click="resetPreferences"
      >
        {{ t('shell.followSettings') }}
      </button>
      <button class="btn standalone" @click="navigate('password')">
        {{ t('shell.passwordChange') }}
      </button>
      <section class="stack profile-key">
        <h3>{{ t('shell.key') }}</h3>
        <div class="toolbar">
          <button class="btn" @click="navigate('key')">
            <UiIcon name="key" />{{ t('shell.createKey') }}
          </button>
          <button
            :disabled="busy"
            class="btn"
            @click="secret ? (secret = '') : navigate('reveal')"
          >
            {{ t(secret ? 'shell.hide' : 'shell.reveal') }}
          </button>
          <button
            :disabled="busy"
            class="btn"
            @click="secret ? run(() => copyValue(secret)) : navigate('copy')"
          >
            {{ t('shell.copy') }}
          </button>
        </div>
        <input
          v-if="secret"
          :aria-label="t('shell.key')"
          class="input mono"
          readonly
          :value="secret"
          @focus="$event.target.select()"
        />
      </section>
    </template>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ t(notice) }}</p>
  </div>
</template>
