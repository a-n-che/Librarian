#!/usr/bin/env python3
"""Проверка «С-0. Общая архитектура и границы модулей»: структура, таблицы, маркеры."""
import re
import sys
from pathlib import Path

MD = Path("/home/z/my-project/download/Библиотекарь - С-0. Общая архитектура и границы модулей.md")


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

    # 2. Заголовки
    h2 = [l[3:] for l in lines if l.startswith("## ")]
    expect_h2 = [
        "1. Назначение и принятые решения",
        "2. Карта модулей и правила границ",
        "3. Модель процессов",
        "4. Развёртывание в Docker Compose",
        "5. Внутренние контракты",
        "6. Сквозная безопасность",
        "7. Расширяемость (СВ-4)",
        "8. Шаблон документа модуля и Definition of Done",
        "9. Передача в следующие подэтапы",
    ]
    print(f"H2: {len(h2)}")
    if h2 != expect_h2:
        issues.append(f"H2 не совпадают: {h2}")
    for s in ("### 2.1 ", "### 2.2 ", "### 2.3 ", "### 2.4 "):
        if not any(l.startswith(s) for l in lines):
            issues.append(f"нет подраздела {s.strip()}")

    # 3. Таблицы 1–10 присутствуют и пронумерованы подряд
    for i in range(1, 11):
        if f"**Таблица {i}." not in text:
            issues.append(f"нет таблицы {i}")
    tables = re.findall(r"\*\*Таблица (\d+)\.", text)
    if tables != [str(i) for i in range(1, 11)]:
        issues.append(f"порядок таблиц нарушен: {tables}")
    print(f"таблиц: {len(tables)} (ожидалось 10)")

    # 4. Mermaid-карта
    if "```mermaid" not in text or text.count("```") % 2 != 0:
        issues.append("нет mermaid-карты или непарные fence")
    for node in ("С-2", "С-3", "С-4", "С-5", "С-6", "С-7", "С-8", "С-9", "С-10",
                 "С-11", "С-12", "С-13", "С-14", "Valkey", "PostgreSQL",
                 "Qdrant", "OpenSearch", "Графовая БД"):
        if node not in text:
            issues.append(f"нет узла {node}")

    # 5. Ключевые маркеры
    must = [
        # решения
        "СВ-1", "СВ-2", "СВ-3", "СВ-4", "СВ-5", "СВ-6",
        # процессы и сервисы
        "один процесс", "worker-convert", "worker-index", "librarian-app",
        "librarian-convert", "librarian-index", "frontend", "backend", "worker-net",
        # контракты
        "Блок ответа", "Событие аудита", "Событие прогресса", "Канал индексации",
        "Шлюз моделей", "Конвертер", "Схема настроек", "Health-контракт",
        "semver", "JSON Schema",
        # безопасность
        "fail secure", "NFKC", "SameSite", "маскирование", "CSP", "NFR-9", "NFR-11",
        # расширяемость
        "пере-абстрагирования", "pgvector",
        # требования и решения
        "FR-14", "FR-15", "FR-54", "FR-66", "FR-67", "Q-02", "Q-10", "Q-11", "Q-12",
        "Q-27", "Q-31", "D-02", "Q-29", "7.4", "7.2",
        "md.zip", "NFR-1", "NFR-2",
    ]
    miss = [m for m in must if m not in text]
    if miss:
        issues.append(f"отсутствуют маркеры: {miss}")

    # 6. Шаблон документа модуля: 7 пунктов
    for i in range(1, 8):
        if f"{i}. **" not in text:
            issues.append(f"нет пункта {i} шаблона документа модуля")
    for part in ("Definition of Done", "Библиотекарь - С-N. <Название модуля>.md"):
        if part not in text:
            issues.append(f"нет: {part}")

    # 7. Передача: все подэтапы С-1 … С-14 в таблице 10
    for i in range(1, 15):
        if f"| С-{i} |" not in text:
            issues.append(f"в таблице 10 нет С-{i}")

    # 8. Мусор и черновые пометки
    garbage = ("TODO", "XXX", "【", "<!-- ЧАСТЬ", "? —", "Hmm", "Let me",
               "I'm not sure", "I'll ", "wait — FR", "…  ")
    for pat in garbage:
        if pat in text:
            issues.append(f"мусор: {pat!r}")

    print("СТРУКТУРА:", "OK" if not issues else "ПРОБЛЕМЫ")
    for i in issues:
        print(f"  !! {i}")
    return 0 if not issues else 1


if __name__ == "__main__":
    sys.exit(main())
