import assert from "node:assert/strict";
import fs from "node:fs";
import { expect, test } from "@playwright/test";

async function setup(page) {
  const errors = [],
    writes = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("dialog", (d) => d.accept());
  const stamp = "2026-12-02T12:00:00Z";
  const users = [
    {
      id: "a",
      username: "admin",
      full_name: "Администратор теста",
      is_active: true,
      role: "ADMIN",
      kb_ids: [],
    },
    {
      id: "b",
      username: "reader",
      full_name: "Читатель",
      is_active: true,
      role: "USER",
      kb_ids: [],
    },
  ];
  const kb = {
    id: "kb1",
    name: "Архив",
    description: "Архив документов",
    source_kind: "SUBFOLDER",
    source_path: "Архив",
    status: "READY",
    is_public: false,
    indexing_settings: {},
    statistics: { documents: 1, chunks: 2 },
    permitted_user_ids: [],
  };
  const kbs = [kb];
  const cfg = Object.fromEntries(
    Object.entries(
      JSON.parse(
        fs.readFileSync(
          new URL("../../app/schemas/settings.schema.json", import.meta.url),
        ),
      ).properties,
    ).map(([k, r]) => [k, r.default]),
  );
  cfg["models.llm.url"] = "https://llm.example/v1";
  const catalogue = { jobs: [], installed: [] };
  const state = {
    server_state: "ready",
    checked_at: stamp,
    components: ["app", "queue", "workers_index", "workers_convert"].map(
      (name) => ({ name, state: "ok", latency_ms: 4 }),
    ),
    queue: { active: 1, depth: 3 },
    disk: { results_bytes: 300 },
    metrics_today: { searches: 12, errors_today: 0 },
  };
  const availability = { database: true, check: true };
  await page.context().route("**/api/**", async (route) => {
    const req = route.request(),
      url = new URL(req.url()),
      p = url.pathname,
      method = req.method();
    const json = (body, headers = {}) => route.fulfill({ json: body, headers });
    let body;
    if (method !== "GET") {
      assert.equal(req.headers()["x-csrf-token"], "token");
      body = req.postData() ? req.postDataJSON() : null;
      writes.push([method, p, body]);
    }
    if (
      (!availability.database &&
        ["/api/me", "/api/system/state"].includes(p)) ||
      (!availability.check && p === "/api/system/state")
    )
      return route.fulfill({
        status: 503,
        json: { code: "UNAVAILABLE", message: "Тестовая проверка недоступна" },
      });
    if (p === "/api/me")
      return json({
        anonymous: false,
        role: "ADMIN",
        username: "admin",
        full_name: "Администратор теста",
        csrf_token: "token",
        language: "ru",
      });
    if (p === "/api/system/state") return json(state);
    if (p === "/api/kbs" || (p === "/api/admin/kbs" && method === "GET"))
      return json(kbs);
    if (p === "/api/admin/kbs" && method === "POST") {
      const item = { ...kb, ...body, id: "kb2" };
      kbs.push(item);
      return json(item);
    }
    if (p === "/api/admin/users" && method === "POST") {
      const { username, full_name, role, must_change_password, is_service } =
        body;
      const created = {
        id: "c",
        username,
        full_name,
        role,
        must_change_password,
        is_service,
        is_active: true,
        kb_ids: [],
      };
      users.push(created);
      return json(created);
    }
    if (p === "/api/admin/users") return json(users);
    if (p === "/api/admin/users/c") {
      const u = users.find((item) => item.id === "c");
      if (method === "PATCH") Object.assign(u, body);
      return json(u, u.key_prefix ? { "X-API-Key-Id": "k3" } : {});
    }
    if (p === "/api/admin/users/c/keys") {
      users.find((item) => item.id === "c").key_prefix = "lbk-preview";
      return json({ id: "k3", prefix: "lbk-preview" });
    }
    if (p === "/api/admin/users/c/key")
      return json({ value: "test-key-for-ui" });
    if (p === "/api/admin/keys/k3" && method === "DELETE") {
      users.find((item) => item.id === "c").key_prefix = null;
      return json({});
    }
    if (p === "/api/admin/users/b")
      return json(users[1], { "X-API-Key-Id": "k2" });
    if (p === "/api/admin/users/a") return json(users[0]);
    if (p === "/api/admin/settings") {
      if (method === "PATCH") Object.assign(cfg, body);
      return json(cfg, { "X-Librarian-Environment-Keys": "models.llm.url" });
    }
    if (p === "/api/admin/models/downloads") {
      if (method === "GET") return json(catalogue);
      assert.equal(method, "POST");
      assert.ok(["llm", "embedding"].includes(body.kind));
      assert.match(body.repo_id, /^[\w.-]+\/[\w.-]+$/);
      const job = {
        id: "00000000-0000-4000-a000-" + String(catalogue.jobs.length + 1).padStart(12, "0"),
        kind: body.kind,
        repo_id: body.repo_id,
        status: "queued",
        revision: null,
        model: null,
        error: null,
        downloaded_bytes: 0,
        total_bytes: null,
        created_at: stamp,
        updated_at: stamp,
      };
      catalogue.jobs.unshift(job);
      return route.fulfill({ status: 202, json: job });
    }
    if (p === "/api/admin/entry/folders")
      return json({
        entry_path: "/entry",
        folders: [{ name: "Новый", file_count: 12 }],
      });
    if (p === "/api/admin/kbs/kb1" || p === "/api/admin/kbs/kb2") {
      const item = kbs.find((k) => p.endsWith("/" + k.id));
      if (method === "PATCH") {
        assert.equal(req.headers()["if-match"], '"test"');
        Object.assign(item, body);
      }
      return json(item, { etag: '"test"' });
    }
    if (p === "/api/admin/kbs/kb1/documents")
      return json({
        documents: [
          {
            id: "d1",
            file_name: "Документ.docx",
            format: "DOCX",
            status: "ERROR",
            can_reprocess: true,
          },
        ],
        errors: [
          {
            id: "e",
            document_id: "d1",
            status: "NEW",
            file_path: "Документ.docx",
            error_code: "FAILED",
          },
        ],
        total: 1,
      });
    if (p === "/api/admin/documents/d1/reprocess")
      return json({ job_id: "j1" });
    if (p === "/api/admin/kbs/kb1/rescan") return json({ job_id: "j2" });
    if (p === "/api/admin/kbs/kb1/events")
      return route.fulfill({
        contentType: "text/event-stream",
        body: 'event: kb.done\ndata: {"event":"kb.done","counters":{"added":7,"changed":0,"removed":0,"errors":0}}\n\n',
      });
    if (p === "/api/admin/settings/check")
      return json({ ok: true, message: "Подключение прошло", details: {} });
    if (p === "/api/admin/audit")
      return json({
        items: [
          {
            id: "e",
            actor_name: "reader",
            action: "login",
            occurred_at: stamp,
            result: "SUCCESS",
          },
        ],
        total: 1,
      });
    if (p === "/api/admin/pipeline-errors")
      return json({
        items: [
          {
            id: "e",
            file_path: "Документ.docx",
            stage: "CONVERT",
            document_id: "d1",
            tool: "docling",
            status: "NEW",
            kb_id: "kb1",
            message: "Ошибка файла",
            last_seen_at: stamp,
          },
        ],
        total: 1,
      });
    if (p === "/api/admin/pipeline-errors/e/status")
      return json({ id: "e", status: body.status });
    throw Error("Unexpected API " + p);
  });
  const heading = (t) =>
    page.getByRole("heading", { name: t, exact: true }).last().waitFor();
  return { errors, writes, kbs, kb, cfg, catalogue, heading, state, availability };
}

