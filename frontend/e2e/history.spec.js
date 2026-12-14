import { expect, test } from '@playwright/test'

async function historyFixture(page) {
  const now = new Date()
  const yesterday = new Date(now)
  yesterday.setDate(yesterday.getDate() - 1)
  const rows = Array.from({ length: 54 }, (_, i) => ({
    id: 's' + i,
    question: (i === 0 ? 'Последняя редакция ' : 'Вопрос ') + i,
    created_at: (i === 1 ? yesterday : now).toISOString(),
    last_run_at: now.toISOString(),
    revision_count: i === 0 ? 2 : 1,
  }))
  let complete
  const initialLoad = new Promise((resolve) => {
    complete = resolve
  })
  const searches = [],
    pages = []
  let failNextPage = true
  await page.route('**/api/**', async (route) => {
    const req = route.request(),
      url = new URL(req.url())
    const json = (data) => route.fulfill({ json: data })
    if (url.pathname === '/api/me')
      return json({
        username: 'reader',
        anonymous: false,
        role: 'USER',
        full_name: 'Читатель',
        csrf_token: 'test',
      })
    if (url.pathname === '/api/kbs') return json([])
    if (url.pathname === '/api/search/sessions') {
      if (req.method() === 'DELETE') {
        rows.length = 0
        return json({})
      }
      await initialLoad
      const offset = Number(url.searchParams.get('offset'))
      const q = url.searchParams.get('q')
      pages.push({ offset, q })
      if (offset && failNextPage) {
        failNextPage = false
        return route.fulfill({
          status: 503,
          json: { message: 'Сбой подключения' },
        })
      }
      const filtered = rows.filter((row) => row.question.includes(q))
      return json({
        items: filtered.slice(
          offset,
          offset + Number(url.searchParams.get('limit')),
        ),
        total: filtered.length,
      })
    }
    if (url.pathname.startsWith('/api/search/sessions/')) {
      const id = url.pathname.split('/').at(-1)
      const index = rows.findIndex((row) => row.id === id)
      if (req.method() === 'DELETE') {
        rows.splice(index, 1)
        return json({})
      }
      const row = rows[index]
      const revisions = Array.from({ length: row.revision_count }, (_, i) => ({
        id: 'r' + i,
        question:
          i === row.revision_count - 1 ? row.question : 'Первоначальный вопрос',
        created_at: row.created_at,
        answer_snapshot: {
          mode: 'as_is',
          used_kb_ids: [],
          blocks: [],
          sub_questions: [],
        },
      }))
      return json({ ...row, kb_mode: 'AUTO', kb_ids: [], revisions })
    }
    if (url.pathname === '/api/search') searches.push(req.method())
    return route.fulfill({ status: 404, json: {} })
  })
  return { complete, rows, searches, pages }
}

test('группы истории, снимок редакций и повтор неудачной страницы', async ({
  page,
}) => {
  const fixture = await historyFixture(page)
  await page.goto('/search')
  const list = page.getByRole('region', { name: 'История поиска' })
  await expect(list.getByRole('status', { name: 'Загрузка…' })).toBeVisible()
  fixture.complete()
  await expect(list.getByRole('heading', { name: 'Сегодня' })).toBeVisible()
  await expect(list.getByRole('heading', { name: 'Вчера' })).toHaveCount(1)
  const latest = list
    .locator('.rs-history-select')
    .filter({ hasText: 'Последняя редакция 0' })
  const positions = await latest.evaluate((button) => ({
    time: button.querySelector('time').getBoundingClientRect().right,
    question: button.querySelector('span').getBoundingClientRect().left,
  }))
  expect(positions.time).toBeLessThan(positions.question)
  await latest.click()
  await expect(latest).toHaveAttribute('aria-current', 'true')
  await expect(
    page.getByRole('heading', { name: 'Последняя редакция 0' }),
  ).toBeVisible()
  await page.getByRole('button', { name: 'Предыдущая редакция' }).click()
  await expect(
    page.getByRole('heading', { name: 'Первоначальный вопрос' }),
  ).toBeVisible()
  expect(fixture.searches).toEqual([])
  await list.getByRole('button', { name: 'Загрузить ещё' }).click()
  await expect(list.getByRole('alert')).toContainText('Не удалось загрузить')
  await list.getByRole('button', { name: 'Повторить' }).click()
  await expect(list.locator('.rs-history-select')).toHaveCount(54)
  expect(fixture.pages.slice(-2).map((p) => p.offset)).toEqual([50, 50])
  await expect(list.getByRole('searchbox')).toBeInViewport()
})

test('фильтрация и подтверждение удаления в отдельной истории', async ({
  page,
}) => {
  const fixture = await historyFixture(page)
  fixture.complete()
  await page.goto('/history')
  const list = page.getByRole('region', { name: 'История поиска' })
  const search = list.getByRole('searchbox')
  await search.fill('не встречается')
  await expect(list.locator('.rs-history-select')).toHaveCount(0)
  await search.fill('Последняя')
  await expect(list.locator('.rs-history-select')).toHaveCount(1)
  await list
    .getByRole('button', { name: 'Удалить — Последняя редакция 0' })
    .click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText('Последняя редакция 0')
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  expect(fixture.rows).toHaveLength(54)
  await list
    .getByRole('button', { name: 'Удалить — Последняя редакция 0' })
    .click()
  await dialog.getByRole('button', { name: 'Удалить', exact: true }).click()
  await expect(list.locator('.rs-history-select')).toHaveCount(0)
  await search.fill('')
  await list.getByRole('button', { name: 'Очистить историю' }).click()
  await expect(dialog).toContainText('Удалить все записи истории?')
  await dialog.getByRole('button', { name: 'Удалить', exact: true }).click()
  await expect(list.getByText('Здесь появятся ваши вопросы')).toBeVisible()
  await expect(page).toHaveURL(/\/history$/)
  expect(fixture.rows).toHaveLength(0)
})

test('на узком экране «Новый вопрос» закрывает историю на прежнем адресе', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const fixture = await historyFixture(page)
  fixture.complete()
  await page.goto('/search')
  const toggle = page.locator('button[aria-controls="workspace-list"]')
  await toggle.click()
  const list = page.getByRole('region', { name: 'История поиска' })
  await expect(list).toBeVisible()
  await list.getByRole('button', { name: 'Новый вопрос' }).click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await expect(
    page.getByRole('textbox', { name: 'Вопрос', exact: true }),
  ).toBeFocused()
})
