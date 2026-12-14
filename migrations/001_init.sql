-- ============================================================================
-- «Библиотекарь» — метабаза PostgreSQL, начальная миграция
-- Источник: «Библиотекарь - С-1. Модель данных (метабаза).md», версия 1.3
-- (таблицы 4–16, 18–19; ревизия 1.2: full_name, is_service, must_change_password;
-- archive_size; решения от 02.12.2026: is_service — технический признак без UI-статуса)
--
-- Правила (С-1 §3): snake_case; таблицы во множественном числе; время — timestamptz UTC;
-- идентификаторы — uuid, UUIDv7 генерирует ПРИЛОЖЕНИЕ (не БД); перечисления — text + CHECK
-- (не enum-типы: новое значение — миграцией данных); структуры контрактов — jsonb;
-- каждый FK — с явным ON DELETE. Миграции — только вперёд, под advisory-блокировкой
-- (одновременный старт двух экземпляров не ломает схему; С-1 §5).
--
-- Ревизия DDL 1.1 от 02.12.2026 (сверка контрактов): UNIQUE дедупликации pipeline_errors,
-- search_revisions.revision_no + UNIQUE (session_id, revision_no), payload jobs = только параметры.
--
-- Сид данных не выполняется: дефолты настроек — в коде (пустая таблица settings
-- = полный набор дефолтов, С-5 §1.1); первый администратор — через POST /api/auth/setup.
--
-- Ориентиры ёмкости (NFR-7): 100 тыс. documents, 10 млн chunks; партиционирование
-- в первой версии не вводится (резерв — помесячное партиционирование audit_log).
-- ============================================================================

BEGIN;

-- ----------------------------------------------------------------------------
-- users — пользователи (С-1, таблица 4; 6.8; FR-60)
-- ----------------------------------------------------------------------------
CREATE TABLE users (
    id                   uuid PRIMARY KEY,                     -- UUIDv7 из приложения
    username             text NOT NULL UNIQUE,                 -- логин; регистронезависимое сравнение — деталь С-3
    password_hash        text NOT NULL,                        -- argon2id (С-3)
    role                 text NOT NULL CHECK (role IN ('ADMIN', 'USER')),
    is_active            boolean NOT NULL DEFAULT true,        -- блокировка администратором
    failed_attempts      integer NOT NULL DEFAULT 0,           -- сброс при успехе; 5 неудач — блок 15 минут (UI 9.3)
    blocked_until        timestamptz,                          -- до этого момента вход отклоняется
    last_login_at        timestamptz,
    full_name            text NOT NULL,                        -- ревизия 1.2: полное имя для списков доступа (UI 8.2)
    is_service           boolean NOT NULL DEFAULT false,       -- ревизия 1.2: запись без веб-входа (MCP-агенты):
                                                              -- логин/пароль никому не выдаются, вход только по ключам;
                                                              -- в UI отдельная роль/статус НЕ отображается (02.12.2026)
    must_change_password boolean NOT NULL DEFAULT false,       -- ревизия 1.2: «Сменить при следующем входе»
    created_at           timestamptz NOT NULL,
    updated_at           timestamptz NOT NULL
);

COMMENT ON TABLE users IS 'Учётные записи. Владелец С-3; отдельного типа «служебная запись» нет (FR-60 в ред. 1.6).';

-- ----------------------------------------------------------------------------
-- api_keys — ключи API (С-1, таблица 5; FR-61, NFR-9)
-- ----------------------------------------------------------------------------
CREATE TABLE api_keys (
    id             uuid PRIMARY KEY,                           -- UUIDv7
    user_id        uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    key_ciphertext text NOT NULL,                              -- AES-256-GCM; ключ шифрования — LIBRARIAN_SECRET_KEY, вне БД
    key_lookup     text NOT NULL UNIQUE,                       -- HMAC-SHA256 от ключа; поиск аутентификации — один индексный доступ
    key_prefix     text NOT NULL,                              -- префикс lbk-… для отображения
    is_active      boolean NOT NULL DEFAULT true,
    created_at     timestamptz NOT NULL,
    last_used_at   timestamptz                                 -- обновляется не чаще раза в минуту (С-3)
);

-- Один активный ключ на пользователя (FR-61) — частичный уникальный индекс, без триггеров
CREATE UNIQUE INDEX api_keys_one_active_per_user
    ON api_keys (user_id) WHERE is_active;