test("действия карточек остаются на месте при прокрутке рабочей области", async ({ page }) => {
  const { cfg, errors } = await setup(page);
  for (const [width, height] of [[1440, 740], [390, 650], [740, 360], [320, 480]]) {
    await page.setViewportSize({ width, height });
    await page.goto("/admin/settings/models");
    const save = page.getByRole("button", { name: "Сохранить", exact: true });
    const timeout = page.getByLabel("Таймаут языковой модели, с", { exact: true });
    const newValue = Number(cfg["models.llm.timeout_s"]) + 1;
    await timeout.fill(String(newValue));
    const bar = page.locator("#workspace-actions");
    const workspace = page.locator("#workspace");
    const nav = page.locator(".shell-rail");
    const barBox = await bar.boundingBox();
    const navBox = await nav.boundingBox();
    expect(barBox.y + barBox.height).toBeLessThanOrEqual(height);
    expect(barBox.height).toBeGreaterThan(35);
    await workspace.evaluate(el => { el.scrollTop = el.scrollHeight; });
    expect(await workspace.evaluate(el => el.scrollTop)).toBeGreaterThan(100);
    expect(await bar.boundingBox()).toEqual(barBox);
    expect(await nav.boundingBox()).toEqual(navBox);
    const content = await workspace.boundingBox();
    expect(content.y + content.height).toBeLessThanOrEqual(barBox.y + 1);
    const last = workspace.getByRole("button").last();
    await last.focus();
    await expect(last).toBeInViewport();
    await save.focus();
    await page.keyboard.press("Enter");
    await expect(save).toBeDisabled();
    assert.equal(cfg["models.llm.timeout_s"], newValue);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
  }
  for (const [path, names] of [
    ["/admin/kbs/kb1", ["Сохранить", "Обновить", "Переиндексировать", "Удалить"]],
    ["/admin/users/b", ["Сохранить", "Удалить"]],
  ]) {
    await page.goto(path);
    const bar = page.locator("#workspace-actions");
    for (const name of names) {
      const button = bar.getByRole("button", { name, exact: true });
      await expect(button).toBeInViewport();
      const box = await button.boundingBox();
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(320);
    }
  }
  assert.deepEqual(errors, []);
});

