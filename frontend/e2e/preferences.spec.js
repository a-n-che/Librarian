import { expect, test } from '@playwright/test'
import fs from 'node:fs'

const schema = JSON.parse(
  fs.readFileSync(
    new URL('../../app/schemas/settings.schema.json', import.meta.url),
  ),
)
async function fixture(context) {
  const values = Object.fromEntries(
    Object.entries(schema.properties).map(([key, field]) => [
      key,
      field.default,
    ]),
  )
  const writes = []
  const account = {
    anonymous: false,
    username: 'librarian',
    full_name: 'Тест',
    role: 'ADMIN',
    csrf_token: 'test-token',
  }
  let guest = false
  await context.route('**/api/**', async (route) => {
    const req = route.request(),
      url = new URL(req.url()),
      path = url.pathname
    if (path === '/api/me')
      return route.fulfill({
        json: {
          ...(guest ? { anonymous: true } : account),
          theme: values['ui.default_theme'],
          language: values['ui.default_language'],
        },
        headers: {
          'X-Librarian-Setup': 'complete',
          'X-Librarian-State': 'ready',
          'X-Librarian-Locales': values['ui.enabled_locales'].join(','),
          'X-Librarian-Language-From-Browser': String(
            values['ui.language_from_browser'],
          ),
        },
      })
    if (path === '/api/system/state')
      return route.fulfill({
        json: {
          server_state: 'ready',
          checked_at: new Date().toISOString(),
          components: [],
          queue: {},
          disk: {},
          metrics_today: {},
        },
      })
    if (path === '/api/admin/settings') {
      if (req.method() === 'PATCH') {
        expect(req.headers()['x-csrf-token']).toBe(account.csrf_token)
        const patch = req.postDataJSON()
        Object.assign(values, patch)
        writes.push(patch)
      }
      return route.fulfill({ json: values })
    }
    if (path === '/api/kbs' || path === '/api/admin/kbs')
      return route.fulfill({ json: [] })
    if (path.includes('/api/documents/md/'))
      return route.fulfill({
        contentType: 'text/html',
        body:
          '<!DOCTYPE html><html data-theme="' +
          (url.searchParams.get('theme') === 'dark' ? 'dark' : 'light') +
          '"><title>Документ</title><h1 id="heading-1">Содержание</h1><p id="chunk-1">Фрагмент</p></html>',
      })
    return route.fulfill({ json: { items: [], total: 0, folders: [] } })
  })
  return {
    writes,
    values,
    guest: () => {
      guest = true
    },
  }
}
async function openProfile(page, menuName, profileName) {
  await page
    .getByRole('button', { name: menuName, exact: true })
    .first()
    .click()
  await page.getByRole('menuitem', { name: profileName, exact: true }).click()
  return page.getByRole('dialog')
}
async function expectPalette(page, theme) {
  await expect(page.locator('html')).toHaveAttribute('data-theme', theme)
  await expect(page.locator('.shell-header')).toHaveCSS(
    'background-color',
    theme === 'dark' ? 'rgb(18, 18, 18)' : 'rgb(245, 245, 245)',
  )
}

test('общие настройки немедленно меняют язык и палитру открытого кабинета; гости сохраняют выбор браузера', async ({
  page,
  context,
}) => {
  const { writes, guest } = await fixture(context)
  let navigations = 0
  page.on('request', (r) => {
    if (r.isNavigationRequest() && r.frame() === page.mainFrame()) navigations++
  })
  await page.goto('/admin/settings/interface')
  await page.getByLabel('Язык по умолчанию').selectOption('en')
  await page.getByLabel('Тема по умолчанию').selectOption('dark')
  await page.getByRole('button', { name: 'Сохранить', exact: true }).click()
  await expect(
    page.getByRole('heading', { name: 'Interface', exact: true }),
  ).toBeVisible()
  await expect(page.getByRole('status')).toContainText('Changes saved')
  await expect(
    page.getByRole('link', { name: 'Librarian', exact: true }),
  ).toBeVisible()
  await expectPalette(page, 'dark')
  expect(writes).toEqual([
    { 'ui.default_language': 'en', 'ui.default_theme': 'dark' },
  ])
  expect(navigations).toBe(1)
  const guestPage = await context.newPage()
  guest()
  await guestPage.goto('/search')
  await expect(
    guestPage.getByRole('banner').getByRole('button', { name: 'Войти' }),
  ).toBeVisible()
  await expectPalette(guestPage, 'dark')
})

test('личный выбор переживает опрос сервера и обновляет кабинет и просмотр документа в соседней вкладке', async ({
  page,
  context,
}) => {
  const { values } = await fixture(context)
  await page.goto('/admin/settings/interface')
  const viewer = await context.newPage()
  await viewer.goto('/documents/test')
  const doc = viewer.frameLocator('.rs-document iframe').locator('html')
  await expect(doc).toHaveAttribute('data-theme', 'light')
  const dialog = await openProfile(page, 'Меню пользователя', 'Профиль')
  await dialog.getByRole('radio', { name: 'Тёмная' }).check()
  await dialog.getByRole('combobox').selectOption('en')
  await expect(dialog.getByRole('heading', { name: 'Profile' })).toBeVisible()
  await expect(page.locator('.admin-heading h1')).toHaveText('Interface')
  await expect(doc).toHaveAttribute('data-theme', 'dark')
  await expect(
    viewer.getByRole('region', { name: 'Document preview' }),
  ).toBeVisible()
  await page.evaluate(() =>
    document.dispatchEvent(new Event('visibilitychange')),
  )
  await expectPalette(page, 'dark')
  await expect(dialog.getByRole('combobox')).toHaveValue('en')
  expect(values['ui.default_language']).toBe('ru')

  await page.reload()
  await expect(
    page.getByRole('heading', { name: 'Interface', exact: true }),
  ).toBeVisible()
  await expectPalette(page, 'dark')
  await page
    .getByRole('group', { name: 'Enabled languages' })
    .getByRole('checkbox', { name: 'English' })
    .uncheck()
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(
    page.getByRole('heading', { name: 'Интерфейс', exact: true }),
  ).toBeVisible()
  await expect(
    viewer.getByRole('region', { name: 'Просмотр документа' }),
  ).toBeVisible()
  const profile = await openProfile(page, 'Меню пользователя', 'Профиль')
  await expect(profile.getByRole('combobox').locator('option')).toHaveCount(1)
  await profile
    .getByRole('button', { name: 'Использовать общие настройки темы и языка' })
    .click()
  await expectPalette(page, 'light')
  await expect(doc).toHaveAttribute('data-theme', 'light')
})
