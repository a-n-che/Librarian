import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { i18n } from '../src/i18n.js'

test('every literal translation key used in a view resolves in both supported locales', () => {
  const root = fileURLToPath(new URL('../src/', import.meta.url))
  const keys = new Set()
  for (const relative of readdirSync(root, { recursive: true })) {
    if (!relative.endsWith('.vue')) continue
    const source = readFileSync(join(root, relative), 'utf8')
    for (const match of source.matchAll(
      /['"]((?:admin|shell|research)\.[A-Za-z0-9_]+)['"](?!\s*\+)/g,
    ))
      keys.add(match[1])
    if (relative.startsWith('admin')) {
      for (const match of source.matchAll(
        /\bl\(\s*['"]([A-Za-z0-9_]+)['"](?!\s*\+)/g,
      ))
        keys.add('admin.' + match[1])
    }
  }
  assert.ok(keys.size > 100)
  const absent = []
  for (const lang of ['ru', 'en']) {
    const messages = i18n.global.getLocaleMessage(lang)
    for (const key of keys) {
      const [section, name] = key.split('.')
      if (
        typeof messages[section]?.[name] !== 'string' ||
        !messages[section][name].trim()
      )
        absent.push(lang + ':' + key)
    }
  }
  assert.deepEqual(absent, [])
})
