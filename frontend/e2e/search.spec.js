import assert from 'node:assert/strict'
import { expect, test } from '@playwright/test'

test('анонимный поиск повторяется после сбоя без обращения к истории', async ({
  page,
}) => {
  const requests = []
  let tries = 0
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    requests.push(path)
    if (path === '/api/me') return route.fulfill({ json: { anonymous: true } })
    if (path === '/api/kbs')
      return route.fulfill({
        json: [{ id: 'public', name: 'Инструкции', is_public: true }],
      })
    if (path === '/api/search') {
      tries++
      return route.fulfill({
        json: {
          search_id: 'anon-' + tries,
          stream_url: '/api/search/anon-' + tries + '/events',
        },
      })
    }
    if (path.endsWith('/events')) {
      const events =
        tries === 1
          ? [['search.failed', { message: 'Временный сбой поиска' }]]
          : [
              ['search.framework', { mode: 'as_is', degraded: true, degraded_reason: 'invalid_response' }],
              [
                'search.block',
                { sub_question_id: 'q1', status: 'not_found', findings: [] },
              ],
              [
                'search.done',
                { used_kb_ids: ['public'], elapsed_ms: 125, degraded: true },
              ],
            ]
      return route.fulfill({
        contentType: 'text/event-stream',
        body: events
          .map(
            ([name, data]) =>
              'event: ' + name + '\ndata: ' + JSON.stringify(data) + '\n\n',
          )
          .join(''),
      })
    }
    return route.fulfill({
      status: 404,
      json: { message: 'Unexpected request' },
    })
  })
  await page.goto('/search')
  await page
    .getByRole('textbox', { name: 'Вопрос', exact: true })
    .fill('В каких случаях?')
  await page.getByRole('button', { name: 'Спросить', exact: true }).click()
  await page.getByText('Временный сбой поиска').waitFor()
  await page.getByRole('button', { name: 'Повторить', exact: true }).click()
  await page.getByText('Поиск по исходному вопросу', { exact: true }).waitFor()
  await page.getByText('Модель вернула некорректный план поиска. Поиск выполнен по исходному вопросу.').waitFor()
  assert.equal(tries, 2)
  assert.equal(
    JSON.parse(
      decodeURIComponent(new URL(page.url()).hash.slice('#search='.length)),
    ).q,
    'В каких случаях?',
  )
  assert.equal(
    requests.some((path) => path.includes('/sessions')),
    false,
  )
})

test.use({ locale: 'ru-RU', viewport: { width: 1440, height: 900 } })

for (const expanded of [false, true]) {
  test('после входа вопрос сохраняется, расширение доступа: ' + expanded, async ({ page }) => {
    let loggedIn = false
    const me = { anonymous: false, role: 'USER', username: 'reader', full_name: 'Ирина',
      theme: 'light', language: 'ru', csrf_token: 'test' }
    const original = 'Где найти регламент?'
    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname
      const json = (data) => route.fulfill({ json: data })
      if (path === '/api/me') return json(loggedIn ? me : { anonymous: true })
      if (path === '/api/auth/login') { loggedIn = true; return json(me) }
      if (path === '/api/kbs') return json([
        { id: 'k', name: 'Общая' }, ...(expanded && loggedIn ? [{ id: 'k2', name: 'Рабочая' }] : []),
      ])
      if (path === '/api/search/sessions') return json({ items: [], total: 0 })
      if (path === '/api/search') return json({ search_id: 't', stream_url: '/api/search/t/events' })
      if (path.endsWith('/events')) {
        const frames = [['search.framework', { mode: 'as_is', sub_questions: [
          { id: 'q1', type: 'independent', text: original }] }],
          ['search.block', { sub_question_id: 'q1', status: 'not_found', findings: [] }],
          ['search.done', { elapsed_ms: 10, used_kb_ids: ['k'] }]]
        return route.fulfill({ contentType: 'text/event-stream',
          body: frames.map(([n, d]) => 'event: ' + n + '\ndata: ' + JSON.stringify(d) + '\n\n').join('') })
      }
      return route.fulfill({ status: 404, json: {} })
    })
    await page.goto('/search')
    await page.getByRole('textbox', { name: 'Вопрос', exact: true }).fill(original)
    await page.getByRole('button', { name: 'Спросить' }).click()
    await expect(page.locator('.rs-end')).toBeVisible()
    await page.getByRole('button', { name: 'Войти', exact: true }).click()
    const login = page.getByRole('dialog')
    await login.locator('input[autocomplete="username"]').fill('reader')
    await login.locator('input[type="password"]').fill('test-password')
    await Promise.all([page.waitForResponse((r) => loggedIn && r.url().endsWith('/api/kbs')),
      login.getByRole('button', { name: 'Войти' }).click()])
    await expect(page.getByRole('heading', { name: original })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Повторить с учётом ваших прав' })).toHaveCount(expanded ? 1 : 0)
  })
}

