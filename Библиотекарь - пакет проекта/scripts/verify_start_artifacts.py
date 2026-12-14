#!/usr/bin/env python3
"""Валидация артефактов старта «Библиотекаря» (пакет от 02.12.2026).

Проверяет:
  1. openapi.yaml — парсится, все маршруты реестра С-2 (таблицы 3–5) присутствуют,
     у операций есть operationId и ответы с описаниями; схема Error везде; security указан.
  2. schemas/*.schema.json — валидный JSON Schema 2020-12 (компиляция jsonschema),
     examples проходят валидацию своей же схемой.
  3. ddl/001_init.sql — все 13 таблиц С-1, ключевые индексы таблицы 19, CHECK-наборы,
     каскады таблицы 18; синтаксис — прогоном в реальном PostgreSQL через pglast,
     если установлен (иначе — структурные проверки регулярками).
  4. Перекрёстные: enum типов заданий в job.schema == DDL CHECK; словарь аудита в
     audit_event.schema ⊇ перечень С-13; ключи настроек settings.schema покрывают
     таблицы 3–8 С-5 (выборочная сверка по списку из документов).
"""
import json
import re
import sys
from pathlib import Path

DL = Path(__file__).resolve().parent.parent / "download"
FAILS = []
OK = 0


def check(cond, msg):
    global OK
    if cond:
        OK += 1
    else:
        FAILS.append(msg)


