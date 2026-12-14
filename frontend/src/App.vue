<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { api, forgetSession, refreshSession, session } from './api.js'
import { observePreferences } from './preferences.js'
import AuthView from './views/AuthView.vue'
import IconSprite from './components/IconSprite.vue'
import UiIcon from './components/UiIcon.vue'
import ShellDialog from './components/ShellDialog.vue'
import UserMenu from './components/UserMenu.vue'
import SetupChecklist from './components/SetupChecklist.vue'
import ProfilePanel from './components/ProfilePanel.vue'

const { t } = useI18n(),
  router = useRouter(),
  route = useRoute()
const links = [
  { key: 'search', to: '/search', icon: 'search' },
  { key: 'kbs', to: '/admin/kbs', icon: 'book' },
  { key: 'users', to: '/admin/users', icon: 'users' },
  { key: 'settings', to: '/admin/settings', icon: 'sliders' },
  { key: 'monitoring', to: '/admin/monitoring', icon: 'pulse' },
]
const admin = computed(() => session.me.role === 'ADMIN')
const knownMonitor = computed(
  () => admin.value && route.path.endsWith('/monitoring') && !!session.state,
)
const offline = computed(
  () => session.offline || session.server === 'unavailable',
)
const disabled = computed(() => offline.value && !knownMonitor.value)
const allowed = computed(() => !route.meta.admin || admin.value)
const authPage = computed(() => ['login', 'setup'].includes(route.name))
const preview = ref(false)
function setPreview(event) {
  preview.value = !!event.detail
}
const showList = computed(
  () =>
    !session.me.anonymous &&
    !authPage.value &&
    !preview.value &&
    (route.name === 'search' ||
      /\/(kbs|users|settings)(\/|$)/.test(route.path)),
)
const small = window.matchMedia('(max-width:1279px)')
const expanded = ref(!small.matches),
  setupStarted = ref(false),
  notice = ref('')