test('анонимная правка и близкие результаты затрагивают только выбранный блок', async ({ page }, testInfo) => {
  const questions = [
    { id: 'q1', type: 'independent', text: 'Срок сдачи отчёта?' },
    { id: 'q2', type: 'refinement', parent: 'q1', text: 'За квартал' },
    { id: 'q3', type: 'independent', text: 'Кто подписывает отчёт?' },
  ]
  const calls = []
  const empty = { sub_question_id: 'q1', status: 'not_found', findings: [] }
  const finding = { chunk_id: 'a', document_id: 'd', kb_id: 'k', kb_name: 'Инструкции', available: true,
    fragment: 'Главный бухгалтер подписывает отчёт.', document_name: 'Порядок отчётности.pdf', links: { source: '/source' } }
  const other = { sub_question_id: 'q3', status: 'found', findings: [finding] }
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url())
    const json = (data) => route.fulfill({ json: data })
    if (url.pathname === '/api/me') return json({ anonymous: true, theme: 'light', language: 'ru' })
    if (url.pathname === '/api/kbs') return json([{ id: 'k', name: 'Инструкции', is_public: true }])
    if (url.pathname === '/api/search') {
      const body = route.request().postDataJSON()
      calls.push({ body, close: url.searchParams.get('show_close') })
      if (body.block) return json({ blocks: [{ ...empty, status: 'partial', findings: [finding] }], used_kb_ids: ['k'] })
      return json({ search_id: 'a', stream_url: '/api/search/a/events' })
    }
    if (url.pathname.endsWith('/events')) {
      const frames = [['search.framework', { mode: 'decomposed', sub_questions: questions }],
        ['search.block', empty], ['search.block', other], ['search.done', { elapsed_ms: 152, used_kb_ids: ['k'] }]]
      return route.fulfill({ contentType: 'text/event-stream', body: frames.map(([n, d]) =>
        'event: ' + n + '\ndata: ' + JSON.stringify(d) + '\n\n').join('') })
    }
    return route.fulfill({ status: 404, json: {} })
  })
  await page.goto('/search')
  await page.getByRole('textbox', { name: 'Вопрос', exact: true }).fill('Срок и подпись квартального отчёта?')
  await page.getByRole('button', { name: 'Спросить', exact: true }).click()
  const first = page.locator('.rs-block').first()
  await first.getByRole('button', { name: 'Показать близкие результаты' }).click()
  await expect(first).toContainText('Найдено частично')
  const edit = first.getByTitle('Изменить подвопросы блока')
  await edit.click()
  await first.locator('input').last().fill('')
  await expect(first.getByRole('button', { name: 'Отправить' })).toBeDisabled()
  await first.locator('input').last().press('Escape')
  await expect(first).toContainText('За квартал')
  await edit.click()
  await first.locator('input').last().fill('За первый квартал')
  await first.locator('input').last().press('Enter')
  await expect(first).toContainText('За первый квартал')
  await expect(page.locator('.rs-block').last()).toContainText('Кто подписывает отчёт?')
  assert.equal(calls.length, 3)
  assert.deepEqual(calls.slice(1).map((c) => c.body.block.map((q) => q.id)), [['q1','q2'], ['q1','q2']])
  assert.equal(calls[1].close, 'true')
  assert.equal(calls[2].body.stream, false)
  assert.equal(calls[2].body.block[1].text, 'За первый квартал')
  await expect(first).toContainText('Найдено также по подвопросу 2')
  if (process.env.LIBRARIAN_UI_SCREENSHOTS) {
    for (const theme of ['light', 'dark']) {
      await page.evaluate((value) => { document.documentElement.dataset.theme = value }, theme)
      for (const width of [1440, 768, 390]) {
        await page.setViewportSize({ width, height: 900 })
        await page.screenshot({ path: testInfo.outputPath('search-' + theme + '-' + width + '.png') })
      }
    }
  }
})

