import { afterEach, test } from 'node:test'
import assert from 'node:assert/strict'
import {
  api,
  session,
  forgetSession,
  refreshSession,
  setIdentity,
  updateInterfaceDefaults,
} from '../src/api.js'
const nativeFetch = globalThis.fetch
const admin = {
  username: 'admin',
  role: 'ADMIN',
  anonymous: false,
  csrf_token: 'test-only',
}
afterEach(() => {
  globalThis.fetch = nativeFetch
  forgetSession()
})

test('an older in-flight profile response cannot undo an acknowledged interface settings save', async () => {
  let reply
  globalThis.fetch = async (path) => {
    if (path === '/api/me')
      return new Promise((resolve) => {
        reply = resolve
      })
    if (path === '/api/system/state')
      return Response.json({ server_state: 'ready' })
    return Response.json([])
  }
  setIdentity({ ...admin, theme: 'light', language: 'ru' })
  const pending = refreshSession()
  updateInterfaceDefaults({
    'ui.default_theme': 'dark',
    'ui.default_language': 'en',
    'ui.enabled_locales': ['en'],
    'ui.language_from_browser': false,
  })
  reply(
    Response.json(
      { ...admin, theme: 'light', language: 'ru' },
      {
        headers: {
          'X-Librarian-Locales': 'ru,en',
          'X-Librarian-Language-From-Browser': 'true',
        },
      },
    ),
  )
  await pending
  assert.equal(session.me.theme, 'dark')
  assert.equal(session.me.language, 'en')
  assert.deepEqual(session.languages, ['en'])
  assert.equal(session.languageFromBrowser, false)
})

test('authenticated mutations carry the CSRF header and preserve ETag', async () => {
  setIdentity(admin)
  globalThis.fetch = async (path, options) => {
    assert.equal(options.credentials, 'same-origin')
    assert.equal(options.headers.get('X-CSRF-Token'), admin.csrf_token)
    assert.equal(options.headers.get('If-Match'), '"1"')
    assert.deepEqual(JSON.parse(options.body), { name: 'Document' })
    return Response.json({ ok: true }, { headers: { ETag: '"2"' } })
  }
  let tag
  const body = await api('/api/admin/kbs/1', {
    method: 'PATCH',
    body: { name: 'Document' },
    headers: { 'If-Match': '"1"' },
    onResponse: (r) => {
      tag = r.headers.get('ETag')
    },
  })
  assert.equal(tag, '"2"')
  assert.deepEqual(body, { ok: true })
})
test('setup status is read without requesting privileged diagnostics', async () => {
  const paths = []
  globalThis.fetch = async (path) => {
    paths.push(path)
    return Response.json(
      { anonymous: true },
      {
        headers: {
          'X-Librarian-Setup': 'required',
          'X-Librarian-State': 'setup_required',
        },
      },
    )
  }
  await refreshSession()
  assert.equal(session.setup, true)
  assert.deepEqual(paths, ['/api/me'])
})
test('forced password change precedes ordinary data loading', async () => {
  const paths = []
  globalThis.fetch = async (path) => {
    paths.push(path)
    return Response.json({ ...admin, must_change_password: true })
  }
  await refreshSession()
  assert.equal(session.profileOpen, true)
  assert.deepEqual(paths, ['/api/me'])
})
test('an expired session is reauthenticated without losing its in-progress view', async () => {
  setIdentity(admin)
  globalThis.fetch = async () =>
    Response.json(
      { code: 'AUTH_REQUIRED', message: 'Expired' },
      { status: 401 },
    )
  await assert.rejects(api('/api/search/sessions'), (e) => e.status === 401)
  assert.equal(session.loginOpen, true)
  assert.equal(session.expired, true)
  assert.equal(session.me.username, 'admin')
})
test('schema validation feedback is retained and password typos do not expire the session', async () => {
  setIdentity(admin)
  globalThis.fetch = async () =>
    Response.json(
      { code: 'AUTH_REQUIRED', message: 'Wrong password' },
      { status: 401 },
    )
  await assert.rejects(
    api('/api/me/key/reveal', { method: 'POST', body: { password: 'wrong' } }),
    { code: 'AUTH_REQUIRED' },
  )
  assert.equal(session.expired, false)
})
test('CSRF tokens cannot be sent to an external URL', async () => {
  await assert.rejects(
    api('https://example.invalid/api/settings'),
    /Invalid API path/,
  )
  await assert.rejects(
    api('//example.invalid/api/settings'),
    /Invalid API path/,
  )
})