test("Базы знаний: изменение ACL, повтор обработки, прогресс SSE и создание", async ({
  page,
}) => {
  const { errors, heading, kb, kbs } = await setup(page);
  await page.goto("/admin/kbs");
  await heading("Архив");
  await page.getByRole("button", { name: "Доступ", exact: true }).click();
  await page.getByRole("checkbox", { name: "Читатель (reader)" }).check();
  await page.getByRole("button", { name: "Сохранить" }).click();
  await page.getByText("Изменения сохранены").waitFor();
  assert.deepEqual(kb.permitted_user_ids, ["b"]);
  await page.getByRole("button", { name: "Документы", exact: true }).click();
  await page
    .getByRole("cell", { name: "Документ.docx", exact: true })
    .waitFor();
  await page.getByRole("button", { name: "Переобработать" }).click();
  await page.getByText("Задание поставлено в очередь").waitFor();
  await page.getByRole("button", { name: "Обновить", exact: true }).click();
  await page.getByText("Обновление завершено", { exact: false }).waitFor();
  await page.getByRole("link", { name: "Новая база знаний" }).click();
  const name = "Архив ".repeat(40).trim();
  const description = "Тестовая база. ".repeat(150).trim();
  await page.getByLabel("Название", { exact: true }).fill(name);
  await page.getByLabel("Описание", { exact: false }).fill(description);
  await page.getByLabel("Папка", { exact: true }).selectOption("Новый");
  await page.getByRole("checkbox", { name: "Читатель (reader)" }).check();
  await page.getByRole("button", { name: "Создать", exact: true }).click();
  await heading(name);
  assert.equal(kbs[1].source_path, "Новый");
  assert.equal(kbs[1].start_immediately, true);
  assert.equal(kbs[1].description, description);
  assert.deepEqual(kbs[1].permitted_user_ids, ["b"]);
  assert.deepEqual(errors, []);
});

test("Документы БЗ доступны до последней страницы, ошибки фильтруются независимо от статуса", async ({
  page,
}) => {
  await setup(page);
  await page.route("**/api/admin/kbs/kb1/documents?**", (route) => {
    const q = new URL(route.request().url()).searchParams;
    const skipped = {
      id: "last",
      file_name: "Последний.pdf",
      format: "PDF",
      status: "SKIPPED",
      can_reprocess: true,
    };
    const docs =
      q.get("has_errors") === "true"
        ? [skipped]
        : [
            ...Array.from({ length: 50 }, (_, i) => ({
              id: String(i),
              file_name: i + ".md",
              format: "MD",
              status: "INDEXED",
              can_reprocess: false,
            })),
            skipped,
          ];
    const matches = docs.filter((doc) => !q.has("q") || doc.file_name.toLocaleLowerCase().includes(q.get("q").toLocaleLowerCase()));
    const off = Number(q.get("offset"));
    return route.fulfill({
      json: {
        documents: matches.slice(off, off + Number(q.get("limit"))),
        errors: [],
        total: matches.length,
      },
    });
  });
  await page.goto("/admin/kbs/kb1");
  await page.getByRole("button", { name: "Документы", exact: true }).click();
  await page.getByText("1–50 / 51").waitFor();
  await page.getByRole("button", { name: "Далее" }).click();
  await page.getByText("51–51 / 51").waitFor();
  await expect(page.getByRole("button", { name: "Далее" })).toBeDisabled();
  await page.getByLabel("Найти документ").fill("ЕДНИЙ");
  await expect(page.getByRole("button", { name: "Далее" })).toHaveCount(0);
  await expect(page.getByRole("cell", { name: "Последний.pdf" })).toBeVisible();
  await page.getByRole("checkbox", { name: "Только ошибки" }).check();
  await expect(page.getByText("51–51 / 51")).toHaveCount(0);
  await expect(page.getByRole("cell", { name: "Последний.pdf" })).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Переобработать" }),
  ).toBeVisible();
});

