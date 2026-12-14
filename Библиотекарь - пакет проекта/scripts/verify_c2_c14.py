#!/usr/bin/env python3
"""Проверка документов С-2 … С-14: шаблон раздела 8 С-0, нумерация таблиц, маркеры."""
import re
import sys
from pathlib import Path

DL = Path("/home/z/my-project/download")

# H2 по шаблону С-0 (раздел 8); для сквозных слоёв С-13/С-14 раздел 4 назван «Модель данных слоя».
H2_MODULES = [
    "1. Назначение и границы",
    "2. Контракты",
    "3. Внутренняя архитектура",
    "4. Модель данных модуля",
    "5. Модель ошибок и деградации",
    "6. Открытые вопросы подэтапа",
    "7. Проверки приёмки",
]
H2_LAYER = H2_MODULES[:3] + ["4. Модель данных слоя"] + H2_MODULES[4:]

CONFIG = {
    "С-2": {
        "file": "Библиотекарь - С-2. REST API.md",
        "tables": 9,
        "must": ["FR-53", "FR-55", "FR-65", "FR-34", "FR-40", "FR-66", "FR-36",
                 "/api/search", "/api/admin/settings", "/api/system/state",
                 "/api/openapi.json", "/mcp", "SSE", "CSP", "stream=false",
                 "SameSite", "CSRF", "D-02", "Q-10", "Q-28", "413", "503",
                 "search.framework", "kb.progress", "/api/documents/md/{id}/"],
    },
    "С-3": {
        "file": "Библиотекарь - С-3. Аутентификация и ACL.md",
        "tables": 10,
        "must": ["FR-61", "FR-62", "FR-65", "FR-66", "NFR-9", "U-08", "U-15", "U-06",
                 "argon2id", "AES-256-GCM", "lbk-", "key_lookup", "HMAC", "is_service",
                 "must_change_password", "full_name", "12 часов", "30 дней",
                 "5 неудачных", "15 минут", "fail secure", "Q-10", "Q-24",
                 "can(kb_id)", "СВ-6"],
    },
    "С-4": {
        "file": "Библиотекарь - С-4. MCP-сервер.md",
        "tables": 6,
        "must": ["FR-51", "FR-53", "FR-60", "FR-31", "Q-27", "Q-29", "СВ-5", "СВ-6",
                 "librarian_search", "librarian_list_kbs", "librarian_get_document",
                 "/mcp", "stream=false", "6.10", "mcp.enabled", "mcp_calls",
                 "refinement"],
    },
    "С-5": {
        "file": "Библиотекарь - С-5. Конфигурация.md",
        "tables": 12,
        "must": ["D-17", "D-03", "D-08", "Б-1", "Б-5", "Q-25", "Q-16", "Q-09",
                 "Q-11", "Q-12", "Q-32", "U-11", "bge-m3", "search.top_k",
                 "models.llm.mode", "channels.summary.enabled",
                 "security.allow_anonymous_search", "pipeline.max_file_size_mb",
                 "settings.changed", "AES-256-GCM", "REINDEX_KB", "FR-26",
                 "FR-17", "FR-13", "FR-34", "«Проверить»", "rrf_k", "search.parent_weight"],
    },
    "С-6": {
        "file": "Библиотекарь - С-6. Менеджер баз знаний.md",
        "tables": 9,
        "must": ["FR-1", "FR-3", "FR-4", "FR-5", "FR-7", "FR-8", "FR-25", "FR-26",
                 "FR-62", "FR-32", "Q-07", "Q-22", "Б-4", "СВ-3",
                 "READY_WITH_ERRORS", "CLEANUP_INDEX_ORPHANS", "SCAN_KB",
                 "archive_size", "D-10", "D-09", "FR-15", "REINDEX_KB", "FR-18"],
    },
    "С-7": {
        "file": "Библиотекарь - С-7. Оркестратор заданий.md",
        "tables": 8,
        "must": ["Valkey", "Celery", "СВ-1", "FR-15", "FR-17", "FR-18",
                 "NFR-5", "acks_late", "outbox", "SCAN_KB", "CONVERT_FILE",
                 "INDEX_KB", "REPROCESS_FILE", "CLEANUP_HISTORY", "идемпотентн",
                 "10 000", "FR-16", "run_after", "NFR-2"],
    },
    "С-8": {
        "file": "Библиотекарь - С-8. Конвейер конвертации.md",
        "tables": 10,
        "must": ["pandoc", "Docling", "OCRmyPDF", "ddjvu", "DJVU", "XLSX",
                 "Python-модул", "DocumentConverter", "ocrmypdf.ocr",
                 "Tesseract", "tessdata", "Ghostscript", "СВ-8",
                 "FR-11", "FR-14", "FR-15", "FR-16", "FR-17", "FR-19", "Q-07",
                 "Q-17", "Q-18", "Q-21", "Q-35", "NFKC", "NFR-11", "INDEX_KB",
                 "UNSUPPORTED", "PROTECTED", "CORRUPTED", "TIMEOUT", "эталонн",
                 "FR-10", "FR-12", "FR-13"],
        "must_not": ["MinerU", "x2t"],
    },
    "С-9": {
        "file": "Библиотекарь - С-9. Индексатор.md",
        "tables": 10,
        "must": ["Q-16", "FR-21", "FR-22", "FR-23", "FR-25", "FR-26", "FR-20",
                 "FR-15", "Qdrant", "OpenSearch", "heading_chain", "record_type",
                 "SUMMARY", "CLEANUP_INDEX_ORPHANS", "косинусная", "8.3", "СВ-4",
                 "worker-index", "REINDEX_KB", "FR-35"],
    },
    "С-10": {
        "file": "Библиотекарь - С-10. Поиск.md",
        "tables": 10,
        "must": ["FR-30", "FR-31", "FR-32", "FR-33", "FR-34", "FR-36", "FR-37",
                 "FR-38", "RRF", "0.7", "0.3", "as_is", "search_hint", "kb_hints",
                 "NFR-1", "NFR-2", "Б-2-О", "D-05", "D-06", "D-15", "«ещё N»",
                 "«найдено также по подвопросу N»", "stream=false", "П-04", "П-02",
                 "«база обновляется»", "«уточнение не найдено»", "search_sessions",
                 "search_revisions"],
    },
    "С-11": {
        "file": "Библиотекарь - С-11. Шлюз моделей.md",
        "tables": 7,
        "must": ["Q-09", "Q-11", "Q-12", "bge-m3", "Transformers", "Ollama",
                 "as_is", "FR-31", "FR-23", "FR-21", "D-02", "llm_timeouts",
                 "llm_as_is", "«Проверить»", "8.4", "NFR-2", "7.2", "metrics_counters"],
    },
    "С-12": {
        "file": "Библиотекарь - С-12. Документы - хранилище и отдача.md",
        "tables": 8,
        "must": ["FR-19", "FR-34", "FR-40", "FR-42", "NFR-3", "NFR-10", "7.4",
                 "default-src 'none'", "#chunk-N", "оглавление", "санитизац",
                 "ETag", "Q-21", "Q-22", "FR-14", "FR-12", "FR-10",
                 "fileName.ext.md.zip", "style.css", "переименованием"],
    },
    "С-13": {
        "file": "Библиотекарь - С-13. Аудит и журналы.md",
        "tables": 9,
        "layer": True,
        "must": ["FR-63", "FR-16", "Q-25", "NFR-8", "180 дней", "audit_log",
                 "pipeline_errors", "REPROCESS_FILE", "key_show", "kb_publish",
                 "auth_denied", "undelivered_events", "stdout", "маскирован",
                 "ON CONFLICT", "FR-66", "U-08", "Q-18", "Q-20", "append-only"],
    },
    "С-14": {
        "file": "Библиотекарь - С-14. Мониторинг и состояния.md",
        "tables": 7,
        "layer": True,
        "must": ["FR-67", "D-02", "СВ-2", "metrics_counters", "«Недоступен»",
                 "«Требуется настройка»", "«Ограниченный режим»", "«Готов»",
                 "30 секунд", "раз в минуту", "queue_depth", "search_empty",
                 "UPSERT", "NFR-8", "«—»", "FR-66", "SELECT 1"],
    },
}