async function installSearchFixture(page, { showFirst = 3 } = {}) {
  const errors = [],
    requests = []
  page.on('pageerror', (e) => errors.push(e.message))
  const kb = '0192c151-0000-7000-8000-000000000030',
    doc = '0192c151-0000-7000-8000-000000000031',
    sid = '0192c151-0000-7000-8000-000000000032'
  const q = { id: 'q1', type: 'independent', text: 'Когда выйдет отчёт?' },
    rq = { id: 'q2', type: 'refinement', parent: 'q1', text: 'В какие сроки?' }
  const finding = (i) => ({
    document_id: doc,
    kb_id: kb,
    document_name: 'Отчёт_' + i + '.pdf',
    kb_name: 'Отчётность',
    available: true,
    fragment: 'Отчёт публикуют 15 марта.',
    chunk_id: 'chunk-' + i,
    score: 0.04,
    heading_chain: ['Публикация'],
    links: {
      md: '/api/documents/md/' + doc + '/',
      source: '/api/documents/' + doc + '/source',
      anchor: '#chunk-1',
    },
  })
  const block = {
    sub_question_id: 'q1',
    status: 'found',
    findings: [1, 2, 3, 4].map(finding),
  }
  const answer = {
    mode: 'decomposed',
    blocks: [block],
    sub_questions: [q, rq],
    used_kb_ids: [kb],
    elapsed_ms: 235,
  }
  const revis = []
  const representations = { source: true, archive: true }
  const detail = () => ({
    id: sid,
    show_first: showFirst,
    question: revis.at(-1).question,
    kb_mode: 'AUTO',
    kb_ids: [],
    revisions: revis,
    created_at: revis[0].created_at,
    last_run_at: revis.at(-1).created_at,
    revision_count: revis.length,
  })
  await page.route('**/api/**', async (route) => {
    const req = route.request(),
      url = new URL(req.url()),
      p = url.pathname,
      m = req.method()
    requests.push([m, p])
    const json = (data) => route.fulfill({ json: data })
    if (p === '/api/me')
      return json({
        anonymous: false,
        username: 'reader',
        role: 'USER',
        full_name: 'Ирина',
        csrf_token: 'test-token',
        theme: 'light',
        language: 'ru',
      })
    if (p === '/api/kbs')
      return json([
        {
          id: kb,
          name: 'Отчётность',
          description: 'Внутренние отчёты',
          updated_at: '2026-12-01T00:00:00Z',
        },
      ])
    if ((p === '/api/search' || p.endsWith('/question')) && m === 'POST') {
      const body = req.postDataJSON()
      assert.equal(req.headers()['x-csrf-token'], 'test-token')
      revis.push({
        id: 'r' + revis.length,
        created_at: new Date().toISOString(),
        question: body.question,
        answer_snapshot: structuredClone(answer),
        bases_updated: false,
      })
      return json({
        search_id: sid,
        stream_url: '/api/search/' + sid + '/events',
      })
    }
    if (p.endsWith('/events')) {
      const events = [
        ['search.accepted', { search_id: sid }],
        [
          'search.framework',
          {
            mode: 'decomposed',
            sub_questions: answer.sub_questions,
            show_first: showFirst,
          },
        ],
        ['search.block', block],
        ['search.done', { used_kb_ids: [kb], elapsed_ms: 235 }],
      ]
      return route.fulfill({
        contentType: 'text/event-stream',
        body: events
          .map(
            ([evt, data]) =>
              'event: ' + evt + '\ndata: ' + JSON.stringify(data) + '\n\n',
          )
          .join(''),
      })
    }
    if (p === '/api/search/sessions' && m === 'GET')
      return json({
        total: revis.length ? 1 : 0,
        items: revis.length ? [detail()] : [],
      })
    if (p === '/api/search/sessions/resolve' && m === 'POST') {
      const match = revis.findLast((rev) => rev.question === req.postDataJSON().question)
      return match ? json({ session_id: sid, revision_id: match.id }) : route.fulfill({ status: 404, json: {} })
    }
    if (p === '/api/search/sessions/' + sid && m === 'GET')
      return json(detail())
    if (p.endsWith('/retry')) {
      assert.equal(
        req.postDataJSON().sub_questions[0].text,
        'Исправленный подвопрос',
      )
      const updated = { ...block, findings: [finding(5)] }
      revis.at(-1).answer_snapshot.blocks = [updated]
      revis.at(-1).answer_snapshot.sub_questions =
        req.postDataJSON().sub_questions
      return json(updated)
    }
    if (p === '/api/documents/md/' + doc + '/')
      return route.fulfill({
        contentType: 'text/html',
        body: `<!doctype html><title>Отчёт</title><meta name="source-available" content="${representations.source}"><meta name="archive-available" content="${representations.archive}"><h1 id="heading-1">Порядок</h1><p id="chunk-1">Найдено</p><script>parent.postMessage("unsafe-preview", "*")</script>`,
      })
    return route.fulfill({
      status: 404,
      json: { message: 'Unknown endpoint ' + p },
    })
  })
  await page.addInitScript(() =>
    window.addEventListener('message', (e) => {
      if (e.data === 'unsafe-preview') window.badPreview = true
    }),
  )
  return { errors, requests, sid, revis, block, doc, representations, answer }
}

