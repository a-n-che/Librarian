#!/usr/bin/env python3
"""Проверка «С-1. Модель данных (метабаза)»: структура, таблицы, маркеры."""
import re
import sys
from pathlib import Path

MD = Path("/home/z/my-project/download/Библиотекарь - С-1. Модель данных (метабаза).md")


def main() -> int:
    text = MD.read_text(encoding="utf-8")
    lines = text.splitlines()
    issues = []

    # 1. Фронтметтер
    if not text.startswith("---\n"):
        issues.append("нет YAML-фронтметтера")
    for key in ("title:", "type: architecture", "date:", "version:", "basis:", "tags:"):
        if key not in text[:1000]:
            issues.append(f"во фронтметтере нет {key}")

    # 2. Заголовки — шаблон документа модуля из С-0 (раздел 8)
    h2 = [l[3:] for l in lines if l.startswith("## ")]
    expect_h2 = [
        "1. Назначение и границы",
        "2. Контракты",
        "3. Внутренняя архитектура",
        "4. Модель данных: таблицы метабазы",
        "5. Модель ошибок и деградации",
        "6. Открытые вопросы подэтапа",
        "7. Проверки приёмки",
    ]
    print(f"H2: {len(h2)}")
    if h2 != expect_h2:
        issues.append(f"H2 не совпадают с шаблоном С-0: {h2}")

    # 3. Таблицы 1–24 пронумерованы подряд
    tables = re.findall(r"\*\*Таблица (\d+)\.", text)
    if tables != [str(i) for i in range(1, 25)]:
        issues.append(f"порядок таблиц нарушен: {tables}")
    print(f"таблиц: {len(tables)} (ожидалось 24)")

    # 4. ER-диаграмма mermaid
    if "```mermaid" not in text or "erDiagram" not in text or text.count("```") % 2 != 0:
        issues.append("нет mermaid erDiagram или непарные fence")

    # 5. Все 13 таблиц БД описаны
    for t in ("users", "api_keys", "knowledge_bases", "kb_permissions", "documents",
              "chunks", "jobs", "audit_log", "search_sessions", "search_revisions",
              "settings", "pipeline_errors", "metrics_counters"):
        if f"**Таблица " not in text or t not in text:
            issues.append(f"нет таблицы БД {t}")
    # по одной таблице-описанию на сущность: 13 заголовков таблиц данных
    data_tables = re.findall(r"\*\*Таблица \d+\. (\w+) —", text)
    expect_db = ["users", "api_keys", "knowledge_bases", "kb_permissions", "documents",
                 "chunks", "jobs", "audit_log", "search_sessions", "search_revisions",
                 "settings", "pipeline_errors", "metrics_counters"]
    if data_tables != expect_db:
        issues.append(f"таблицы БД не совпадают: {data_tables}")
    print(f"таблиц БД: {len(data_tables)} (ожидалось 13)")

    # 6. Ключевые маркеры
    must = [
        # сущности и решения
        "UUIDv7", "мастер-тек", "ON DELETE", "CHECK",
        # требования и решения
        "FR-15", "FR-40", "FR-61", "FR-62", "FR-63", "NFR-7", "NFR-9", "Q-22",
        "Q-25", "Q-35", "D-06", "D-17", "U-06", "U-08", "Б-1", "Б-2-О",
        "180 дней", "90 дней", "10 млн", "100 тыс.",
        # статусы
        "READY_WITH_ERRORS", "QUEUED_RETRY", "MISSING", "SKIPPED",
        # задания очистки
        "CLEANUP_HISTORY", "CLEANUP_AUDIT", "CLEANUP_INDEX_ORPHANS",
        # контракты и связи с С-0
        "СВ-7", "idempotency_key", "key_lookup", "answer_snapshot", "heading_chain",
        "fail secure", "СВ-2", "СВ-3",
    ]
    miss = [m for m in must if m not in text]
    if miss:
        issues.append(f"отсутствуют маркеры: {miss}")

    # 7. Владение: С-2 … С-14 упоминаются в таблице 1
    for i in range(2, 15):
        if f"С-{i}" not in text:
            issues.append(f"в владении/контрактах нет С-{i}")

    # 8. Мусор и черновые пометки
    garbage = ("TODO", "XXX", "【", "<!-- ЧАСТЬ", "? —", "Hmm", "Let me",
               "I'm not sure", "I'll ", "wait — FR", "…  ", "версиией")
    for pat in garbage:
        if pat in text:
            issues.append(f"мусор: {pat!r}")

    print("СТРУКТУРА:", "OK" if not issues else "ПРОБЛЕМЫ")
    for i in issues:
        print(f"  !! {i}")
    return 0 if not issues else 1


if __name__ == "__main__":
    sys.exit(main())