GARBAGE = ("TODO", "XXX", "【", "<!-- ЧАСТЬ", "? —", "Hmm", "Let me", "I'll", "I'm",
           "Три слоя:middleware")


def check_one(stage: str, cfg: dict) -> list[str]:
    path = DL / cfg["file"]
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    issues = []

    # фронтметтер и заголовок
    if not text.startswith("---\n"):
        issues.append("нет YAML-фронтметтера")
    for key in ("title:", "type: architecture", "version:", "date:", "basis:", "tags:"):
        if key not in text[:1200]:
            issues.append(f"во фронтметтере нет {key}")
    if cfg["stage_title"] not in text:
        issues.append("H1 не содержит название подэтапа")

    # H2 по шаблону С-0
    h2 = [l[3:] for l in lines if l.startswith("## ")]
    expect = H2_LAYER if cfg.get("layer") else H2_MODULES
    if h2 != expect:
        issues.append(f"H2 не совпадают с шаблоном: {h2}")

    # таблицы: нумерация подряд и количество
    nums = re.findall(r"\*\*Таблица (\d+)\.", text)
    expect_nums = [str(i) for i in range(1, cfg["tables"] + 1)]
    if nums != expect_nums:
        issues.append(f"нумерация таблиц: {nums} (ожидалось 1..{cfg['tables']})")

    # диаграммы и заборы кода
    if text.count("```mermaid") < 1:
        issues.append("нет mermaid-диаграммы")
    if text.count("```") % 2 != 0:
        issues.append("непарные заборы кода")

    # маркеры
    miss = [m for m in cfg["must"] if m not in text]
    if miss:
        issues.append(f"отсутствуют маркеры: {miss}")
    for bad in cfg.get("must_not", []):
        if bad in text:
            issues.append(f"исключённый компонент присутствует: {bad}")

    # связь с С-0 и соседями
    if "С-0" not in text:
        issues.append("нет ссылки на С-0")

    # мусор и черновые пометки
    for pat in GARBAGE:
        if pat in text:
            issues.append(f"мусор: {pat!r}")
    return issues


def main() -> int:
    total = 0
    for stage in sorted(CONFIG, key=lambda s: int(s.split("-")[1])):
        cfg = dict(CONFIG[stage])
        cfg["stage_title"] = f"подэтап {stage}"
        issues = check_one(stage, cfg)
        status = "OK" if not issues else "ПРОБЛЕМЫ"
        print(f"{stage} ({cfg['file']}): таблиц {cfg['tables']}, {status}")
        for i in issues:
            print(f"  !! {i}")
            total += 1
    print("ИТОГ:", "OK" if total == 0 else f"{total} проблем")
    return 0 if total == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
