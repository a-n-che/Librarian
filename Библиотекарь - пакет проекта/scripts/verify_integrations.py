#!/usr/bin/env python3
"""Проверка справочника интеграций: структура + сверка состава с источниками истины.

Источники истины: С-0 (сервисы Compose, таблица 5), С-8 (инструменты конвертации),
С-11 (модели и режимы), С-7 (каркас очереди). При изменении источников обновить EXPECT_*.
"""
import re
import sys
from pathlib import Path

DL = Path("/home/z/my-project/download")
DOC = DL / "Библиотекарь - Интеграции: приложения и компоненты.md"

# Состав, который обязан сходиться с источниками истины.
EXPECT_SERVICES = [  # С-0, таблица 5
    "librarian-app", "librarian-convert", "librarian-index",
    "valkey", "postgres", "qdrant", "opensearch",
]
EXPECT_CONVERT_TOOLS = [  # С-8, таблицы 3–4 (состав зафиксирован СВ-8)
    "pandoc", "Docling", "OCRmyPDF", "ddjvu",
    "Tesseract", "Ghostscript", "tessdata", "docling", "ocrmypdf",
]
EXPECT_MODELS = [  # С-11, таблицы 3–5
    "bge-m3", "Transformers", "Ollama", "vLLM",
]
EXPECT_PY = [  # раздел 8 спецификации, С-2, С-7, С-3, СВ-8
    "FastAPI", "Pydantic", "Celery", "argon2id", "AES-256-GCM",
    "HMAC-SHA256", "psycopg", "redis-py", "Alembic",
    "DocumentConverter", "ocrmypdf.ocr",
]
EXPECT_EXTERNAL = [  # Q-решения, С-4, FR-8
    "обратный прокси", "cron + curl", "MCP-клиент", "pg_dump", "llama.cpp",
]
EXPECT_DEFERRED = [  # СВ-2, СВ-4, СВ-7, FR-54, П-03
    "Графовая база", "Prometheus", "rate limiting", "pgvector", "Кэш декомпозиции",
]
FORBIDDEN = ["MinerU", "x2t", "Dramatiq"]  # исключены из состава (СВ-8, С-7); в справочнике их быть не должно
H2 = [
    "1. Уровни интеграции",
    "2. Отдельные контейнеры: сервисы Docker Compose",
    "3. Инструменты конвертации в образе воркеров",
    "4. Модели в образах",
    "5. Модули Python: интеграция через библиотеки",
    "6. Внешние и опциональные интеграции",
    "7. За пределами первой версии",
    "8. Сверка и поддержание списка",
]
GARBAGE = ("TODO", "XXX", "【", "<!-- ЧАСТЬ", "? —", "Hmm", "Let me", "I'll", "I'm")


def rows_of(text: str, header: str) -> list[str]:
    """Строки таблицы, следующей за заголовком «**header**» (допускаются пустые строки)."""
    m = re.search(re.escape(header) + r"[^\n]*\n(?:\n*)((?:\|[^\n]*\n)+)", text)
    return m.group(1).strip().splitlines() if m else []


def main() -> int:
    text = DOC.read_text(encoding="utf-8")
    c0 = (DL / "Библиотекарь - С-0. Общая архитектура и границы модулей.md").read_text(encoding="utf-8")
    c8 = (DL / "Библиотекарь - С-8. Конвейер конвертации.md").read_text(encoding="utf-8")
    c11 = (DL / "Библиотекарь - С-11. Шлюз моделей.md").read_text(encoding="utf-8")
    issues = []

    # структура
    h2 = [l[3:] for l in text.splitlines() if l.startswith("## ")]
    if h2 != H2:
        issues.append(f"H2 не совпадают: {h2}")
    nums = re.findall(r"\*\*Таблица (\d+)\.", text)
    if nums != [str(i) for i in range(1, 9)]:
        issues.append(f"нумерация таблиц: {nums} (ожидалось 1..8)")
    if text.count("```mermaid") < 1:
        issues.append("нет mermaid-диаграммы")
    for key in ("title:", "type: architecture", "version:", "date:", "basis:", "tags:"):
        if key not in text[:1300]:
            issues.append(f"во фронтметтере нет {key}")
    for pat in GARBAGE:
        if pat in text:
            issues.append(f"мусор: {pat!r}")

    # состав контейнеров: таблица 2 документа — ровно 7 строк-сервисов, имена из С-0
    t2 = rows_of(text, "**Таблица 2. Сервисы Compose")
    names = [r.split("|")[1].strip() for r in t2[2:]] if len(t2) > 2 else []
    if sorted(names) != sorted(EXPECT_SERVICES):
        issues.append(f"таблица 2 — состав сервисов: {names}")
    for svc in EXPECT_SERVICES:
        if f"| {svc} |" not in c0:
            issues.append(f"С-0: нет сервиса {svc}")
    # инструменты и модели — в документе и в источниках
    for src, items, label in ((c8, EXPECT_CONVERT_TOOLS, "С-8"),
                              (c11, EXPECT_MODELS, "С-11")):
        for item in items:
            if item not in text:
                issues.append(f"нет компонента {item!r}")
            if item not in src:
                issues.append(f"{label}: нет {item!r} — обновить список сверки")
    for group in (EXPECT_PY, EXPECT_EXTERNAL, EXPECT_DEFERRED):
        for item in group:
            if item not in text:
                issues.append(f"нет упоминания {item!r}")
    for bad in FORBIDDEN:
        if bad in text:
            issues.append(f"исключённый компонент присутствует: {bad}")

    # ссылки на решения
    for ref in ("СВ-1", "СВ-2", "СВ-4", "СВ-6", "СВ-7", "СВ-8", "Q-08", "Q-10", "Q-11",
                "Q-12", "Q-15", "Q-17", "Q-30", "Q-31", "Q-35", "NFR-6", "NFR-9",
                "NFR-11", "FR-13", "FR-19", "FR-22", "FR-26", "FR-53", "FR-54"):
        if ref not in text:
            issues.append(f"нет ссылки на решение {ref}")

    print("Интеграции: таблиц 8,", "OK" if not issues else "ПРОБЛЕМЫ")
    for i in issues:
        print(f"  !! {i}")
    print("ИТОГ:", "OK" if not issues else f"{len(issues)} проблем")
    return 0 if not issues else 1


if __name__ == "__main__":
    sys.exit(main())