test("Просмотр документа открывает текст в отдельной вкладке и сохраняет фильтр БЗ", async ({ page, context }) => {
  await setup(page);
  const file = "Положение.md";
  await page.route("**/api/admin/kbs/kb1/documents?**", route => route.fulfill({
    json: { documents: [{ id: "d2", file_name: file, format: "MD", status: "INDEXED" }], errors: [], total: 1 },
  }));
  await context.route("**/api/documents/md/d2/**", route => route.fulfill({
    contentType: "text/html; charset=utf-8",
    body: '<!doctype html><title>Положение</title><meta name="source-path" content="/entry/Архив/Положение.md"><h1 id="heading-1">Текст положения</h1>',
  }));
  await page.goto("/admin/kbs/kb1");
  await page.getByRole("button", { name: "Документы", exact: true }).click();
  const filter = page.getByLabel("Найти документ");
  await filter.fill("полож");
  await filter.press("Enter");
  const preview = page.getByRole("link", { name: "Просмотр", exact: true });
  await expect(preview).toHaveAttribute("target", "_blank");
  const opened = context.waitForEvent("page");
  await preview.click();
  const viewer = await opened;
  await expect(viewer).toHaveURL(/\/documents\/d2\?/);
  await expect(viewer.frameLocator("iframe").getByRole("heading", { name: "Текст положения" })).toBeVisible();
  await expect(viewer.getByText("/entry/Архив/Положение.md")).toBeVisible();
  expect(await viewer.evaluate(() => window.opener === null)).toBe(true);
  await viewer.close();
  await expect(page).toHaveURL(/\/admin\/kbs\/kb1$/);
  await expect(filter).toHaveValue("полож");
  await expect(page.getByRole("cell", { name: file })).toBeVisible();
});

test("Ход индексации показывает полученные от воркера счётчики и текущий файл", async ({ page }) => {
  const { kb } = await setup(page);
  kb.status = "INDEXING";
  await page.route("**/api/admin/kbs/kb1/events", route => route.fulfill({
    contentType: "text/event-stream",
    body: 'event: kb.file\ndata: {"event":"kb.file","stage":"index","file_name":"отчёт.md","processed_files":3,"total_files":8}\n\n',
  }));
  await page.goto("/admin/kbs/kb1");
  const nav = page.getByRole("link", { name: /Архив.*Индексация/ });
  await expect(nav.getByRole("progressbar")).toHaveAttribute("value", "3");
  await expect(nav.getByRole("progressbar")).toHaveAttribute("max", "8");
  await expect(nav).toContainText("3 из 8 (38 %)");
  await page.getByRole("button", { name: "Последнее обновление", exact: true }).click();
  await expect(page.getByText("Индексация · отчёт.md")).toBeVisible();
});

test("Полный путь и индексы задаются до первого запуска, карточка показывает полный путь источника", async ({ page }) => {
  const { kbs, cfg, heading } = await setup(page);
  cfg["entry.path"] = "/srv/books/";
  cfg["channels.summary.enabled"] = false;
  cfg["channels.summary.default_for_new_kbs"] = true;
  await page.goto("/admin/kbs/kb1");
  await expect(page.getByLabel("Источник", { exact: true })).toHaveValue("/srv/books/Архив");
  await page.getByRole("button", { name: "Индексация", exact: true }).click();
  await page.getByRole("checkbox", { name: "Полнотекстовый" }).uncheck();
  await expect(page.getByRole("button", { name: "Переиндексировать" })).toBeDisabled();
  await page.getByRole("button", { name: "Сохранить", exact: true }).click();
  await expect(page.getByRole("button", { name: "Переиндексировать" })).toBeEnabled();
  await page.getByRole("link", { name: "Новая база знаний" }).click();
  await page.getByLabel("Папка", { exact: true }).selectOption("Новый");
  await page.getByRole("button", { name: "Указать полный путь" }).click();
  const absolute = page.getByLabel("Полный путь на сервере");
  await absolute.fill("/mnt/extra/архив");
  await page.getByRole("button", { name: "Выбрать подпапку точки входа" }).click();
  await expect(page.getByLabel("Папка", { exact: true })).toHaveValue("Новый");
  await page.getByRole("button", { name: "Указать полный путь" }).click();
  await expect(absolute).toHaveValue("/mnt/extra/архив");
  await expect(page.getByRole("checkbox", { name: /Суммаризированный/ })).not.toBeChecked();
  await expect(page.getByRole("checkbox", { name: /Суммаризированный/ })).toBeDisabled();
  await page.getByRole("checkbox", { name: "Полнотекстовый" }).uncheck();
  await page.getByLabel("Название", { exact: true }).fill("Внешний архив");
  await page.getByLabel("Описание", { exact: false }).fill("Каталог на отдельном томе");
  await page.getByRole("button", { name: "Создать", exact: true }).click();
  await heading("Внешний архив");
  assert.equal(kbs[1].source_kind, "FULL_PATH");
  assert.equal(kbs[1].source_path, "/mnt/extra/архив");
  assert.equal(kbs[1].indexing_settings["channels.fulltext.enabled"], false);
  assert.equal(kbs[1].indexing_settings["channels.summary.enabled"], false);
});

