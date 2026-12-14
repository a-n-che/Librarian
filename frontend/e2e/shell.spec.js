import { test, expect } from '@playwright/test'

const account = {
  anonymous: false,
  role: 'ADMIN',
  username: 'root',
  full_name: 'Первый администратор',
  csrf_token: 'test-csrf',
}
const components = [
  'db',
  'qdrant',
  'opensearch',
  'llm',
  'embedding',
  'entry',
].map((name) => ({ name, state: 'ok' }))

test('первичная настройка, профиль, подтверждение пароля при показе ключа и выход', async ({
  page,
}) => {
  const login = 'пользователь'.repeat(12)
  const fullName = 'Первый администратор '.repeat(12).trim()
  const firstPassword = 'я'
  const nextPassword = 'Вход 🔑 '.repeat(260)
  let created = false,
    loggedIn = false,
    settingsOpened = false
  await page.route('**/api/**', async (route) => {
    const req = route.request(),
      path = new URL(req.url()).pathname
    if (path === '/api/me')
      return route.fulfill({
        json: loggedIn ? account : { anonymous: true },
        headers: {
          'X-Librarian-Setup': created ? 'complete' : 'required',
          'X-Librarian-State': created ? 'ready' : 'setup_required',
        },
      })
    if (path === '/api/auth/setup') {
      expect(req.postDataJSON()).toMatchObject({
        username: login,
        full_name: fullName,
        token: 'setup-demo-token',
        password: firstPassword,
      })
      created = loggedIn = true
      return route.fulfill({ json: account })
    }
    if (path === '/api/system/state')
      return route.fulfill({
        json: {
          server_state: 'ready',
          components,
          checked_at: new Date().toISOString(),
          disk: {},
          queue: {},
          metrics_today: {},
        },
      })
    if (path === '/api/me/key/reveal') {
      expect(req.postDataJSON().password).toBe(nextPassword)
      expect(req.headers()['x-csrf-token']).toBe(account.csrf_token)
      return route.fulfill({ json: { value: 'lbk-test-example' } })
    }
    if (path === '/api/me/password') {
      expect(req.postDataJSON()).toEqual({ current_password: firstPassword, new_password: nextPassword })
      return route.fulfill({ json: {} })
    }
    if (path === '/api/auth/logout') {
      loggedIn = false
      return route.fulfill({ json: {} })
    }
    if (path === '/api/admin/settings') {
      settingsOpened = true
      return route.fulfill({ json: { values: {}, defaults: {} } })
    }
    if (path.endsWith('folders') || path.endsWith('sessions'))
      return route.fulfill({ json: { items: [], total: 0 } })
    return route.fulfill({ json: [] })
  })
  await page.goto('/')
  await expect(page).toHaveURL(/\/setup$/)
  await page.getByLabel('Одноразовый токен').fill('setup-demo-token')
  await page.getByRole('button', { name: 'Далее' }).click()
  await page.getByLabel('Имя пользователя').fill(login)
  await page.getByLabel('Полное имя').fill(fullName)
  await page.getByLabel('Пароль', { exact: true }).fill(firstPassword)
  await page.getByLabel('Повторите пароль').fill(firstPassword)
  await page.getByRole('button', { name: 'Создать администратора' }).click()
  await expect(page).toHaveURL(/\/admin\/settings/)
  await expect.poll(() => settingsOpened).toBe(true)
  await page.getByRole('button', { name: 'Меню пользователя' }).first().click()
  await page.getByRole('menuitem', { name: 'Профиль' }).click()
  await page.getByRole('radio', { name: 'Тёмная' }).check()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await page.getByRole('button', { name: 'Сменить пароль' }).click()
  await page.getByLabel('Текущий пароль').fill(firstPassword)
  await page.getByLabel('Новый пароль', { exact: true }).fill(nextPassword)
  await page.getByLabel('Повторите пароль').fill(nextPassword)
  await page.getByRole('button', { name: 'Сменить пароль' }).click()
  await page.getByRole('button', { name: 'Показать', exact: true }).click()
  await page.getByLabel('Текущий пароль').fill(nextPassword)
  await page.getByRole('button', { name: 'Подтвердить' }).click()
  await expect(page.getByRole('textbox', { name: 'Ключ API' })).toHaveValue(
    'lbk-test-example',
  )
  await page.getByRole('dialog').getByRole('combobox').selectOption('en')
  await expect(page.getByRole('dialog', { name: 'Profile' })).toBeVisible()
  await page.getByRole('button', { name: 'Close', exact: true }).click()
  await page.getByRole('button', { name: 'User menu' }).first().click()
  await page.getByRole('menuitem', { name: 'Sign out' }).click()
  await expect(page).toHaveURL(/\/search$/)
  await expect(page.getByRole('navigation', { name: 'Разделы' })).toHaveCount(0)
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')
})
test('потеря соединения не открывает форму входа', async ({ page }) => {
  await page.route('**/api/me', (r) =>
    r.fulfill({
      status: 503,
      json: { code: 'UNAVAILABLE', message: 'Connection lost' },
    }),
  )
  await page.goto('/login')
  await expect(
    page.getByRole('heading', { name: 'Сервис временно недоступен' }),
  ).toBeVisible()
  await expect(page.locator('form')).toHaveCount(0)
})

