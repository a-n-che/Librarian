<script setup>
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { api, refreshSession, session, setIdentity } from '../api.js'
const props = defineProps({ dialog: Boolean })
const router = useRouter(),
  route = useRoute(),
  { t } = useI18n()
const setup = computed(
  () => !props.dialog && session.setup && route.name === 'setup',
)
const token = ref(''),
  step = ref(1),
  full = ref(''),
  username = ref(session.expired ? session.me.username : '')
const password = ref(''),
  repeat = ref(''),
  remember = ref(false),
  error = ref(''),
  busy = ref(false)
async function submit() {
  error.value = ''
  if (setup.value && step.value === 1) {
    step.value = 2
    return
  }
  if (setup.value && password.value !== repeat.value) {
    error.value = t('shell.mismatch')
    return
  }
  busy.value = true
  try {
    const initial = setup.value,
      expired = session.expired
    const body = { username: username.value, password: password.value }
    if (initial)
      Object.assign(body, { token: token.value, full_name: full.value })
    else body.remember = remember.value
    const me = await api(initial ? '/api/auth/setup' : '/api/auth/login', {
      method: 'POST',
      body,
    })
    setIdentity(me)
    session.expired = false
    session.loginOpen = false
    session.setup = false
    password.value = repeat.value = token.value = ''
    await refreshSession()
    if (initial) await router.replace('/admin/settings')
    else if (
      !expired &&
      (!props.dialog || (route.meta.admin && me.role !== 'ADMIN'))
    )
      await router.replace('/search')
  } catch (e) {
    error.value = e.message || t('shell.failed')
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <div :class="dialog ? '' : 'auth-page'">
    <section :class="dialog ? '' : 'auth-card'">
      <template v-if="!dialog">
        <h1>
          {{
            $t(
              setup
                ? 'shell.setup'
                : session.server === 'setup_required'
                  ? 'shell.configure'
                  : 'shell.signIn',
            )
          }}
        </h1>
        <p v-if="setup || session.server === 'setup_required'" class="muted">
          {{ $t(setup ? 'shell.first' : 'shell.configureHint') }}
        </p>
      </template>
      <p v-if="dialog && session.expired" class="muted">
        {{ $t('shell.expired') }}
      </p>
      <form class="stack" @submit.prevent="submit">
        <template v-if="setup && step === 1">
          <label class="field"
            >{{ $t('shell.token')
            }}<input
              v-model="token"
              class="input"
              required
              type="password"
              autocomplete="off"
              aria-describedby="token-help"
          /></label>
          <small id="token-help" class="muted">{{
            $t('shell.tokenHelp')
          }}</small>
        </template>
        <template v-else>
          <label class="field"
            >{{ $t('shell.username')
            }}<input
              v-model.trim="username"
              class="input"
              required
              autocomplete="username"
              :readonly="dialog && session.expired"
          /></label>
          <label v-if="setup" class="field"
            >{{ $t('shell.fullName')
            }}<input
              v-model.trim="full"
              class="input"
              required
              autocomplete="name"
          /></label>
          <label class="field"
            >{{ $t('shell.password')
            }}<input
              v-model="password"
              class="input"
              required
              type="password"
              :autocomplete="setup ? 'new-password' : 'current-password'"
          /></label>
          <label v-if="setup" class="field"
            >{{ $t('shell.repeat')
            }}<input
              v-model="repeat"
              class="input"
              required
              type="password"
              autocomplete="new-password"
          /></label>
          <label v-else class="check"
            ><input v-model="remember" type="checkbox" />{{
              $t('shell.remember')
            }}</label
          >
        </template>
        <p v-if="error" role="alert">{{ error }}</p>
        <div class="toolbar">
          <button :disabled="busy" class="btn primary">
            {{
              $t(
                setup
                  ? step === 1
                    ? 'shell.next'
                    : 'shell.createAdmin'
                  : 'shell.signIn',
              )
            }}
          </button>
          <button
            v-if="setup && step === 2"
            type="button"
            class="btn"
            @click="step = 1"
          >
            {{ $t('shell.back') }}
          </button>
        </div>
      </form>
    </section>
  </div>
</template>