test('рамка поля вопроса отделена от кнопок после фокуса и изменения его высоты', async ({ page }) => {
  await installSearchFixture(page)
  await page.goto('/search')
  const field = page.getByRole('textbox', { name: 'Вопрос', exact: true })
  const ask = page.getByRole('button', { name: 'Спросить', exact: true })
  const bases = page.getByRole('button', { name: /^Базы:/ })
  for (const width of [1440, 776, 390, 320]) {
    await page.setViewportSize({ width, height: 800 })
    for (const height of [80, 192]) {
      await field.evaluate((el, pixels) => { el.style.height = pixels + 'px' }, height)
      await field.focus()
      const focusBottom = await field.evaluate(el =>
        el.getBoundingClientRect().bottom + parseFloat(getComputedStyle(el).outlineOffset)
          + parseFloat(getComputedStyle(el).outlineWidth))
      for (const button of [bases, ask]) {
        const bounds = await button.boundingBox()
        expect(bounds.y - focusBottom, `зазор над кнопкой, ширина ${width}, высота поля ${height}`).toBeGreaterThan(0)
        expect(bounds.x + bounds.width).toBeLessThanOrEqual(width)
      }
    }
  }
  await field.fill('Проверка')
  await bases.click()
  await expect(page.getByRole('group', { name: 'Базы' })).toBeVisible()
  await page.keyboard.press('Escape')
  await ask.click()
  await expect(page.locator('.rs-question h1')).toHaveText('Проверка')
})