test("Последний администратор защищён, создаются пользователи, меняются права и ключи", async ({
  page,
}) => {
  const { errors, heading, kb, writes } = await setup(page);
  await page.goto("/admin/users/a");
  await heading("Администратор теста");
  assert.equal(
    await page
      .getByRole("button", { name: "Удалить", exact: true })
      .isDisabled(),
    true,
  );
  await page.getByRole("link", { name: "Новый пользователь" }).click();
  await page.getByRole("button", { name: "Сгенерировать" }).click();
  assert.ok(
    (await page.getByLabel("Пароль", { exact: true }).inputValue()).length >=
      22,
  );
  await page.getByLabel("Имя учётной записи").fill("new-reader");
  await page.getByLabel("Полное имя").fill("Новый читатель");
  await page.getByRole("button", { name: "Создать", exact: true }).click();
  await heading("Новый читатель");
  await page.getByRole("button", { name: "Доступ к базам" }).click();
  await page.getByRole("checkbox", { name: "Архив", exact: true }).check();
  await page.getByText("Изменения сохранены").waitFor();
  assert.deepEqual(kb.permitted_user_ids, ["c"]);
  await page.getByRole("button", { name: "Основное", exact: true }).click();
  await page.getByLabel("Полное имя").fill("Новое имя");
  await page
    .locator(".admin-card")
    .filter({ has: page.getByRole("heading", { name: "Ключ API" }) })
    .getByRole("button", { name: "Сгенерировать" })
    .click();
  await page.getByRole("button", { name: "Показать", exact: true }).click();
  await page.getByText("test-key-for-ui").waitFor();
  await page.getByRole("button", { name: "Отозвать", exact: true }).click();
  await page.getByText("Активного ключа нет").waitFor();
  assert.ok(
    writes.some(([m, p]) => m === "DELETE" && p === "/api/admin/keys/k3"),
  );
  await expect(page.getByLabel("Полное имя")).toHaveValue("Новое имя");
  await page.getByRole("button", { name: "Сохранить", exact: true }).click();
  await heading("Новое имя");
  assert.deepEqual(
    writes.find(([m, p]) => m === "PATCH" && p === "/api/admin/users/c")[2],
    { full_name: "Новое имя" },
  );
  assert.deepEqual(errors, []);
});

test("Администратор видит все базы, а активность запрашивается только по выбранному пользователю", async ({ page }) => {
  await setup(page);
  const actors = [];
  await page.route("**/api/admin/audit?**", route => {
    const user = new URL(route.request().url()).searchParams.get("actor_id");
    actors.push(user);
    return route.fulfill({ json: { items: [{ id: user, action: "login", address: user === "a" ? "127.0.0.1" : "127.0.0.2", occurred_at: "2026-12-02T12:00:00Z" }], total: 1 } });
  });
  await page.goto("/admin/users/a");
  await page.getByRole("button", { name: "Доступ к базам" }).click();
  const kbGrant = page.getByRole("checkbox", { name: "Архив", exact: true });
  await expect(kbGrant).toBeChecked();
  await expect(kbGrant).toBeDisabled();
  await page.getByRole("button", { name: "Активность" }).click();
  await expect(page.getByRole("cell", { name: "127.0.0.1" })).toBeVisible();
  await page.getByRole("link", { name: /Читатель.*reader/ }).click();
  await page.getByRole("button", { name: "Активность" }).click();
  await expect(page.getByRole("cell", { name: "127.0.0.2" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "127.0.0.1" })).toHaveCount(0);
  assert.deepEqual(actors, ["a", "b"]);
});

