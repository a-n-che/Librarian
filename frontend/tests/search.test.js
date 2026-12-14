import test from 'node:test'
import assert from 'node:assert/strict'
import {
  applyEvent,
  questionGroups,
  highlights,
  documentLinks,
  kbSelection,
  sharedSearch,
  searchLocation,
} from '../src/search-model.js'
import messages from '../src/search-i18n.js'

test('fragment links preserve literal URL syntax and legacy links preserve filters', () => {
  const q = 'Что значат +, &x, %26, # и 📘?'
  const fragment = searchLocation(q, 'a,b').hash
  assert.deepEqual(sharedSearch('/search' + encodeURI(fragment)), {
    q,
    kbs: 'a,b',
  })
  assert.deepEqual(
    sharedSearch('/search?q=xy&kbs=all', { q: 'xy', kbs: 'all' }),
    { q: 'xy', kbs: 'all' },
  )
})

test('out-of-order blocks preserve framework order and replay updates one block', () => {
  const questions = [
    { id: 'q1', type: 'independent', text: 'Сроки' },
    { id: 'q2', type: 'refinement', parent: 'q1', text: 'В каких отделах?' },
    { id: 'q3', type: 'independent', text: 'Льготы' },
  ]
  let snapshot = applyEvent({ blocks: [] }, 'search.framework', {
    mode: 'decomposed',
    sub_questions: questions,
  })
  for (const id of ['q3', 'q1', 'q1']) {
    snapshot = applyEvent(snapshot, 'search.block', {
      sub_question_id: id,
      status: 'found',
      findings: [{ chunk_id: 'last' }],
    })
  }
  assert.equal(snapshot.blocks.length, 2)
  const groups = questionGroups(snapshot.sub_questions, snapshot.blocks)
  assert.deepEqual(
    groups.map((g) => g.root.id),
    ['q1', 'q3'],
  )
  assert.deepEqual(
    groups[0].questions.map((q) => q.id),
    ['q1', 'q2'],
  )
})
test('as-is snapshots without a framework retain their source question', () => {
  const groups = questionGroups(
    [],
    [{ sub_question_id: 'q1', findings: [], status: 'not_found' }],
    'Когда подать заявку?',
  )
  assert.equal(groups[0].root.text, 'Когда подать заявку?')
  const data = applyEvent({ blocks: [], degraded: true }, 'search.done', {
    used_kb_ids: ['1'],
    elapsed_ms: 157,
  })
  assert.equal(data.degraded, true)
  assert.equal(data.elapsed_ms, 157)
})
test('empty explicit selection falls back to automatic mode', () => {
  assert.deepEqual(kbSelection('EXPLICIT', []), { kb_mode: 'AUTO' })
  assert.deepEqual(kbSelection('EXPLICIT', ['a', 'a', 'b']), {
    kb_mode: 'EXPLICIT',
    kb_ids: ['a', 'b'],
  })
  assert.deepEqual(kbSelection('ALL', ['a']), { kb_mode: 'ALL' })
})
test('highlighting preserves literal markup and matches Russian words case-insensitively', () => {
  const fragment = 'Срок <b>подачи</b>: 10 дней'
  const parts = highlights(fragment, 'СРОК подачи?')
  assert.equal(parts.map((part) => part.value).join(''), fragment)
  assert.deepEqual(
    parts.filter((part) => part.match).map((part) => part.value),
    ['Срок', 'подачи'],
  )
})
test('document navigation stays within document routes and restricts fragment names', () => {
  assert.equal(
    documentLinks('entry', '#chunk-17', 'dark').preview,
    '/api/documents/md/entry/?theme=dark#chunk-17',
  )
  assert.equal(
    documentLinks('entry', 'https://elsewhere/#example').preview,
    '/api/documents/md/entry/?theme=light',
  )
  assert.equal(
    documentLinks('entry', '#heading-2').archive,
    '/api/documents/md/entry/?download=1',
  )
  assert.ok(documentLinks('a/b').source.includes('a%2Fb'))
})

test('each document representation can be withdrawn independently', () => {
  const sourceOnly = documentLinks('one', '#chunk-2', 'dark', {
    md: false,
    source: true,
  })
  assert.equal(sourceOnly.preview, null)
  assert.equal(sourceOnly.archive, null)
  assert.equal(sourceOnly.source, '/api/documents/one/source')
  const mdOnly = documentLinks('two', null, 'light', {
    md: true,
    source: false,
    archive: false,
  })
  assert.equal(mdOnly.source, null)
  assert.equal(mdOnly.archive, null)
  assert.equal(mdOnly.preview, '/api/documents/md/two/?theme=light')
})
test('search dictionaries provide corresponding English and Russian labels', () => {
  assert.deepEqual(
    Object.keys(messages.ru.research),
    Object.keys(messages.en.research),
  )
  assert.ok(Object.values(messages.en.research).every(Boolean))
})
