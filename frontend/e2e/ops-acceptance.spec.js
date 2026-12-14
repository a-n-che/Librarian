import { expect, test } from "@playwright/test";

test.use({ timezoneId: "Asia/Krasnoyarsk" });

async function installApi(page, journal) {
  const state = {
    server_state: "ready",
    checked_at: "2026-12-01T12:00:00Z",
    components: [{ name: "app", state: "ok", version: "test-build" }],
  };
  await page.route("**/api/**", (route) => {
    const url = new URL(route.request().url());
    switch (url.pathname) {
      case "/api/me":
        return route.fulfill({
          json: {
            anonymous: false,
            role: "ADMIN",
            username: "admin",
            full_name: "Администратор",
            csrf_token: "csrf",
            language: "ru",
          },
        });
      case "/api/system/state":
        return route.fulfill({ json: state });
      case "/api/admin/kbs":
      case "/api/admin/users":
      case "/api/kbs":
        return route.fulfill({ json: [] });
      default:
        return journal(route, url);
    }
  });
  return state;
}

test("Мониторинг отображает частичный ответ, обновляет показания вручную и раз в минуту", async ({
  page,
}) => {
  await page.clock.install();
  const state = await installApi(page, (route) => route.abort());
  await page.goto("/admin/monitoring");
  const table = page.getByRole("table", { name: "Состояние компонентов" });
  await expect(table.getByRole("row", { name: /Приложение/ })).toContainText(
    "test-build",
  );
  await expect(table.getByRole("row", { name: /PostgreSQL/ })).toContainText(
    "—",
  );
  await expect(
    page.getByText("Автообновление раз в минуту", { exact: false }),
  ).toBeVisible();
  state.disk = { usage_percent: 64, results_bytes: 2 * 1048576 };
  state.components.push({ name: "opensearch", state: "down", enabled: false });
  await page.getByRole("button", { name: "Обновить", exact: true }).click();
  const disk = page
    .locator(".admin-metrics > div")
    .filter({ hasText: "Занято на томе результатов" });
  await expect(disk).toContainText(/64\s?%/);
  await expect(page.getByText("2 МиБ", { exact: true })).toBeVisible();
  await expect(table.getByRole("row", { name: /OpenSearch/ })).toContainText(
    "Отключён в настройках",
  );
  state.disk.usage_percent = 65;
  await page.clock.fastForward(60_000);
  await expect(disk).toContainText(/65\s?%/);
});

test("Даты и пользователь для журнала аудита совпадают с параметрами его CSV", async ({
  page,
}) => {
  let listed;
  await installApi(page, (route, url) => {
    if (url.pathname === "/api/admin/audit") {
      listed = Object.fromEntries(url.searchParams);
      return route.fulfill({ json: { total: 0, items: [] } });
    }
    return route.abort();
  });
  await page.route("**/api/admin/users", (route) =>
    route.fulfill({
      json: [{ id: "admin-id", username: "admin", full_name: "Администратор" }],
    }),
  );
  await page.goto("/admin/audit");
  await page
    .getByLabel("Пользователь", { exact: true })
    .selectOption("admin-id");
  await page.getByLabel("С даты", { exact: true }).fill("2026-12-01");
  await page.getByLabel("По дату", { exact: true }).fill("2026-12-02");
  await page.getByLabel("Действие", { exact: true }).selectOption("login");
  await page.getByRole("button", { name: "Применить" }).click();
  const expected = {
    actor_id: "admin-id",
    action: "login",
    from: "2026-12-01",
    to: "2026-12-02",
    timezone: "Asia/Krasnoyarsk",
  };
  await expect.poll(() => listed).toMatchObject(expected);
  const link = page.getByRole("link", { name: "Скачать CSV" });
  await expect(link).toHaveAttribute("download", "audit.csv");
  const target = new URL(await link.getAttribute("href"), page.url());
  expect(target.pathname).toBe("/api/admin/audit/export.csv");
  expect(Object.fromEntries(target.searchParams)).toEqual(expected);
});

test("Переобработка обновляет отфильтрованный журнал и возвращает на заполненную страницу", async ({
  page,
}) => {
  let retried = false;
  await installApi(page, (route, url) => {
    if (url.pathname === "/api/admin/documents/last-doc/reprocess") {
      expect(route.request().method()).toBe("POST");
      expect(route.request().headers()["x-csrf-token"]).toBe("csrf");
      retried = true;
      return route.fulfill({ body: "" });
    }
    if (url.pathname === "/api/admin/pipeline-errors") {
      const remaining = Array.from({ length: 50 }, (_, i) => ({
        id: String(i),
        status: "NEW",
        document_id: null,
        file_path: i + ".pdf",
        stage: "CONVERT",
        tool: "docling",
        error_code: "FAILED",
      }));
      if (!retried || url.searchParams.get("status") !== "NEW")
        remaining.push({
          id: "last",
          document_id: "last-doc",
          file_path: "end.pdf",
          stage: "CONVERT",
          status: retried ? "QUEUED_RETRY" : "NEW",
          tool: "docling",
          error_code: "FAILED",
        });
      const off = Number(url.searchParams.get("offset"));
      return route.fulfill({
        json: {
          total: remaining.length,
          items: remaining.slice(off, off + 50),
        },
      });
    }
    return route.abort();
  });
  await page.goto("/admin/errors");
  await page.getByLabel("Состояние", { exact: true }).selectOption("NEW");
  await page.getByRole("button", { name: "Применить" }).click();
  await page.getByRole("button", { name: "Далее" }).click();
  await page.getByRole("button", { name: "Переобработать" }).click();
  await expect(page.getByText("Задание поставлено в очередь")).toBeVisible();
  await expect(
    page.getByRole("cell").filter({ hasText: /^0\.pdf/ }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Переобработать" }),
  ).toHaveCount(0);
});
