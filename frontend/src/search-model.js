// Pure projections shared by the live result and its saved revisions.
export function questionGroups(subQuestions = [], blocks = [], fallback = '') {
  const roots = subQuestions.filter((item) => item.type !== 'refinement')
  for (const block of blocks) {
    if (!roots.some((question) => question.id === block.sub_question_id)) {
      roots.push({
        id: block.sub_question_id,
        type: 'independent',
        text: fallback,
      })
    }
  }
  return roots.map((root) => ({
    root,
    questions: [
      root,
      ...subQuestions.filter(
        (question) =>
          question.parent === root.id && question.type === 'refinement',
      ),
    ],
    block: blocks.find((item) => item.sub_question_id === root.id),
  }))
}

export function applyEvent(snapshot, event, data) {
  switch (event) {
    case 'search.framework':
      return {
        ...snapshot,
        mode: data.mode,
        sub_questions: data.sub_questions || [],
        degraded: Boolean(data.degraded),
        degraded_reason: data.degraded_reason,
      }
    case 'search.block': {
      const block = data.block || data
      return {
        ...snapshot,
        blocks: [
          ...snapshot.blocks.filter(
            (item) => item.sub_question_id !== block.sub_question_id,
          ),
          block,
        ],
      }
    }
    case 'search.done':
      return {
        ...snapshot,
        used_kb_ids: data.used_kb_ids || [],
        elapsed_ms: data.elapsed_ms,
        degraded: data.degraded ?? snapshot.degraded,
        degraded_reason: data.degraded_reason ?? snapshot.degraded_reason,
        diagnostics: data.diagnostics || {},
      }
    default:
      return snapshot
  }
}

export function replaceRetriedBlock(snapshot, block, questions, usedBases = []) {
  const updated = applyEvent(snapshot, 'search.block', block)
  updated.sub_questions = snapshot.sub_questions.map((q) => questions.find((edit) => edit.id === q.id) || q)
  updated.used_kb_ids = [...new Set([...(snapshot.used_kb_ids || []), ...usedBases])]
  const occurrences = new Map()
  for (const { block: item } of questionGroups(updated.sub_questions, updated.blocks)) {
    for (const hit of item?.findings || []) {
      const seen = occurrences.get(hit.chunk_id) || []
      seen.push(item.sub_question_id)
      occurrences.set(hit.chunk_id, seen)
    }
  }
  updated.blocks = updated.blocks.map((item) => {
    let changed = false
    const findings = item.findings.map((hit) => {
      const other = occurrences.get(hit.chunk_id).find((id) => id !== item.sub_question_id) ?? null
      if ((hit.also_in_sub_question_id ?? null) === other) return hit
      changed = true
      return { ...hit, also_in_sub_question_id: other }
    })
    return changed ? { ...item, findings } : item
  })
  return updated
}

// Return text tokens: rendering uses Vue interpolation for both highlighted and normal text.
export function highlights(fragment, question) {
  const words = new Set(
    question.toLocaleLowerCase().match(/[\p{L}\p{N}]+/gu) || [],
  )
  return fragment
    .split(/([\p{L}\p{N}]+)/gu)
    .filter(Boolean)
    .map((value) => ({
      value,
      match: words.has(value.toLocaleLowerCase()),
    }))
}

export function kbSelection(mode, ids) {
  if (mode === 'EXPLICIT' && ids.length > 0)
    return { kb_mode: 'EXPLICIT', kb_ids: [...new Set(ids)] }
  return { kb_mode: mode === 'ALL' ? 'ALL' : 'AUTO' }
}

// Fragments stay in the browser, including when the link is opened in a new tab.
// One JSON value avoids treating literal &, +, # or percent signs as
// separators. Vue Router encodes the hash once when resolving the location.
export function searchLocation(q, kbs) {
  return {
    name: 'search',
    hash: '#search=' + JSON.stringify(kbs ? { q, kbs } : { q }),
  }
}

export function sharedSearch(fullPath, legacy = {}) {
  const hashAt = fullPath.indexOf('#')
  const fragment = hashAt < 0 ? '' : fullPath.slice(hashAt)
  if (fragment.startsWith('#search=')) {
    try {
      const data = JSON.parse(
        decodeURIComponent(fragment.slice('#search='.length)),
      )
      if (
        typeof data?.q === 'string' &&
        (data.kbs == null || typeof data.kbs === 'string')
      )
        return { q: data.q, kbs: data.kbs || '' }
    } catch {
      // An incomplete shared link leaves the ordinary search form available.
    }
  }
  return { q: legacy.q, kbs: legacy.kbs }
}

export function documentLinks(
  id,
  anchor,
  theme = 'light',
  { source = true, md = true, archive = md } = {},
) {
  const encoded = encodeURIComponent(id)
  const root = '/api/documents/md/' + encoded + '/'
  const safeAnchor = String(anchor || '').replace(/^#/, '')
  const hash = /^(?:chunk|heading)-[A-Za-z0-9_-]+$/.test(safeAnchor)
    ? '#' + safeAnchor
    : ''
  return {
    preview: md
      ? root + '?theme=' + (theme === 'dark' ? 'dark' : 'light') + hash
      : null,
    archive: md && archive ? root + '?download=1' : null,
    source: source ? '/api/documents/' + encoded + '/source' : null,
  }
}