COMMENT ON TABLE api_keys IS 'Ключи доступа к API/MCP; хранение обратимо для показа администратором (U-08). Владелец С-3.';

-- ----------------------------------------------------------------------------
-- knowledge_bases — базы знаний (С-1, таблица 6; FR-1…FR-8)
-- ----------------------------------------------------------------------------
CREATE TABLE knowledge_bases (
    id                 uuid PRIMARY KEY,                       -- UUIDv7
    name               text NOT NULL UNIQUE,                   -- имя уникально (409 при конфликте, С-2)
    description        text NOT NULL,                          -- для списка и автоподбора (С-10)
    source_kind        text NOT NULL CHECK (source_kind IN ('SUBFOLDER', 'FULL_PATH')),  -- FR-3, Q-22, Б-4
    source_path        text NOT NULL,                          -- подпапка — путь от точки входа; полный путь — только админу (Q-22)
    status             text NOT NULL CHECK (status IN
                         ('IN_QUEUE', 'SCANNING', 'CONVERTING', 'INDEXING',
                          'READY', 'READY_WITH_ERRORS', 'ERROR')),   -- переходы: таблица 17 С-1
    is_public          boolean NOT NULL DEFAULT false,         -- «Доступно всем» (FR-62); снятие мгновенно закрывает анонимный доступ
    indexing_settings  jsonb NOT NULL,                         -- чанкинг и каналы уровня БЗ (Q-16); состав — С-9
    created_by         uuid REFERENCES users(id) ON DELETE SET NULL,
    created_at         timestamptz NOT NULL,
    updated_at         timestamptz NOT NULL
);

COMMENT ON TABLE knowledge_bases IS 'Базы знаний и их конфигурация. Владелец С-6.';

-- ----------------------------------------------------------------------------
-- kb_permissions — права на базы (С-1, таблица 7; 7.3)
-- ----------------------------------------------------------------------------
CREATE TABLE kb_permissions (
    id          uuid PRIMARY KEY,                              -- UUIDv7
    kb_id       uuid NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    user_id     uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    granted_by  uuid REFERENCES users(id) ON DELETE SET NULL,
    granted_at  timestamptz NOT NULL,
    UNIQUE (user_id, kb_id)                                    -- дубль права исключён на уровне базы
);

COMMENT ON TABLE kb_permissions IS 'Права доступа к БЗ; проверка — can(kb_id) в С-3. Владелец С-6.';

-- ----------------------------------------------------------------------------
-- documents — документы (С-1, таблица 8; 6.4)
-- Конвейерные поля пишет С-8, индексные — С-9; перечень полей закрыт (С-1 §1)
-- ----------------------------------------------------------------------------
CREATE TABLE documents (
    id            uuid PRIMARY KEY,                            -- UUIDv7
    kb_id         uuid NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    source_path   text NOT NULL,                               -- путь внутри источника
    file_name     text NOT NULL,
    format        text NOT NULL,                               -- формат и маршрут конвертации — словарь С-8 (таблица 13 спецификации)
    checksum      text NOT NULL,                               -- чексумма исходника; изменение — повторная конвертация (FR-7); пишет С-8
    size_bytes    bigint NOT NULL,
    pages         integer,                                     -- если применимо к формату
    status        text NOT NULL CHECK (status IN
                    ('NEW', 'QUEUED', 'CONVERTING', 'CONVERTED',
                     'INDEXING', 'INDEXED', 'ERROR', 'SKIPPED', 'MISSING')),  -- переходы: таблица 17; SKIPPED — Q-35, MISSING — Q-07
    error_note    text,                                        -- последняя ошибка одной строкой; полная — в pipeline_errors
    archive_name  text,                                        -- fileName.ext.md.zip (FR-14); проставляется при атомарной публикации
    archive_size  bigint,                                      -- ревизия 1.2: размер архива; сумма по документам — «размер на диске» БЗ (UI 7.2)
    converted_at  timestamptz,                                 -- пишет С-8
    indexed_at    timestamptz,                                 -- пишет С-9
    created_at    timestamptz NOT NULL,
    updated_at    timestamptz NOT NULL,
    UNIQUE (kb_id, source_path)                                -- идемпотентность сканирования: повторный файл — та же строка
);

