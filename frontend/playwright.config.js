import { defineConfig } from '@playwright/test'

const baseURL = 'http://127.0.0.1:4189'
export default defineConfig({
  testDir: './e2e',
  use: {
    baseURL,
    locale: 'ru-RU',
    viewport: { width: 1366, height: 900 },
    launchOptions: { executablePath: process.env.BROWSER_EXE || undefined },
  },
  globalSetup: './e2e/start-server.js',
})