test('кнопки просмотра остаются на месте при прокрутке документа и находок', async ({ page }) => {
  const { errors, block, doc } = await installSearchFixture(page, { showFirst: 20 })
  for (let i = 5; i <= 20; i++) {
    block.findings.push({ ...block.findings[0], chunk_id: 'chunk-' + i })
  }
  await page.route('**/api/documents/md/' + doc + '/**', route => route.fulfill({
    contentType: 'text/html',
    body: '<!doctype html><title>Отчёт</title><meta name="archive-available" content="true">' +
      '<h1 id="heading-1">Порядок</h1><p id="chunk-1">Находка</p>' +
      '<p>Следующий абзац отчёта.</p>'.repeat(100),
  }))
  await page.goto('/search')
  const question = page.getByRole('textbox', { name: 'Вопрос', exact: true })
  await question.fill('Проверка просмотра')
  await question.press('Enter')
  const open = page.getByRole('button', { name: 'Просмотр', exact: true }).last()
  await open.scrollIntoViewIfNeeded()
  await open.click()
  expect(await page.locator('.rs-search').evaluate(el => el.scrollTop)).toBeGreaterThan(100)
  const preview = page.locator('.rs-document')
  const close = preview.getByRole('button', {name: 'Закрыть', exact: true})
  const frame = preview.locator('iframe')
  await page.frameLocator('.rs-document iframe').locator('#heading-1').waitFor()
  for (const [width, height] of [[1440, 740], [1199, 640], [390, 650], [740, 360]]) {
    await page.setViewportSize({width, height})
    await expect(close).toBeInViewport()
    const before = await close.boundingBox()
    const work = page.locator('.rs-search')
    if (width >= 1200) {
      await work.evaluate(el => { el.scrollTop = el.scrollHeight })
      expect(await work.evaluate(el => el.scrollTop)).toBeGreaterThan(100)
    } else {
      await expect(work).toBeHidden()
    }
    const scroll = await frame.evaluate(el => {
      const doc = el.contentDocument.scrollingElement
      doc.scrollTop = doc.scrollHeight
      return doc.scrollTop
    })
    expect(scroll).toBeGreaterThan(100)
    expect(await close.boundingBox()).toEqual(before)
    const tools = await preview.locator('.rs-document-controls').boundingBox()
    const content = await frame.boundingBox()
    expect(content.y).toBeGreaterThanOrEqual(tools.y + tools.height - 1)
    expect(content.y + content.height).toBeLessThanOrEqual(height + 1)
    expect(content.height).toBeGreaterThan(75)
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width)
  }
  await close.focus()
  await page.keyboard.press('Enter')
  await expect(preview).toHaveCount(0)
  expect(await page.locator('.rs-search').evaluate(el => el.scrollTop)).toBeGreaterThan(100)
  assert.deepEqual(errors, [])
})

test('длинные вопросы, правка всех уточнений и объём выдачи управляются контрактом', async ({
  page,
}) => {
  const { block, answer, sid, revis } = await installSearchFixture(page, {
    showFirst: 6,
  })
  const long = 'Проверить раздел 📘 '.repeat(150) + 'A&B + %26 #? "слово"'
  // The application trims surrounding whitespace when submitting a question.
  const question = long.trim()
  for (let n = 5; n <= 13; n++)
    block.findings.push({ ...block.findings[0], chunk_id: 'chunk-' + n })
  for (let n = 3; n <= 7; n++)
    answer.sub_questions.push({
      id: 'q' + n,
      type: 'refinement',
      parent: 'q1',
      text: 'Уточнение ' + n,
    })
  await page.goto('/search')
  const field = page.getByRole('textbox', { name: 'Вопрос', exact: true })
  await field.fill(question)
  await expect(field).toHaveValue(question)
  await expect(
    page.getByText('Символов: ' + [...question].length, { exact: true }),
  ).toBeVisible()
  await page.getByRole('button', { name: 'Спросить', exact: true }).click()
  await expect(
    page.getByRole('heading', { name: question, exact: true }),
  ).toBeVisible()
  await expect(page.locator('.rs-finding')).toHaveCount(6)
  await page.getByRole('button', { name: 'Ещё 7', exact: true }).click()
  await expect(page.locator('.rs-finding')).toHaveCount(13)
  assert.equal(revis.at(-1).question, question)
  const shareUrl = page.url()
  assert.equal(new URL(shareUrl).search, '')
  assert.equal(
    JSON.parse(
      decodeURIComponent(new URL(shareUrl).hash.slice('#search='.length)),
    ).q,
    question,
  )
  // Start from another document so this checks an actual HTTP navigation.
  await page.goto('about:blank')
  const navigation = await page.goto(shareUrl)
  assert.equal(navigation.status(), 200)
  assert.equal(new URL(navigation.url()).pathname, '/search')
  assert.equal(new URL(navigation.url()).search, '')
  await expect(page).toHaveURL(new RegExp('session=' + sid))
  await expect(page.locator('.rs-finding')).toHaveCount(6)
  await page.locator('.rs-block-head button').click()
  const inputs = page.locator('.rs-edit input')
  await expect(inputs).toHaveCount(7)
  await inputs.first().fill('Исправленный подвопрос')
  await inputs.last().fill(question)
  const retried = page.waitForRequest((req) => req.url().endsWith('/q1/retry'))
  await page
    .locator('.rs-edit button[type=submit], .rs-edit button.primary')
    .first()
    .click()
  const body = (await retried).postDataJSON()
  assert.equal(body.sub_questions.length, 7)
  assert.equal(body.sub_questions.at(-1).text, question)
})