COMMENT ON TABLE documents IS 'Документы баз знаний. Владелец С-6; конвейерные поля — С-8, индексные — С-9.';

-- ----------------------------------------------------------------------------
-- chunks — чанки, мастер-тексты (С-1, таблица 9; 6.3, 6.6)
-- id — он же идентификатор точки Qdrant и документа OpenSearch
-- ----------------------------------------------------------------------------
CREATE TABLE chunks (
    id            uuid PRIMARY KEY,                            -- UUIDv7 = точка Qdrant = документ OpenSearch (6.3)
    document_id   uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    kb_id         uuid NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,  -- денормализация: фильтр по БЗ и каскад без обхода
    seq           integer NOT NULL CHECK (seq > 0),            -- номер чанка; якорь #chunk-N (FR-40)
    record_type   text NOT NULL CHECK (record_type IN ('TEXT', 'SUMMARY')),        -- SUMMARY — суммаризация (FR-23); служебный тип, в UI не помечается
    heading_chain jsonb NOT NULL,                              -- цепочка заголовков #, ##, ###
    body          text NOT NULL,                               -- мастер-текст; внешние индексы хранят только ссылку
    created_at    timestamptz NOT NULL,
    updated_at    timestamptz NOT NULL,                        -- признак переиндексации
    UNIQUE (document_id, seq)
);

COMMENT ON TABLE chunks IS 'Мастер-тексты чанков: одно место правды (6.3); переиндексация без повторной конвертации. Владелец С-9.';