test("Сохраняются адрес и имя модели, секреты и параметры окружения защищены", async ({
  page,
}) => {
  const { errors, cfg, writes } = await setup(page);
  cfg["models.embedding.api_key"] = "••••••••";
  await page.goto("/admin/settings/security");
  await page
    .getByRole("checkbox", { name: "Разрешить поиск без входа" })
    .uncheck();
  await page.getByRole("button", { name: "Сохранить", exact: true }).click();
  await page.getByText("Изменения сохранены").waitFor();
  assert.equal(cfg["security.allow_anonymous_decomposition"], false);
  await page.goto("/admin/settings/models#s_models_llm_mode");
  const llm = page.getByRole("group", { name: "Языковая модель", exact: true });
  const embedding = page.getByRole("group", { name: "Модель эмбеддингов", exact: true });
  const llmMode = llm.getByRole("combobox", { name: "Режим языковой модели", exact: true });
  const llmUrl = llm.locator('[name="models.llm.url"]');
  const embeddingMode = embedding.getByRole("combobox", { name: "Режим эмбеддингов", exact: true });
  const embeddingUrl = embedding.locator('[name="models.embedding.url"]');
  const llmKey = llm.locator('[name="models.llm.api_key"]');
  const embeddingKey = embedding.locator('[name="models.embedding.api_key"]');
  await expect(llmMode).toBeFocused();
  await page.evaluate(() => { window.location.hash = "#s_models_embedding_mode"; });
  await expect(embeddingMode).toBeFocused();
  await expect(llmUrl).toHaveCount(0);
  await expect(llmKey).toHaveCount(0);
  await expect(embeddingUrl).toHaveCount(0);
  await expect(embeddingKey).toHaveCount(0);
  await expect(llm.getByRole("checkbox")).toHaveCount(3);
  await expect(embedding.locator('[name="models.embedding.source"]')).toBeVisible();
  await llmMode.selectOption("off");
  await expect(llm.getByRole("checkbox")).toHaveCount(0);
  await expect(llm.locator("input")).toHaveCount(0);
  await expect(llm.getByRole("button", { name: /Проверить/ })).toHaveCount(0);
  await llmMode.selectOption("api");
  await expect(llmKey).toHaveAttribute("type", "password");
  await expect(llmUrl).toHaveValue("https://llm.example/v1");
  await expect(llmUrl).not.toBeEditable();
  await llm.locator('[name="models.llm.model"]').fill("corp/llm-v1");
  await embeddingMode.selectOption("api");
  await expect(embeddingKey).toHaveAttribute("type", "password");
  await expect(embeddingKey).toHaveValue("••••••••");
  await expect(embedding.locator('[name="models.embedding.source"]')).toHaveCount(0);
  await expect(embedding.locator('[name="models.embedding.device"]')).toHaveCount(0);
  await embedding.locator('[name="models.embedding.model"]').fill("corp/embed-v1");
  await embeddingUrl.fill("https://models.example/v1");
  await page.getByRole("button", { name: "Сохранить", exact: true }).click();
  await page.getByText("Изменения сохранены").waitFor();
  assert.equal(cfg["models.llm.model"], "corp/llm-v1");
  assert.equal(cfg["models.embedding.model"], "corp/embed-v1");
  assert.equal(cfg["models.embedding.url"], "https://models.example/v1");
  const changes = writes.filter(([method, path]) => method === "PATCH" && path === "/api/admin/settings").at(-1)[2];
  assert.ok(!Object.hasOwn(changes, "models.embedding.api_key"));
  await page.reload();
  await expect(embeddingUrl).toHaveValue("https://models.example/v1");
  await page
    .getByRole("button", { name: "Проверить · Языковая модель" })
    .click();
  await page.getByText("Подключение прошло", { exact: false }).waitFor();
  assert.deepEqual(errors, []);
});

for (const { kind, name, bundled, repo } of [
  { kind: "llm", name: "Языковая модель", bundled: "Qwen/Qwen2.5-7B-Instruct", repo: "org/llm-demo" },
  { kind: "embedding", name: "Модель эмбеддингов", bundled: "BAAI/bge-m3", repo: "org/embed-demo" },
]) {
  test(`${name}: образ, каталог и Hugging Face с восстановлением загрузки`, async ({ page }) => {
    const { cfg, catalogue, writes, errors } = await setup(page);
    await page.goto("/admin/settings/models");
    const panel = page.getByRole("group", { name, exact: true });
    const sourceKey = `models.${kind}.source`;
    const modelKey = `models.${kind}.model`;
    const source = panel.locator(`[name="${sourceKey}"]`);
    const model = panel.locator(`[name="${modelKey}"]`);
    const repoId = panel.getByRole("textbox", { name: "Репозиторий Hugging Face" });
    const download = panel.getByRole("button", { name: "Загрузить", exact: true });
    const save = page.getByRole("button", { name: "Сохранить", exact: true });
    const endpoint = "/api/admin/models/downloads";
    const posts = () => writes.filter(([method, path]) => method === "POST" && path === endpoint);

    await expect(source).toHaveValue("image");
    await expect(model).toHaveValue(bundled);
    await expect(model).not.toBeEditable();
    await expect(source.locator('option[value="network"]')).toHaveCount(0);
    await source.selectOption("file");
    const localPath = "/models/" + kind + "-offline";
    await model.fill(localPath);
    await save.click();
    await expect(page.getByText("Изменения сохранены")).toBeVisible();
    assert.equal(cfg[modelKey], localPath);

    await repoId.fill(repo);
    await download.click();
    await expect.poll(() => posts().map(([, , body]) => body)).toEqual([{ kind, repo_id: repo }]);
    const first = catalogue.jobs[0];
    Object.assign(first, { status: "downloading", downloaded_bytes: 175, total_bytes: 400 });
    await page.reload();
    const progress = panel.getByRole("progressbar");
    await expect(progress).toBeVisible();
    await expect(progress).toHaveAttribute("value", "175");
    await expect(progress).toHaveAttribute("max", "400");
    await expect(download).toBeDisabled();
    assert.equal(posts().length, 1);
    Object.assign(first, { status: "failed", error: "Тестовый репозиторий временно недоступен" });
    await expect(panel.getByText(/Тестовый репозиторий временно недоступен/)).toBeVisible({ timeout: 10000 });
    await repoId.fill(repo);
    await download.click();
    await expect.poll(() => posts().length).toBe(2);

    const revision = "f".repeat(40);
    const pinned = repo + "@" + revision;
    catalogue.installed.push({ repo_id: repo, revision, model: pinned, size_bytes: 400, kinds: [kind] });
    Object.assign(catalogue.jobs[0], {
      status: "ready", revision, model: pinned, downloaded_bytes: 400, total_bytes: 400,
    });
    const use = panel.getByRole("button", { name: "Использовать", exact: true });
    await expect(use).toBeVisible({ timeout: 10000 });
    assert.equal(cfg[modelKey], localPath);
    await use.click();
    await expect(source).toHaveValue("cache");
    await expect(model).toHaveValue(pinned);
    assert.equal(cfg[sourceKey], "file");
    await save.click();
    await expect(page.getByText("Изменения сохранены")).toBeVisible();
    assert.equal(cfg[sourceKey], "cache");
    assert.equal(cfg[modelKey], pinned);
    await page.reload();
    await expect(model).toHaveValue(pinned);
    assert.deepEqual(errors, []);
  });
}