test('ограничение транспортного размера сохраняет вопрос для правки', async ({
  page,
}) => {
  await installSearchFixture(page)
  await page.route('**/api/search', (route) =>
    route.fulfill({
      status: 413,
      json: {
        code: 'BODY_TOO_LARGE',
        message: 'Слишком большое тело запроса.',
      },
    }),
  )
  await page.goto('/search')
  const field = page.getByRole('textbox', { name: 'Вопрос', exact: true })
  await field.fill('Вопрос пользователя')
  await page.getByRole('button', { name: 'Спросить', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText(
    'Размер запроса превышает допустимый для сервера',
  )
  await expect(field).toHaveValue('Вопрос пользователя')
})

test('поиск и просмотр показывают только доступные представления документа', async ({
  page,
}) => {
  const { block, doc, representations, requests } =
    await installSearchFixture(page)
  block.findings[0].links.md = null
  block.findings[0].links.anchor = null
  block.findings[1].links.source = null
  block.findings[2].links = { md: null, source: null, anchor: null }
  block.findings[2].available = false
  await page.goto('/search')
  await page
    .getByRole('textbox', { name: 'Вопрос', exact: true })
    .fill('Где отчёт?')
  await page.getByRole('button', { name: 'Спросить', exact: true }).click()
  const cards = page.locator('.rs-finding')
  await expect(cards).toHaveCount(3)
  await expect(
    cards.nth(0).getByRole('link', { name: 'Скачать', exact: true }),
  ).toHaveAttribute('href', '/api/documents/' + doc + '/source')
  await expect(
    cards.nth(0).getByRole('button', { name: 'Просмотр' }),
  ).toHaveCount(0)
  await expect(cards.nth(1).getByRole('link')).toHaveCount(0)
  await expect(
    cards.nth(2).getByText('Документ больше недоступен'),
  ).toBeVisible()
  await expect(cards.nth(2).getByRole('button', { name: 'Просмотр' })).toHaveCount(0)
  await expect(cards.nth(2).getByRole('link')).toHaveCount(0)
  await expect(cards.nth(2).getByRole('button', { name: 'Отчётность' })).toBeVisible()
  representations.source = false
  await cards.nth(1).getByRole('button', { name: 'Просмотр' }).click()
  const viewer = page.locator('.rs-document')
  await expect(
    viewer.getByRole('link', { name: 'Скачать md.zip' }),
  ).toBeVisible()
  await expect(
    viewer.getByRole('link', { name: 'Скачать исходный файл' }),
  ).toHaveCount(0)
  const link = await viewer
    .getByRole('link', { name: 'В отдельной вкладке' })
    .getAttribute('href')
  await page.goto(link)
  await expect(
    viewer.getByRole('link', { name: 'Скачать md.zip' }),
  ).toBeVisible()
  await expect(
    viewer.getByRole('link', { name: 'Скачать исходный файл' }),
  ).toHaveCount(0)
  representations.source = true
  representations.archive = false
  await page.reload()
  await expect(
    viewer.getByRole('link', { name: 'Скачать исходный файл' }),
  ).toBeVisible()
  await expect(
    viewer.getByRole('link', { name: 'Скачать md.zip' }),
  ).toHaveCount(0)
  assert.equal(
    requests.some(([, path]) => path.endsWith('/source')),
    false,
  )
})

async function tabTo(page, control) {
  await expect(control).toBeVisible()
  for (let step = 0; step < 55; step++) {
    if (await control.evaluate((element) => document.activeElement === element))
      return
    await page.keyboard.press('Tab')
  }
  await expect(control).toBeFocused()
}

test('с клавиатуры можно задать вопрос и открыть найденный фрагмент', async ({
  page,
}) => {
  await installSearchFixture(page)
  await page.goto('/search')
  const question = page.getByRole('textbox', { name: 'Вопрос', exact: true })
  await tabTo(page, question)
  await page.keyboard.insertText('Когда выйдет отчёт?')
  await page.keyboard.press('Enter')
  await expect(page.locator('.rs-finding').first()).toBeVisible()
  const open = page
    .getByRole('button', { name: 'Просмотр', exact: true })
    .first()
  await tabTo(page, open)
  await page.keyboard.press('Enter')
  await expect(
    page.frameLocator('.rs-document iframe').locator('#chunk-1'),
  ).toBeVisible()
})

test('поиск, просмотр находок, правка блока и снимок истории', async ({
  page,
}) => {
  const { errors, requests, sid, revis } = await installSearchFixture(page)
  await page.goto('/search')
  await page
    .getByRole('textbox', { name: 'Вопрос', exact: true })
    .fill('Первый вопрос')
  await page
    .getByRole('textbox', { name: 'Вопрос', exact: true })
    .press('Enter')
  await page.getByText('Поиск завершён за', { exact: false }).waitFor()
  assert.equal(await page.locator('.rs-finding').count(), 3)
  await page.getByRole('button', { name: 'Ещё 1', exact: true }).click()
  assert.equal(await page.locator('.rs-finding').count(), 4)
  await page
    .getByRole('button', { name: 'Просмотр', exact: true })
    .first()
    .click()
  await page.frameLocator('.rs-document iframe').locator('#chunk-1').waitFor()
  assert.equal(await page.locator('.rs-document select option').count(), 2)
  assert.ok(!(await page.evaluate(() => window.badPreview)))
  await page.setViewportSize({ width: 700, height: 800 })
  assert.ok(!(await page.locator('.rs-search').isVisible()))
  await page
    .locator('.rs-document')
    .getByRole('button', { name: 'Закрыть', exact: true })
    .click()
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.locator('.rs-block-head button').click()
  await page.locator('.rs-edit input').first().fill('Исправленный подвопрос')
  await page.locator('.rs-edit input').first().press('Enter')
  await page.getByText('Отчёт_5.pdf', { exact: true }).waitFor()
  await page.locator('.rs-question button').first().click()
  await page
    .getByRole('textbox', { name: 'Вопрос', exact: true })
    .fill('Второй вопрос')
  await page.getByRole('button', { name: 'Отправить', exact: true }).click()
  await page.getByText('2 из 2', { exact: true }).waitFor()
  await page.getByRole('button', { name: 'Предыдущая редакция' }).click()
  await page
    .getByRole('heading', { name: 'Первый вопрос', exact: true })
    .waitFor()
  revis[0].answer_snapshot.blocks[0].findings[0].available = false
  await page.goto('/search?session=' + sid)
  await page.getByText('2 из 2', { exact: true }).waitFor()
  const before = requests.filter(
    ([m, path]) => m === 'POST' && path === '/api/search',
  ).length
  await page.getByRole('button', { name: 'Предыдущая редакция' }).click()
  await page.getByText('Документ больше недоступен', { exact: true }).waitFor()
  assert.equal(await page.locator('.rs-unavailable button').count(), 0)
  await page.goto('/?q=' + encodeURIComponent('Первый вопрос'))
  await expect(page.locator('.rs-question h1')).toHaveText('Первый вопрос')
  await expect(page.locator('.rs-question nav')).toContainText('1 из 2')
  await expect(page).toHaveURL(/revision=r0/)
  assert.equal(
    requests.filter(([m, path]) => m === 'POST' && path === '/api/search')
      .length,
    before,
  )
  assert.deepEqual(errors, [])
})