for (const forced of [false, true]) {
  test(`недоступная метабаза скрывает открытый диалог ${forced ? 'обязательной смены пароля' : 'входа'} до восстановления`, async ({
    page,
  }) => {
    let down = false
    await page.route('**/api/**', (route) => {
      const path = new URL(route.request().url()).pathname
      if (path === '/api/me') {
        if (down)
          return route.fulfill({
            status: 503,
            json: { code: 'DB_UNAVAILABLE', message: 'Unavailable' },
          })
        return route.fulfill({
          json: forced
            ? { ...account, must_change_password: true }
            : { anonymous: true },
          headers: {
            'X-Librarian-State': 'ready',
            'X-Librarian-Setup': 'complete',
          },
        })
      }
      return route.fulfill({ json: [] })
    })
    await page.goto('/search')
    if (!forced)
      await page
        .getByRole('banner')
        .getByRole('button', { name: 'Войти' })
        .click()
    const dialog = page.getByRole('dialog', {
      name: forced ? 'Профиль' : 'Войти',
    })
    await expect(dialog).toBeVisible()
    down = true
    await page.evaluate(() =>
      document.dispatchEvent(new Event('visibilitychange')),
    )
    await expect(
      page.getByRole('heading', { name: 'Сервис временно недоступен' }),
    ).toBeVisible()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(page.locator('input[type=password]')).toHaveCount(0)
    down = false
    await page.getByRole('button', { name: 'Проверить повторно' }).click()
    await expect(dialog).toBeVisible()
  })
}

for (const engine of ['qdrant', 'opensearch']) {
  test(`отключённый канал ${engine} не блокирует завершение настройки`, async ({
    page,
  }) => {
    let stage = 'enabled'
    await page.route('**/api/**', (route) => {
      const path = new URL(route.request().url()).pathname
      if (path === '/api/me')
        return route.fulfill({
          json: account,
          headers: {
            'X-Librarian-Setup': 'complete',
            'X-Librarian-State': 'setup_required',
          },
        })
      if (path === '/api/system/state') {
        const rows = components
          .filter((c) => c.name !== engine || stage !== 'missing')
          .map((c) =>
            c.name === engine
              ? { ...c, state: 'down', enabled: stage !== 'disabled' }
              : c,
          )
        return route.fulfill({
          json: {
            server_state: stage === 'enabled' ? 'setup_required' : 'limited',
            components: rows,
            checked_at: new Date().toISOString(),
            queue: {},
            disk: {},
            metrics_today: {},
          },
        })
      }
      if (path === '/api/admin/settings')
        return route.fulfill({ json: { values: {}, defaults: {} } })
      return route.fulfill({
        json:
          path.endsWith('folders') || path.endsWith('sessions')
            ? { items: [], total: 0 }
            : [],
      })
    })
    await page.goto('/admin/settings')
    const checklist = page.locator('.setup-checklist')
    const finish = checklist.getByRole('button', {
      name: 'Завершить настройку',
    })
    const retry = checklist.getByRole('button', { name: 'Проверить повторно' })
    await expect(finish).toBeDisabled()
    await expect(checklist.getByText('Хранилища').locator('..')).toContainText(
      'Обязательно',
    )
    stage = 'missing'
    await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/api/system/state')),
      retry.click(),
    ])
    await expect(finish).toBeDisabled()
    stage = 'disabled'
    await retry.click()
    await expect(finish).toBeEnabled()
    await expect(
      checklist.getByText('Хранилища').locator('..'),
    ).not.toContainText('Обязательно')
    await finish.click()
    await expect(page).toHaveURL(/\/search$/)
  })
}