-- ----------------------------------------------------------------------------
-- jobs — задания (С-1, таблица 10; FR-15, FR-17)
-- Без внешних ключей (С-1, таблица 3): задания переживают удаляемые сущности
-- ----------------------------------------------------------------------------
CREATE TABLE jobs (
    id              uuid PRIMARY KEY,                          -- UUIDv7
    type            text NOT NULL CHECK (type IN
                      ('SCAN_KB', 'CONVERT_FILE', 'INDEX_KB', 'REINDEX_KB', 'REPROCESS_FILE',
                       'CLEANUP_HISTORY', 'CLEANUP_AUDIT', 'CLEANUP_JOBS', 'CLEANUP_ERRORS',
                       'CLEANUP_METRICS', 'CLEANUP_INDEX_ORPHANS')),
    payload         jsonb NOT NULL,                            -- ТОЛЬКО параметры задания; снимок настроек конвейера — внутри (для конвейерных типов); kb_id/document_id — отдельные колонки ниже, НЕ в payload (соответствие job.schema.json 1.1)
    kb_id           uuid,                                      -- без FK; обнуляется приложением при удалении сущности
    document_id     uuid,                                      -- без FK; то же
    status          text NOT NULL CHECK (status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED')),
    priority        integer NOT NULL CHECK (priority >= 0),    -- меньше — раньше; поиск синхронный, в очереди не участвует
    idempotency_key text NOT NULL UNIQUE,                      -- повторная постановка — конфликт, не дубль (FR-15)
    retries         integer NOT NULL DEFAULT 0,
    max_retries     integer NOT NULL DEFAULT 3,                -- задержка ретраев 30 с × 2^n — С-7
    run_after       timestamptz NOT NULL,                      -- до этого момента не выбирается
    progress        jsonb,                                     -- счётчики добавлено/изменено/удалено/ошибок (FR-7, FR-8)
    error           text,                                      -- причина отказа для журнала
    started_at      timestamptz,
    finished_at     timestamptz,                               -- отличает завершённые при очистке
    created_at      timestamptz NOT NULL
);

-- Выборка очереди без сканирования завершённых
CREATE INDEX jobs_queue_pick
    ON jobs (priority, run_after) WHERE status = 'QUEUED';

COMMENT ON TABLE jobs IS 'Задания оркестратора. Владелец С-7; новые типы — только ревизией С-7/С-1.';

-- ----------------------------------------------------------------------------
-- audit_log — журнал аудита (С-1, таблица 11; FR-63, Q-25)
-- Без внешних ключей: аудит переживает удаление пользователей и БЗ
-- ----------------------------------------------------------------------------
CREATE TABLE audit_log (
    id           uuid PRIMARY KEY,                             -- UUIDv7; основа дедупликации доставки через брокер
    occurred_at  timestamptz NOT NULL,                         -- UTC
    actor_type   text NOT NULL CHECK (actor_type IN ('USER', 'SERVICE', 'WORKER')),
    actor_id     uuid,                                         -- без FK
    actor_name   text NOT NULL,                                -- снимок имени на момент события
    action       text NOT NULL,                                -- закрытый словарь С-13, таблица 3
    object_type  text,
    object_id    text,                                         -- uuid сущности или ключ настройки
    address      text,
    result       text NOT NULL CHECK (result IN ('SUCCESS', 'DENIED', 'ERROR')),
    context      jsonb NOT NULL                                -- секреты маскированы до записи (NFR-8); тексты вопросов — никогда
);

COMMENT ON TABLE audit_log IS 'Журнал действий акторов; append-only, изменение и удаление запрещены правами роли; очистка по сроку. Владелец С-13.';

-- ----------------------------------------------------------------------------
-- search_sessions — история поисков (С-1, таблица 12; FR-36, Б-1, U-06)
-- Анонимные и MCP-поиски не пишутся (6.10)
-- ----------------------------------------------------------------------------
CREATE TABLE search_sessions (
    id              uuid PRIMARY KEY,                          -- UUIDv7
    user_id         uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,   -- история уходит вместе с пользователем (U-06)
    kb_mode         text NOT NULL CHECK (kb_mode IN ('AUTO', 'ALL', 'EXPLICIT')),  -- D-06
    kb_ids          jsonb NOT NULL,                            -- снимок выбора баз на момент запуска
    revision_count  integer NOT NULL DEFAULT 1,
    created_at      timestamptz NOT NULL,                      -- реквизиты первой редакции (Б-2-О)
    last_run_at     timestamptz NOT NULL                       -- включая повтор блока
);

COMMENT ON TABLE search_sessions IS 'История поисков зарегистрированных пользователей. Владелец С-10.';

-- ----------------------------------------------------------------------------
-- search_revisions — редакции вопроса (С-1, таблица 13; Б-2-О, FR-36, FR-38)
-- ----------------------------------------------------------------------------
CREATE TABLE search_revisions (
    id              uuid PRIMARY KEY,                          -- UUIDv7
    session_id      uuid NOT NULL REFERENCES search_sessions(id) ON DELETE CASCADE,
    revision_no     integer NOT NULL CHECK (revision_no > 0),  -- ревизия 1.1: порядковый номер в сессии; навигация «‹ N из M ›» и выбор последней редакции — по номеру, а не по времени (при совпадении created_at порядок однозначен)
    question        text NOT NULL,
    answer_snapshot jsonb NOT NULL,                            -- по схеме блока ответа (Q-29); версия схемы — внутри снимка
    created_at      timestamptz NOT NULL,
    updated_at      timestamptz NOT NULL,                      -- повтор блока обновляет блок в снимке (FR-38); вопрос не меняется
    UNIQUE (session_id, revision_no)
);

COMMENT ON TABLE search_revisions IS 'Редакции вопроса со снимками результатов. Владелец С-10.';

-- ----------------------------------------------------------------------------
-- settings — настройки эксплуатации (С-1, таблица 14; UI 9.1, D-17)
-- Пустая таблица = полный набор дефолтов из кода (С-5) — сид не нужен
-- ----------------------------------------------------------------------------
CREATE TABLE settings (
    key        text PRIMARY KEY,                               -- точечный ключ вида search.top_k
    value      jsonb NOT NULL,                                 -- валидация по схеме настроек до записи
    updated_at timestamptz NOT NULL,                           -- доставка изменений без перезапуска
    updated_by uuid REFERENCES users(id) ON DELETE SET NULL    -- каждое изменение — в аудит (D-17)
);

COMMENT ON TABLE settings IS 'Настройки уровня эксплуатации; уровнем развёртывания управляют переменные окружения (С-0 §4). Владелец С-5.';

-- ----------------------------------------------------------------------------
-- pipeline_errors — журнал ошибок конвейера (С-1, таблица 15; FR-16)
-- ----------------------------------------------------------------------------
CREATE TABLE pipeline_errors (
    id             uuid PRIMARY KEY,                           -- UUIDv7
    kb_id          uuid NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    document_id    uuid REFERENCES documents(id) ON DELETE CASCADE,  -- NULL, если файл не дошёл до строки документа
    file_path      text NOT NULL,                              -- работает и без document_id
    stage          text NOT NULL CHECK (stage IN ('SCAN', 'CONVERT', 'INDEX')),
    tool           text,                                       -- docling, ocrmypdf, pandoc, ddjvu, indexer
    error_code     text NOT NULL CHECK (error_code IN
                     ('UNSUPPORTED', 'PROTECTED', 'CORRUPTED', 'TIMEOUT', 'FAILED')),  -- Q-18, Q-20, FR-11
    message        text NOT NULL,
    status         text NOT NULL CHECK (status IN ('NEW', 'QUEUED_RETRY', 'RESOLVED', 'IGNORED')),
    attempts       integer NOT NULL DEFAULT 1,                 -- повтор той же ошибки обновляет attempts и last_seen_at, дубля нет
    first_seen_at  timestamptz NOT NULL,
    last_seen_at   timestamptz NOT NULL,
    resolved_at    timestamptz,                                -- при RESOLVED или IGNORED
    UNIQUE (kb_id, file_path, stage, error_code)               -- ревизия 1.1: дедупликация обеспечена схемой, а не только кодом; повтор — ON CONFLICT DO UPDATE attempts/last_seen_at (приёмка С-1 №7, гонка безопасна)
);

COMMENT ON TABLE pipeline_errors IS 'Ошибки обработки файлов; «Переобработать» — задание REPROCESS_FILE. Владелец С-13; пишут С-8, С-9 по контракту.';

-- ----------------------------------------------------------------------------
-- metrics_counters — счётчики монитора (С-1, таблица 16; С-0, СВ-2 — без Prometheus)
-- ----------------------------------------------------------------------------
CREATE TABLE metrics_counters (
    name       text NOT NULL,                                  -- состав имён — С-14 (5.4)
    day        date NOT NULL,                                  -- сутки агрегата
    value      bigint NOT NULL DEFAULT 0,                      -- инкремент UPSERT по контракту С-14
    updated_at timestamptz NOT NULL,
    PRIMARY KEY (name, day)
);

COMMENT ON TABLE metrics_counters IS 'Суточные счётчики мониторинга; инкременты неблокирующие. Владелец С-14.';

-- ============================================================================
-- Индексы и что обслуживают (С-1, таблица 19)
-- ============================================================================
CREATE INDEX documents_kb_status      ON documents (kb_id, status);              -- списки документов БЗ, фильтры конвейера
CREATE INDEX chunks_kb                ON chunks (kb_id);                         -- фильтр по БЗ в поиске и подсчёты переиндексации
CREATE INDEX search_sessions_history  ON search_sessions (user_id, last_run_at DESC);   -- список истории
CREATE INDEX search_revisions_session ON search_revisions (session_id, created_at DESC); -- редакции в карточке, «‹ N из M ›»
CREATE INDEX audit_log_time           ON audit_log (occurred_at DESC);           -- выгрузка по периоду
CREATE INDEX audit_log_actor          ON audit_log (actor_id, occurred_at DESC); -- по актору
CREATE INDEX audit_log_action         ON audit_log (action, occurred_at DESC);   -- по действию
CREATE INDEX pipeline_errors_kb       ON pipeline_errors (kb_id, last_seen_at DESC);
CREATE INDEX pipeline_errors_open     ON pipeline_errors (last_seen_at DESC)
    WHERE status IN ('NEW', 'QUEUED_RETRY');                                   -- рабочая очередь переобработки

-- ============================================================================
-- Очистка по срокам (С-1, таблица 20) — исполняют задания CLEANUP_*
-- (суточный тик оркестратора, пакеты ≤ 10 000 строк с паузами):
--   search_sessions + search_revisions ................ 180 дней ... CLEANUP_HISTORY
--   audit_log .......................................... 180 дней ... CLEANUP_AUDIT
--   jobs (SUCCEEDED, FAILED, CANCELLED) ................. 90 дней ... CLEANUP_JOBS
--   pipeline_errors (RESOLVED, IGNORED) ................. 90 дней ... CLEANUP_ERRORS
--   metrics_counters ................................... 180 суток ... CLEANUP_METRICS
-- Здесь — только справочно; SQL очистки живёт в коде заданий (С-7), чтобы
-- условие срока и размер пакета управлялись одним местом.
-- ============================================================================

COMMIT;