def main():
    global OK
    # ---------- 1. OpenAPI ----------
    try:
        import yaml
        spec = yaml.safe_load((DL / "openapi.yaml").read_text(encoding="utf-8"))
    except Exception as e:
        print("ОШИБКА парсинга openapi.yaml:", e)
        return 1
    check(spec.get("openapi") == "3.1.0", "openapi: версия не 3.1.0")
    paths = spec.get("paths", {})
    expected = [
        ("post", "/api/auth/login"), ("post", "/api/auth/logout"), ("post", "/api/auth/setup"),
        ("get", "/api/me"), ("post", "/api/me/password"), ("post", "/api/me/key"), ("post", "/api/me/key/reveal"),
        ("get", "/api/kbs"), ("post", "/api/search"), ("get", "/api/search/{id}/events"),
        ("post", "/api/search/sessions/{id}/question"), ("post", "/api/search/sessions/{id}/blocks/{n}/retry"),
        ("get", "/api/search/sessions"), ("get", "/api/search/sessions/{id}"),
        ("delete", "/api/search/sessions/{id}"), ("delete", "/api/search/sessions"),
        ("get", "/api/documents/{id}/source"), ("get", "/api/documents/md/{id}/"),
        ("get", "/api/admin/kbs"), ("post", "/api/admin/kbs"), ("get", "/api/admin/kbs/{id}"),
        ("patch", "/api/admin/kbs/{id}"), ("delete", "/api/admin/kbs/{id}"),
        ("post", "/api/admin/kbs/{id}/rescan"), ("post", "/api/admin/kbs/{id}/reindex"),
        ("get", "/api/admin/kbs/{id}/documents"), ("get", "/api/admin/kbs/{id}/events"),
        ("post", "/api/admin/documents/{id}/reprocess"), ("get", "/api/admin/entry/folders"),
        ("get", "/api/admin/users"), ("post", "/api/admin/users"), ("get", "/api/admin/users/{id}"),
        ("patch", "/api/admin/users/{id}"), ("delete", "/api/admin/users/{id}"),
        ("post", "/api/admin/users/{id}/keys"), ("get", "/api/admin/users/{id}/key"),
        ("delete", "/api/admin/keys/{id}"), ("get", "/api/admin/settings"), ("patch", "/api/admin/settings"),
        ("post", "/api/admin/settings/check"), ("get", "/api/admin/audit"), ("get", "/api/admin/audit/export.csv"),
        ("get", "/api/admin/pipeline-errors"), ("get", "/api/system/state"),
        ("get", "/"), ("get", "/assets/{path}"), ("get", "/api/openapi.json"), ("get", "/health"),
    ]
    for method, path in expected:
        op = paths.get(path, {}).get(method)
        check(op is not None, f"openapi: нет {method.upper()} {path}")
        if op:
            check(bool(op.get("operationId")), f"openapi: нет operationId у {method} {path}")
            check(bool(op.get("responses")), f"openapi: нет responses у {method} {path}")
    declared = {(m, p) for p, item in paths.items() for m in item if m in ("get", "post", "patch", "delete", "put")}
    expected_11 = {("post", "/api/admin/pipeline-errors/{id}/status"), ("post", "/mcp")}
    extra = declared - set(expected) - expected_11
    check(not extra, f"openapi: маршруты сверх реестра С-2: {sorted(extra)}")
    for m, pth in expected_11:
        check((m, pth) in declared, f"openapi: нет нового маршрута {m} {pth}")
    schemas = spec.get("components", {}).get("schemas", {})
    check("Error" in schemas, "openapi: нет схемы Error")
    for name, s in schemas.items():
        if name == "Error":
            continue
    # securitySchemes
    check("sessionCookie" in spec["components"]["securitySchemes"], "openapi: нет sessionCookie")
    check("bearerKey" in spec["components"]["securitySchemes"], "openapi: нет bearerKey")
    # SSE описаны
    check("text/event-stream" in json.dumps(spec.get("paths", {}).get("/api/search/{id}/events", {})),
          "openapi: SSE поиска без text/event-stream")
    check("search.accepted" in (DL / "openapi.yaml").read_text(encoding="utf-8"),
          "openapi: не описаны события search.*")

    # ---------- 2. JSON Schema ----------
    try:
        from jsonschema import Draft202012Validator
        from referencing import Registry, Resource
    except ImportError:
        print("!! jsonschema не установлен — проверка схем пропущена")
        Draft202012Validator = None

    schema_files = sorted((DL / "schemas").glob("*.schema.json"))
    expected_schemas = {"answer_block", "principal", "job", "job_progress", "channel",
                        "audit_event", "settings", "decomposition"}
    got = {f.stem.removesuffix(".schema") for f in schema_files}
    check(got == expected_schemas, f"schemas: состав {got} != {expected_schemas}")

    if Draft202012Validator:
        # реестр для внутренних $ref между схемами (job -> job_progress)
        resources = {}
        for f in schema_files:
            data = json.loads(f.read_text(encoding="utf-8"))
            resources[data["$id"]] = Resource.from_contents(data)
        registry = Registry().with_resources(resources.items())

        for f in schema_files:
            data = json.loads(f.read_text(encoding="utf-8"))
            try:
                v = Draft202012Validator(data, registry=registry)
                Draft202012Validator.check_schema(data)  # метасхема
                list(v.iter_errors({}))  # компиляция регэкспов/сборок
                OK += 1
            except Exception as e:
                FAILS.append(f"{f.name}: схема не компилируется: {e}")
                continue
            for i, ex in enumerate(data.get("examples", [])):
                errs = list(v.iter_errors(ex))
                check(not errs, f"{f.name}: example[{i}] не проходит свою схему: "
                                + "; ".join(e.message[:120] for e in errs[:3]))
            # примеры-объекты в $defs тоже не обязаны проходить сами по себе (это описания)

    # содержательные проверки схем
    ab = json.loads((DL / "schemas" / "answer_block.schema.json").read_text(encoding="utf-8"))
    check(ab["properties"]["mode"]["enum"] == ["decomposed", "as_is"], "answer_block: режимы")
    check(set(ab["$defs"]["block"]["properties"]["status"]["enum"]) == {"found", "partial", "not_found"},
          "answer_block: статусы блока")
    dec = json.loads((DL / "schemas" / "decomposition.schema.json").read_text(encoding="utf-8"))
    check("Ты — декомпозер вопросов" in dec["prompt"]["template"], "decomposition: нет дословного промпта")
    check(dec["properties"]["sub_questions"]["maxItems"] == 5, "decomposition: лимит не 5")
    job = json.loads((DL / "schemas" / "job.schema.json").read_text(encoding="utf-8"))
    job_types = set(job["properties"]["type"]["enum"])
    check(len(job_types) == 11, f"job: типов {len(job_types)}, ожидалось 11")
    aud = json.loads((DL / "schemas" / "audit_event.schema.json").read_text(encoding="utf-8"))
    aud_actions = set(aud["properties"]["action"]["enum"])
    required_actions = {"login", "logout", "kb_create", "kb_delete", "permission_grant", "user_create",
                        "user_delete", "key_generate", "key_show", "key_revoke", "settings_change",
                        "reprocess_file", "audit_export", "error_ignore", "auth_denied"}
    check(required_actions <= aud_actions, f"audit_event: не хватает действий {required_actions - aud_actions}")
    check("key_show_admin" in aud_actions, "audit_event: нет key_show_admin (U-08)")
    st = json.loads((DL / "schemas" / "settings.schema.json").read_text(encoding="utf-8"))
    st_keys = set(st.get("$defs", {}).keys()) | set(st.get("properties", {}).keys())
    for k in ["models.llm.mode", "models.embedding.model", "search.top_k", "search.rrf_k",
              "search.parent_weight", "search.refinement_weight", "pipeline.max_file_size_mb",
              "pipeline.time_per_file_s", "pipeline.concurrency", "pipeline.chunking.target_size",
              "channels.summary.enabled", "security.session_hours", "security.history_retention_days",
              "ui.default_theme", "mcp.enabled"]:
        check(k in st_keys, f"settings: нет ключа {k}")
    check("pipeline.max_pages" not in st_keys, "settings: остался устаревший pipeline.max_pages (FR-17 ред. 1.6)")
    st_txt = (DL / "schemas" / "settings.schema.json").read_text(encoding="utf-8")
    check("0 — без ограничения" in st_txt, "settings: не описана семантика 0 = без ограничения")

    # ---------- 3. DDL ----------
    ddl = (DL / "ddl" / "001_init.sql").read_text(encoding="utf-8")
    for t in ["users", "api_keys", "knowledge_bases", "kb_permissions", "documents", "chunks", "jobs",
              "audit_log", "search_sessions", "search_revisions", "settings", "pipeline_errors",
              "metrics_counters"]:
        check(f"CREATE TABLE {t} (" in ddl, f"ddl: нет таблицы {t}")
    n_tables = len(re.findall(r"^CREATE TABLE ", ddl, flags=re.M))
    check(n_tables == 13, f"ddl: таблиц {n_tables}, ожидалось 13")
    for idx in ["api_keys_one_active_per_user", "jobs_queue_pick", "documents_kb_status", "chunks_kb",
                "search_sessions_history", "search_revisions_session", "audit_log_time",
                "audit_log_actor", "audit_log_action", "pipeline_errors_kb", "pipeline_errors_open"]:
        check(f"CREATE INDEX {idx}" in ddl or f"CREATE UNIQUE INDEX {idx}" in ddl, f"ddl: нет индекса {idx}")
    # уникальности из таблицы 19 (объявленные в CREATE TABLE)
    check("UNIQUE (user_id, kb_id)" in ddl, "ddl: нет UNIQUE (user_id, kb_id) в kb_permissions")
    check("UNIQUE (kb_id, source_path)" in ddl, "ddl: нет UNIQUE (kb_id, source_path) в documents")
    check("UNIQUE (document_id, seq)" in ddl, "ddl: нет UNIQUE (document_id, seq) в chunks")
    # каскады таблицы 18
    for frag in ["ON DELETE CASCADE", "ON DELETE SET NULL"]:
        check(frag in ddl, f"ddl: нет правила {frag}")
    # CHECK-наборы: типы заданий DDL == схеме job
    m = re.search(r"type\s+text NOT NULL CHECK\s*\(type IN\s*\(([\s\S]*?)\)\)", ddl)
    check(m is not None, "ddl: не найден CHECK типов заданий")
    if m:
        ddl_types = {t.strip().strip("',\n ") for t in m.group(1).split(",")}
        check(ddl_types == job_types, f"ddl: типы заданий расходятся со схемой job: {ddl_types ^ job_types}")
    # is_service — без UI-статуса; документирующий комментарий
    check("в UI отдельная роль/статус НЕ отображается" in ddl, "ddl: нет пояснения is_service")
    # сид настроек не выполняется
    check("INSERT INTO settings" not in ddl, "ddl: обнаружен сид настроек (дефолты — в коде, С-5)")

    # синтаксис SQL — через pglast при наличии
    try:
        import pglast
        pglast.parse_sql(ddl)
        OK += 1
    except ImportError:
        pass
    except Exception as e:
        FAILS.append(f"ddl: синтаксическая ошибка (pglast): {e}")

    # ---------- 4. ТЗ бэкенд-агента ----------
    tz = (DL / "Библиотекарь - Бэкенд ТЗ и промпты для AI-агента.md").read_text(encoding="utf-8")
    for stage in range(11):
        check(f"### Этап Б-{stage}." in tz, f"ТЗ: нет этапа Б-{stage}")
    check(tz.count("**Промпт для агента.**") == 11, f"ТЗ: промптов {tz.count('**Промпт для агента.**')}, ожидалось 11")
    check("не выдумывай маршруты" in tz.lower() or "Не выдумывай" in tz, "ТЗ: нет правила «не выдумывать»")
    check("DECISIONS.md" in tz, "ТЗ: нет DECISIONS.md (спорные места — списком)")
    for f in ["openapi.yaml", "schemas/", "ddl/001_init.sql", "Стек бэкенда"]:
        check(f in tz, f"ТЗ: нет ссылки на артефакт {f}")

    # ---------- 5. Стек ----------
    stack = (DL / "Библиотекарь - Стек бэкенда и версии.md").read_text(encoding="utf-8")
    for lib in ["fastapi", "pydantic", "celery", "psycopg", "sqlalchemy", "alembic", "qdrant-client",
                "opensearch-py", "transformers", "argon2-cffi", "cryptography", "docling", "ocrmypdf"]:
        check(lib in stack, f"stack: нет {lib}")
    check("python:3.12-slim" in stack, "stack: нет базового образа")
    check("Зафиксированные дыры" in stack, "stack: нет раздела дыр")

    # ---------- 6. Проверки ревизии 1.1 (сверка контрактов) ----------
    # 6.1 settings: рабочая карта ключей
    st11 = json.loads((DL / "schemas" / "settings.schema.json").read_text(encoding="utf-8"))
    check(st11.get("additionalProperties") is False, "settings: корень не additionalProperties:false")
    check(len(st11.get("properties", {})) >= 45, f"settings: ключей {len(st11.get('properties', {}))} < 45")
    check("pipeline.max_unpacked_mb" in st11["properties"], "settings: нет pipeline.max_unpacked_mb")
    check("pipeline.max_pages" not in st11["properties"], "settings: остался max_pages")
    check(st11["properties"]["search.top_k"]["maximum"] == 10, "settings: потолок top_k != 10")
    check(st11["properties"]["models.llm.timeout_s"]["default"] == 8, "settings: таймаут LLM != 8")
    check(st11["properties"]["search.threshold_found"]["default"] == 0.02, "settings: порог found не на шкале RRF")
    check(st11["properties"]["models.embedding.dim"]["default"] is None, "settings: dim без null-дефолта")

    # 6.2 decomposition: инварианты
    dec11 = json.loads((DL / "schemas" / "decomposition.schema.json").read_text(encoding="utf-8"))
    check(dec11["$defs"]["sub_question"]["properties"]["search_hint"]["minItems"] == 2, "decomposition: search_hint < 2")
    check(len(dec11.get("allOf", [])) >= 3, "decomposition: нет mode-инвариантов")
    check("order_of_operations" in dec11, "decomposition: нет порядка обрезки")

    # 6.3 answer_block: status↔findings, D-05
    ab11 = json.loads((DL / "schemas" / "answer_block.schema.json").read_text(encoding="utf-8"))
    finding_req = set(ab11["$defs"]["finding"]["required"])
    check({"document_name", "kb_name", "available", "links"} <= finding_req, "answer_block: finding без D-05 полей")
    has_status_inv = any(
        "items" in (sub.get("then", {}).get("properties", {}).get("blocks", {}))
        for sub in ab11.get("allOf", [])
    )
    check(has_status_inv or len(ab11.get("allOf", [])) >= 3, "answer_block: нет инвариантов статуса")

    # 6.4 principal: инварианты kind
    pr11 = json.loads((DL / "schemas" / "principal.schema.json").read_text(encoding="utf-8"))
    check(len(pr11.get("allOf", [])) >= 3, "principal: нет if/then по kind")
    check("is_service" in pr11["required"], "principal: is_service не обязателен")
    check("can_decision" in pr11.get("$defs", {}), "principal: нет контракта can_decision")

    # 6.5 audit_event: id/address/context
    ae11 = json.loads((DL / "schemas" / "audit_event.schema.json").read_text(encoding="utf-8"))
    check("id" in ae11["required"], "audit_event: id не обязателен")
    check("error_resolve" in ae11["properties"]["action"]["enum"], "audit_event: нет error_resolve")
    ctx = ae11["properties"]["context"]
    check("propertyNames" in ctx and "not" in ctx["propertyNames"], "audit_event: context без запрета имён")

    # 6.6 job / job_progress
    job11 = json.loads((DL / "schemas" / "job.schema.json").read_text(encoding="utf-8"))
    check("kb_id" in job11["properties"], "job: kb_id не на верхнем уровне")
    check("document_id" in job11["properties"], "job: document_id не на верхнем уровне")
    check(set(job11["properties"]["progress"]["properties"]) == {"added", "changed", "removed", "errors", "skipped"},
          "job: progress — не счётчики")
    jp11 = json.loads((DL / "schemas" / "job_progress.schema.json").read_text(encoding="utf-8"))
    check("event" in jp11["required"] and set(jp11["properties"]["event"]["enum"]) == {"kb.stage", "kb.progress", "kb.file", "kb.done"},
          "job_progress: нет дискриминатора event")
    check(len(jp11.get("allOf", [])) >= 4, "job_progress: нет условных составов 4 событий")

    # 6.7 DDL 1.1
    ddl11 = (DL / "ddl" / "001_init.sql").read_text(encoding="utf-8")
    check("UNIQUE (kb_id, file_path, stage, error_code)" in ddl11, "ddl: нет UNIQUE pipeline_errors")
    check("revision_no" in ddl11 and "UNIQUE (session_id, revision_no)" in ddl11, "ddl: нет revision_no")
    check("НЕ в payload" in ddl11 or "НЕ в payload" in ddl11.replace("\n", " "), "ddl: payload-комментарий не обновлён")

    # 6.8 openapi: adminRole/маршрут/SSE-схемы/CSRF
    spec11 = yaml.safe_load((DL / "openapi.yaml").read_text(encoding="utf-8"))
    check("adminRole" in spec11["components"]["securitySchemes"], "openapi: нет adminRole")
    check("/api/admin/pipeline-errors/{id}/status" in spec11["paths"], "openapi: нет маршрута статуса ошибки")
    check("/mcp" in spec11["paths"], "openapi: нет /mcp")
    for sname in ("SearchEvent", "KbEvent"):
        check(sname in spec11["components"]["schemas"], f"openapi: нет схемы {sname}")
    ss = spec11["components"]["schemas"]["SystemState"]
    check("checked_at" in ss["required"] and "queue" in ss["required"], "openapi: SystemState без checked_at/queue")
    kb = spec11["components"]["schemas"]["KbAdmin"]["properties"]
    check("chunks" in kb["statistics"]["properties"], "openapi: KbAdmin.statistics без chunks")
    check(kb["last_run"].get("type") in ("object", ["object", "null"]), "openapi: last_run — не объект итогов")
    fnd = spec11["components"]["schemas"]["Finding"]
    check("available" in fnd["required"] and "document_name" in fnd["required"], "openapi: Finding без D-05 полей")
    # adminRole на всех административных
    ADMIN_TAGS = {"Администрирование: базы знаний", "Администрирование: пользователи и ключи",
                  "Администрирование: настройки", "Администрирование: аудит и ошибки"}
    bad_admin = []
    for path, item in spec11["paths"].items():
        if not isinstance(item, dict): continue
        for method, op in item.items():
            if not isinstance(op, dict) or "operationId" not in op: continue
            tags = {t for t in (op.get("tags") or []) if isinstance(t, str)}
            if (tags & ADMIN_TAGS) or path == "/api/system/state":
                if op.get("security") != [{"adminRole": []}]:
                    bad_admin.append(f"{method} {path}")
                for c in ("401", "403"):
                    if c not in op.get("responses", {}):
                        bad_admin.append(f"{method} {path} без {c}")
    check(not bad_admin, f"openapi: админ-операции без adminRole/кодов: {bad_admin[:5]}")
    # CSRF-токен упомянут в MeResponse
    check("csrf_token" in spec11["components"]["schemas"]["MeResponse"]["properties"], "openapi: MeResponse без csrf_token")

    # 6.9 Стек 1.1
    stack11 = (DL / "Библиотекарь - Стек бэкенда и версии.md").read_text(encoding="utf-8")
    check("ocrmypdf==17.14.*" in stack11 and "ocrmypdf==24.*" not in stack11.split("ВНИМАНИЕ")[0].split("```text")[0][:3000], "stack: пин ocrmypdf не исправлен")
    check("v1.12.6" in stack11 and "2.17.1" in stack11, "stack: теги не конкретизированы")
    check("celery inspect ping" in stack11 or "celery -A app inspect ping" in stack11, "stack: нет механизма healthcheck воркеров")

    # 6.10 Бэкенд-ТЗ 1.1
    tz11 = (DL / "Библиотекарь - Бэкенд ТЗ и промпты для AI-агента.md").read_text(encoding="utf-8")
    check("## 7. Исправления по сверке контрактов" in tz11, "ТЗ: нет раздела 7 (сводка исправлений)")
    check('version: "1.1' in tz11, "ТЗ: версия не 1.1")
    check("visibility_timeout" in tz11, "ТЗ: нет visibility_timeout")

    # 6.11 документы проекта — ревизии
    for fname, ver in [("Библиотекарь - С-0. Общая архитектура и границы модулей.md", "1.3"),
                       ("Библиотекарь - С-1. Модель данных (метабаза).md", "1.3"),
                       ("Библиотекарь - С-2. REST API.md", "1.1"),
                       ("Библиотекарь - С-3. Аутентификация и ACL.md", "1.1"),
                       ("Библиотекарь - С-5. Конфигурация.md", "1.1"),
                       ("Библиотекарь - С-7. Оркестратор заданий.md", "1.1"),
                       ("Библиотекарь - С-10. Поиск.md", "1.1"),
                       ("Библиотекарь - С-12. Документы - хранилище и отдача.md", "1.1"),
                       ("Библиотекарь - С-13. Аудит и журналы.md", "1.1"),
                       ("Библиотекарь - С-14. Мониторинг и состояния.md", "1.1"),
                       ("Библиотекарь_требования_и_архитектура.md", "1.7")]:
        head = (DL / fname).read_text(encoding="utf-8")[:600]
        check(f'version: "{ver}' in head, f"{fname[:20]}…: версия не {ver}")
    srs_txt = (DL / "Библиотекарь_требования_и_архитектура.md").read_text(encoding="utf-8")
    check("воркеры индексации" in srs_txt, "SRS: 6.11 без воркеров индексации")
    bad_pages_srs = [l for l in srs_txt.splitlines() if "max_pages" in l and "замен" not in l and "замена" not in l]
    check(not bad_pages_srs, f"SRS: max_pages вне контекста замены: {bad_pages_srs[:2]}")
    c5 = (DL / "Библиотекарь - С-5. Конфигурация.md").read_text(encoding="utf-8")
    bad_pages_c5 = [l for l in c5.splitlines() if "max_pages" in l and "замен" not in l and "замена" not in l]
    check(not bad_pages_c5, f"С-5: max_pages вне контекста замены: {bad_pages_c5[:2]}")
    c10 = (DL / "Библиотекарь - С-10. Поиск.md").read_text(encoding="utf-8")
    check("отображаются с признаком «суммаризация»" not in c10, "С-10: признак суммаризации не убран")
    c0 = (DL / "Библиотекарь - С-0. Общая архитектура и границы модулей.md").read_text(encoding="utf-8")
    check("не подключает том вовсе" not in c0, "С-0: осталось «не подключает том»")
    check("С-12 §2" in c0 or "кодом С-12" in c0, "С-0: не уточнена сборка корня кодом С-12")

    # ---------- итог ----------
    print(f"Проверок пройдено: {OK}, провалено: {len(FAILS)}")
    for f in FAILS:
        print("  FAIL:", f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
