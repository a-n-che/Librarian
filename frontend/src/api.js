import { createPinia, defineStore } from 'pinia'
import { enabledLocales } from './locales.js'

export const pinia = createPinia()
export const session = defineStore('session', {
  state: () => ({
    me: { anonymous: true },
    ready: false,
    kbs: [],
    kbsError: false,
    state: null,
    server: 'unknown',
    setup: false,
    offline: false,
    loginOpen: false,
    expired: false,
    profileOpen: false,
    screenKey: 0,
    languages: ['ru', 'en'],
    languageFromBrowser: true,
  }),
})(pinia)

export async function api(
  path,
  { body, method = 'GET', headers, onResponse, ...options } = {},
) {
  if (!(path.startsWith('/api/') && !path.includes('\\')))
    throw new Error('Invalid API path')
  const outbound = new Headers(headers)
  if (body !== undefined) outbound.set('Content-Type', 'application/json')
  if (
    !['GET', 'HEAD', 'OPTIONS'].includes(method.toUpperCase()) &&
    session.me.csrf_token
  ) {
    outbound.set('X-CSRF-Token', session.me.csrf_token)
  }
  const response = await fetch(path, {
    ...options,
    credentials: 'same-origin',
    headers: outbound,
    method,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  onResponse?.(response)
  const raw = await response.text()
  const data =
    raw && response.headers.get('content-type')?.includes('json')
      ? JSON.parse(raw)
      : raw
  if (!response.ok) {
    if (
      response.status === 401 &&
      !session.me.anonymous &&
      ![
        '/api/auth/login',
        '/api/me/password',
        '/api/me/key/reveal',
        '/api/auth/setup',
      ].includes(path) &&
      !path.endsWith('/key')
    ) {
      session.expired = true
      session.loginOpen = true
    }
    throw Object.assign(new Error(data?.message || response.statusText), {
      code: data?.code,
      status: response.status,
      details: data?.details,
    })
  }
  return data
}

export function setIdentity(me) {
  if (session.me.username !== me.username || session.me.role !== me.role) {
    session.screenKey++
    session.kbs = []
    session.state = null
    session.profileOpen = false
  }
  session.me = me
}

let run = 0
let uiRevision = 0

// Only the public UI policy is accepted here. The full settings response also
// contains administrative fields and must never be shared with another tab.
export function updateInterfaceDefaults(values) {
  uiRevision++
  if (values['ui.default_theme'] !== undefined) session.me.theme = values['ui.default_theme']
  if (values['ui.default_language'] !== undefined) session.me.language = values['ui.default_language']
  if (Array.isArray(values['ui.enabled_locales'])) {
    session.languages = enabledLocales(values['ui.enabled_locales'].join(','))
  }
  if (typeof values['ui.language_from_browser'] === 'boolean') {
    session.languageFromBrowser = values['ui.language_from_browser']
  }
}

export async function refreshSession() {
  const generation = ++run
  const revision = uiRevision
  try {
    let server, first, languages, languageFromBrowser
    const me = await api('/api/me', {
      onResponse: (r) => {
        first = r.headers.get('X-Librarian-Setup')
        server = r.headers.get('X-Librarian-State')
        languages = enabledLocales(r.headers.get('X-Librarian-Locales'))
        languageFromBrowser =
          r.headers.get('X-Librarian-Language-From-Browser') !== 'false'
      },
    })
    if (generation !== run) return
    if (me.anonymous && !session.me.anonymous) {
      session.expired = true
      session.loginOpen = true
      // Preserve the active form for the same user. Conceal it behind the modal.
      return
    }
    if (revision === uiRevision) {
      session.languages = languages
      session.languageFromBrowser = languageFromBrowser
    } else {
      // A settings save finished while this profile request was in flight.
      me.theme = session.me.theme
      me.language = session.me.language
    }
    setIdentity(me)
    session.setup = first === 'required'
    if (me.role !== 'ADMIN' || me.must_change_password) {
      session.server = server || (session.setup ? 'setup_required' : 'unknown')
      session.offline = false
    }
    if (me.must_change_password) {
      session.profileOpen = true
      session.kbs = []
      return
    }
    if (me.role === 'ADMIN') {
      const state = await api('/api/system/state')
      if (generation !== run) return
      session.state = state
      session.server = state.server_state
      session.offline = false
    }
    if (session.server !== 'unavailable' && !session.setup) {
      try {
        const bases = await api('/api/kbs')
        if (generation !== run) return
        session.kbs = bases
        session.kbsError = false
      } catch {
        if (generation !== run) return
        session.kbs = []
        session.kbsError = true
      }
    }
  } catch (error) {
    if (generation === run && error.status === 401) {
      session.loginOpen = true
      session.offline = false
      return
    }
    if (generation !== run || (error.status === 401 && session.expired)) return
    session.offline = true
    session.kbs = []
    session.server = 'unavailable'
  } finally {
    if (generation === run) session.ready = true
  }
}

export function forgetSession() {
  run++
  setIdentity({ anonymous: true })
  session.profileOpen = session.loginOpen = session.expired = false
}