test("Поисковые веса, лимиты конвейера и хранения сохраняют введённые значения", async ({
  page,
}) => {
  const { cfg } = await setup(page);
  const save = page.getByRole("button", { name: "Сохранить", exact: true });
  await page.goto("/admin/settings/search");
  const parent = page.getByLabel("Вес исходного вопроса", { exact: true });
  const refinement = page.getByLabel(/^Вес уточнения/);
  await parent.fill("0");
  await refinement.fill("0");
  await expect(save).toBeDisabled();
  await expect(
    page.getByText("Хотя бы один вес должен быть больше нуля."),
  ).toBeVisible();
  await parent.fill("7");
  await refinement.fill("3");
  await page.getByLabel("Максимум находок на подвопрос").fill("55");
  await page.getByLabel("Показывать находок сразу").fill("0");
  await page.getByLabel("Лимит находок на документ").fill("77");
  await page.getByLabel("Параметр слияния RRF").fill("2500");
  await page.getByLabel("Порог найденного ответа").fill("1.5");
  await page.getByLabel("Порог частичного ответа").fill("1.6");
  await expect(save).toBeDisabled();
  await page.getByLabel("Порог частичного ответа").fill("1.5");
  await save.click();
  await expect(page.getByText("Изменения сохранены")).toBeVisible();
  assert.equal(cfg["search.parent_weight"], 7);
  assert.equal(cfg["search.refinement_weight"], 3);
  assert.equal(cfg["search.top_k"], 55);
  assert.equal(cfg["search.rrf_k"], 2500);
  await page.goto("/admin/settings/pipeline");
  await page.getByLabel(/Параллельных задач на воркер/).fill("0");
  await page.getByLabel(/Время на файл/).fill("100000");
  await page.getByLabel(/Целевой размер фрагмента/).fill("15000");
  await page.getByLabel(/Перекрытие фрагментов/).fill("15000");
  await expect(save).toBeDisabled();
  await page.getByLabel(/Перекрытие фрагментов/).fill("1400");
  await save.click();
  await expect(page.getByText("Изменения сохранены")).toBeVisible();
  assert.equal(cfg["pipeline.concurrency"], 0);
  assert.equal(cfg["pipeline.chunking.overlap"], 1400);
  await page.goto("/admin/settings/security");
  await page.getByLabel(/Срок сессии/).fill("9007199254740993");
  await expect(save).toBeDisabled();
  await expect(page.getByText(/Браузер может точно передать/)).toBeVisible();
  await page.getByLabel(/Срок сессии/).fill("800");
  await save.click();
  await expect(page.getByText("Изменения сохранены")).toBeVisible();
  assert.equal(cfg["security.session_hours"], 800);
});

