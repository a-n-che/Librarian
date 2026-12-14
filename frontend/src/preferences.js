import { computed, ref, watch, watchEffect } from 'vue'
import { session, updateInterfaceDefaults } from './api.js'
import { i18n } from './i18n.js'
import { chooseLocale } from './locales.js'

const personal = ref({})
const policyKeys = [
  'ui.default_theme',
  'ui.default_language',
  'ui.enabled_locales',
  'ui.language_from_browser',
]
const policyStorageKey = 'librarian.ui-policy'
const languages = ref(navigator.languages || [navigator.language])
const accountKey = computed(() =>
  !session.me.anonymous && session.me.username
    ? 'librarian.ui.' + session.me.username
    : null,
)

function readPersonal() {
  try {
    const value =
      accountKey.value && JSON.parse(localStorage.getItem(accountKey.value))
    return value && typeof value === 'object' ? value : {}
  } catch {
    return {}
  }
}

export const effectiveTheme = computed(() =>
  (personal.value.theme || session.me.theme) === 'dark' ? 'dark' : 'light',
)
const effectiveLanguage = computed(() => {
  const useBrowser = session.me.anonymous
    ? session.languageFromBrowser
    : !session.me.language
  return chooseLocale(
    session.languages,
    personal.value.language,
    useBrowser ? languages.value : [],
    session.me.language || 'ru',
  )
})
export const hasPersonalPreferences = computed(() =>
  Boolean(personal.value.theme || personal.value.language),
)

function savePersonal(value) {
  if (!accountKey.value) return
  personal.value = value
  try {
    if (Object.keys(value).length)
      localStorage.setItem(accountKey.value, JSON.stringify(value))
    else localStorage.removeItem(accountKey.value)
  } catch {
    /* The selection still applies in this tab when storage is restricted. */
  }
}
export function setPreference(key, value) {
  savePersonal({ ...personal.value, [key]: value })
}
export function resetPreferences() {
  savePersonal({})
}

export function applyInterfaceSettings(values) {
  const policy = Object.fromEntries(
    policyKeys
      .filter((k) => Object.hasOwn(values, k))
      .map((k) => [k, values[k]]),
  )
  if (!Object.keys(policy).length) return
  updateInterfaceDefaults(policy)
  try {
    localStorage.setItem(policyStorageKey, JSON.stringify(policy))
  } catch {
    /* Other tabs also receive the policy during their normal session refresh. */
  }
}

export function observePreferences() {
  const stopAccount = watch(
    accountKey,
    () => {
      personal.value = readPersonal()
    },
    { immediate: true, flush: 'sync' },
  )
  const stopEffects = watchEffect(
    () => {
      const lang = effectiveLanguage.value
      document.documentElement.dataset.theme = effectiveTheme.value
      i18n.global.locale.value = lang
      document.documentElement.lang = lang
      document.title = i18n.global.t('shell.brand')
    },
    { flush: 'sync' },
  )
  function storage(event) {
    if (event.key === accountKey.value || event.key === null)
      personal.value = readPersonal()
    if (event.key !== policyStorageKey || !event.newValue) return
    try {
      updateInterfaceDefaults(JSON.parse(event.newValue))
    } catch {
      /* Ignore invalid browser storage. */
    }
  }
  function browserLanguageChanged() {
    languages.value = navigator.languages || [navigator.language]
  }
  window.addEventListener('storage', storage)
  window.addEventListener('languagechange', browserLanguageChanged)
  return () => {
    stopAccount()
    stopEffects()
    window.removeEventListener('storage', storage)
    window.removeEventListener('languagechange', browserLanguageChanged)
  }
}