const down = computed(() =>
  (session.state?.components || [])
    .filter((c) => ['down', 'degraded'].includes(c.state))
    .map((c) => t('shell.component_' + c.name)),
)
function resize() {
  expanded.value = !small.matches
}
function historyNavigate() {
  if (small.matches) expanded.value = false
}
watch(
  () => route.fullPath,
  () => {
    if (small.matches) expanded.value = false
    preview.value = false
    notice.value = ''
  },
)
watch(
  () => [
    session.ready,
    session.server,
    session.setup,
    admin.value,
    route.fullPath,
  ],
  () => {
    if (!session.ready || offline.value) return
    if (session.setup && route.name !== 'setup') {
      router.replace('/setup')
      return
    }
    if (!session.setup && session.server === 'setup_required') {
      if (admin.value) {
        setupStarted.value = true
        if (
          !route.meta.admin ||
          !/\/(settings|monitoring)(\/|$)/.test(route.path)
        )
          router.replace('/admin/settings')
      } else if (route.name !== 'login') router.replace('/login')
    }
    if (
      !session.setup &&
      session.server !== 'setup_required' &&
      route.name === 'setup'
    )
      router.replace(admin.value ? '/admin/settings' : '/search')
  },
)
async function logout() {
  try {
    await api('/api/auth/logout', { method: 'POST' })
  } catch (e) {
    if (e.status !== 401) {
      notice.value = e.message || t('shell.failed')
      return
    }
  }
  forgetSession()
  await router.replace('/search')
  await refreshSession()
}
async function newQuestion() {
  await router.push('/search')
  window.dispatchEvent(new Event('librarian:new-question'))
}
function active(link) {
  return (
    route.path === link.to ||
    route.path.startsWith(link.to + '/') ||
    (link.key === 'monitoring' &&
      ['/admin/errors', '/admin/audit'].includes(route.path))
  )
}
let timer, stopPreferences
function visible() {
  if (!document.hidden && !session.expired) refreshSession()
}
onMounted(() => {
  stopPreferences = observePreferences()
  refreshSession()
  timer = setInterval(visible, 30000)
  window.addEventListener('librarian:preview', setPreview)
  window.addEventListener('librarian:history-navigate', historyNavigate)
  document.addEventListener('visibilitychange', visible)
  small.addEventListener('change', resize)
})
onUnmounted(() => {
  stopPreferences?.()
  clearInterval(timer)
  window.removeEventListener('librarian:preview', setPreview)
  window.removeEventListener('librarian:history-navigate', historyNavigate)
  document.removeEventListener('visibilitychange', visible)
  small.removeEventListener('change', resize)
})
</script>
<template>
  <IconSprite /><a class="skip-link" href="#workspace">{{ t('shell.skip') }}</a>
  <header class="shell-header">
    <button
      v-if="showList && !disabled"
      class="icon-btn"
      :aria-label="t('shell.sidebar')"
      :title="t('shell.sidebar')"
      aria-controls="workspace-list"
      :aria-expanded="expanded"
      @click="expanded = !expanded"
    >
      <UiIcon name="panel" />
    </button>
    <RouterLink class="brand" to="/search">{{ t('shell.brand') }}</RouterLink>
    <div v-if="session.ready && !offline" class="header-actions">
      <button
        v-if="!authPage && session.server !== 'setup_required'"
        class="btn btn-sm new-question"
        :aria-label="t('shell.newQuestion')"
        :title="t('shell.newQuestion')"
        @click="newQuestion"
      >
        <UiIcon name="plus" /><span>{{ t('shell.newQuestion') }}</span>
      </button>
      <UserMenu v-if="!session.me.anonymous" compact @logout="logout" />
      <button
        v-else-if="!authPage"
        class="btn primary"
        @click="session.loginOpen = true"
      >
        {{ t('shell.signIn') }}
      </button>
    </div>
  </header>
  <div v-if="notice" class="shell-banner" role="alert">{{ notice }}</div>
  <div
    v-if="session.server === 'limited' && admin"
    class="shell-banner"
    role="status"
  >
    <UiIcon name="alert" />
    <span
      ><b>{{ t('shell.limited') }}</b
      ><span v-if="down.length"> · {{ down.join(', ') }}</span></span
    >
    <RouterLink to="/admin/settings">{{ t('shell.settings') }}</RouterLink>
  </div>
  <div class="shell-layout">
    <nav
      v-if="admin && !authPage && !disabled"
      class="shell-rail"
      :aria-label="t('shell.navigation')"
    >
      <RouterLink
        v-for="link in links"
        v-show="
          session.server !== 'setup_required' ||
          ['settings', 'monitoring'].includes(link.key)
        "
        :key="link.key"
        :to="link.to"
        :aria-current="active(link) ? 'page' : undefined"
        :title="t('shell.' + link.key)"
        :aria-label="t('shell.' + link.key)"
        :class="{ active: active(link) }"
        ><UiIcon :name="link.icon"
      /></RouterLink>
    </nav>
    <button
      v-if="showList && expanded && !offline"
      class="drawer-scrim"
      :aria-label="t('shell.close')"
      @click="expanded = false"
    />
    <aside
      id="workspace-list"
      v-show="showList && expanded && !disabled"
      class="section-aside"
    >
      <div id="section-nav" />
      <UserMenu v-if="!session.me.anonymous" @logout="logout" />
    </aside>
    <div class="workspace-pane">
      <div id="workspace" tabindex="-1" class="workspace">
        <section v-if="!session.ready" class="auth-page" aria-live="polite">
          <p>{{ t('shell.busy') }}</p>
        </section>
        <section v-else-if="disabled" class="auth-page">
          <div class="auth-card stack">
            <UiIcon name="alert" />
            <h1>{{ t('shell.unavailable') }}</h1>
            <p class="muted">{{ t('shell.offline') }}</p>
            <button class="btn standalone" @click="refreshSession">
              {{ t('shell.retry') }}
            </button>
          </div>
        </section>
        <section v-else-if="!allowed" class="auth-page">
          <div class="auth-card stack">
            <h1>{{ t('shell.denied') }}</h1>
            <RouterLink class="btn standalone" to="/search">{{
              t('shell.toSearch')
            }}</RouterLink>
          </div>
        </section>
        <template v-else>
          <SetupChecklist
            v-if="
              admin &&
              /\/settings(\/|$)/.test(route.path) &&
              (setupStarted || session.server === 'setup_required')
            "
            @finish="setupStarted = false"
          />
          <RouterView
            v-if="!session.me.must_change_password"
            v-slot="{ Component }"
            ><component
              :is="Component"
              :key="route.name === 'search' ? 'search' : session.screenKey"
          /></RouterView>
        </template>
      </div>
      <div id="workspace-actions" class="workspace-actions"></div>
    </div>
  </div>
  <ShellDialog
    v-if="!offline && session.loginOpen"
    :title="t('shell.signIn')"
    :locked="session.expired"
    @close="session.loginOpen = false"
    ><AuthView dialog /><button
      v-if="session.expired"
      class="btn btn-ghost"
      @click="logout"
    >
      {{ t('shell.signOut') }}
    </button></ShellDialog
  >
  <ShellDialog
    v-else-if="
      !offline && (session.profileOpen || session.me.must_change_password)
    "
    :title="t('shell.profile')"
    :locked="session.me.must_change_password"
    @close="session.profileOpen = false"
    ><ProfilePanel
  /></ShellDialog>
</template>