test("Таймаут LLM сохраняется в секундах и принимает только положительные целые значения", async ({
  page,
}) => {
  const { cfg, writes } = await setup(page);
  await page.goto("/admin/settings/models");
  const input = page.getByLabel("Таймаут языковой модели, с", { exact: true });
  const save = page.getByRole("button", { name: "Сохранить", exact: true });
  for (const value of [30, 60]) {
    await input.fill(String(value));
    await save.click();
    await page.getByText("Изменения сохранены").waitFor();
    assert.equal(cfg["models.llm.timeout_s"], value);
    await page.reload();
    await expect(input).toHaveValue(String(value));
  }
  const count = writes.length;
  for (const value of ["0", "1.5"]) {
    await input.fill(value);
    assert.equal(await input.evaluate((el) => el.checkValidity()), false);
    await save.click();
    assert.equal(writes.length, count);
  }
});

test("Мониторинг, фильтр выгрузки аудита, ручное закрытие ошибки", async ({
  page,
}) => {
  const { errors, writes } = await setup(page);
  await page.goto("/admin/monitoring");
  await page.getByText("Состояние компонентов", { exact: true }).waitFor();
  await page.getByRole("link", { name: "Журнал аудита" }).click();
  await page.getByLabel("Действие", { exact: true }).selectOption("login");
  await page.getByRole("button", { name: "Применить" }).click();
  assert.match(
    await page.getByRole("link", { name: "Скачать CSV" }).getAttribute("href"),
    /action=login/,
  );
  await page.getByRole("link", { name: "Ошибки конвейера" }).click();
  await page.getByRole("button", { name: "Игнорировать" }).click();
  await page.getByText("Изменения сохранены").waitFor();
  assert.ok(
    writes.some(([m, p, b]) => p.endsWith("/status") && b.status === "IGNORED"),
  );
  assert.deepEqual(errors, []);
});

test("Открытый монитор сохраняет последний снимок и предупреждение диска при потере метабазы", async ({
  page,
}) => {
  const { state, availability, errors } = await setup(page);
  Object.assign(state.disk, {
    volume_total_bytes: 1000,
    volume_free_bytes: 60,
    usage_percent: 94,
    warning_percent: 90,
    warning: true,
    stale: false,
    checked_at: state.checked_at,
  });
  await page.goto("/admin/monitoring");
  const alarm = page.getByText(/Том результатов заполнен на 94/);
  await expect(alarm).toBeVisible();
  const last = await page.locator(".admin-subhead").innerText();
  availability.database = false;
  // Trigger the same shell refresh as its 30 s poll, then the monitor's own refresh.
  await page.evaluate(() =>
    document.dispatchEvent(new Event("visibilitychange")),
  );
  await expect(page.getByText(/Свежие данные недоступны/)).toBeVisible();
  await page.getByRole("button", { name: "Обновить", exact: true }).click();
  await expect(
    page.getByRole("alert").filter({ hasText: "Тестовая проверка недоступна" }),
  ).toBeVisible();
  await expect(page.locator(".admin-subhead")).toHaveText(last);
  await expect(alarm).toBeVisible();
  availability.database = true;
  state.disk.warning = false;
  await page.evaluate(() =>
    document.dispatchEvent(new Event("visibilitychange")),
  );
  await page.getByRole("button", { name: "Обновить", exact: true }).click();
  await expect(alarm).toHaveCount(0);
  await expect(page.getByText(/Свежие данные недоступны/)).toHaveCount(0);
  assert.deepEqual(errors, []);
});

test("Обновление и переиндексация зависят от своих воркеров и восстанавливаются после проверки", async ({
  page,
}) => {
  const { state, availability, writes } = await setup(page);
  const worker = state.components.find((c) => c.name === "workers_convert");
  state.server_state = "limited";
  worker.state = "down";
  await page.goto("/admin/kbs/kb1");
  const scan = page.getByRole("button", { name: "Обновить", exact: true });
  const index = page.getByRole("button", {
    name: "Переиндексировать",
    exact: true,
  });
  const retry = page.getByRole("button", {
    name: "Проверить снова",
    exact: true,
  });
  await expect(scan).toBeDisabled();
  await expect(index).toBeEnabled();
  availability.check = false;
  await retry.click();
  await expect(
    page.getByText("Тестовая проверка недоступна", { exact: true }),
  ).toBeVisible();
  await expect(index).toBeDisabled();
  availability.check = true;
  worker.state = "ok";
  state.components.find((c) => c.name === "queue").state = "down";
  await retry.click();
  await expect(scan).toBeDisabled();
  await expect(index).toBeDisabled();
  state.components.find((c) => c.name === "queue").state = "ok";
  await retry.click();
  await expect(scan).toBeEnabled();
  await expect(index).toBeEnabled();
  assert.equal(writes.length, 0);
  await scan.click();
  await expect(page.getByText(/Обновление завершено/)).toBeVisible();
  assert.ok(
    writes.some(
      ([method, path]) => method === "POST" && path.endsWith("/rescan"),
    ),
  );
});
