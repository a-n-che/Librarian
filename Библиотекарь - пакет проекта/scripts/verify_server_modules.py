#!/usr/bin/env python3
"""Проверка «Этап 2: Сервер — разбивка на модули и подэтапы»: структура, подэтапы, вопросы."""
import re
import sys
from pathlib import Path

MD = Path("/home/z/my-project/download/Библиотекарь - Сервер: разбивка на модули и подэтапы.md")


def main() -> int:
    text = MD.read_text(encoding="utf-8")
    lines = text.splitlines()
    issues = []

    # 1. Фронтметтер
    if not text.startswith("---\n"):
        issues.append("нет YAML-фронтметтера")
    for key in ("title:", "type:", "date:", "version:", "basis:", "tags:"):
        if key not in text[:900]:
            issues.append(f"во фронтметтере нет {key}")

    # 2. Заголовки
    h2 = [l[3:] for l in lines if l.startswith("## ")]
    h3 = [l[4:] for l in lines if l.startswith("### ")]
    expect_h2 = [
        "1. Исходная позиция",
        "2. Список заказчика и полнота покрытия",
        "3. Три «оставшиеся» функции: включить или выделить",
        "4. Карта модулей",
        "5. Реестр модулей",
        "6. Подэтапы проработки",
        "7. Порядок и параллельность",
        "8. Решения по открытым вопросам (СВ-1 … СВ-6, закрыты 29.11.2026)",
    ]
    print(f"H2: {len(h2)}")
    if h2 != expect_h2:
        issues.append(f"H2 не совпадают: {h2}")
    stages = [h for h in h3 if h.startswith("С-")]
    if len(stages) != 15:
        issues.append(f"подэтапов {len(stages)} вместо 15")
    for i, h in enumerate(stages):
        if not h.startswith(f"С-{i}. "):
            issues.append(f"подэтап {i}: «{h}» нарушает порядок")
    print(f"подэтапов: {len(stages)} (ожидалось 15); H3 всего: {len(h3)}")

    # 3. Подразделы 2.x и 3.x
    for s in ("### 2.1 ", "### 2.2 ", "### 3.1 ", "### 3.2 ", "### 3.3 "):
        if not any(l.startswith(s) for l in lines):
            issues.append(f"нет подраздела {s.strip()}")

    # 4. Состав каждого подэтапа
    for part in ("**Цель.**", "**Прорабатываем.**", "**Результат.**", "**Зависимости.**"):
        if text.count(part) < 15:
            issues.append(f"«{part}» встречается {text.count(part)} раз вместо 15")
    for m in re.finditer(r"^### (С-\d+\. .+)$", text, re.M):
        seg = m.group(0)
        nxt = text.find("\n### ", m.end())
        blk = text[m.start() : nxt if nxt != -1 else len(text)]
        for part in ("**Цель.**", "**Прорабатываем.**", "**Результат.**", "**Зависимости.**"):
            if part not in blk:
                issues.append(f"{m.group(1)[:6]}: нет {part}")

    # 5. Mermaid-карта и узлы
    if "```mermaid" not in text or text.count("```") % 2 != 0:
        issues.append("нет mermaid-карты или непарные fence")
    for node in ("С-2", "С-3", "С-4", "С-5", "С-6", "С-7", "С-8", "С-9", "С-10",
                 "С-11", "С-12", "С-13", "С-14", "PostgreSQL", "Qdrant", "OpenSearch"):
        if node not in text:
            issues.append(f"нет узла {node}")

    # 6. Ключевые маркеры
    must = [
        "FR-16", "FR-18", "FR-24", "FR-26", "FR-36", "FR-37", "FR-51", "FR-54", "FR-55",
        "FR-61", "FR-62", "FR-63", "FR-64", "FR-65", "FR-66", "FR-67", "D-02", "D-06",
        "D-17", "Q-07", "Q-11", "Q-12", "Q-15", "Q-16", "Q-17", "Q-21", "Q-22", "Q-27",
        "Q-29", "Q-35", "Б-1", "Б-2-О", "Б-4", "П-01", "П-02", "U-05", "U-06", "U-08",
        "0.7", "0.3", "RRF", "md.zip", "streamable HTTP", "Точка входа", "Valkey",
        "Celery", "bge-m3", "180 дней", "СВ-8",
        "«Доступно всем»", "идемпотент", "санитизация", "NFR-8", "NFR-11",
    ]
    miss = [m for m in must if m not in text]
    if miss:
        issues.append(f"отсутствуют маркеры: {miss}")
    for bad in ("MinerU", "Dramatiq", "x2t"):
        if bad in text:
            issues.append(f"исключённый компонент присутствует: {bad}")

    # 7. Вопросы СВ-1…СВ-6
    for i in range(1, 7):
        if f"СВ-{i}" not in text:
            issues.append(f"нет вопроса СВ-{i}")

    # 8. Мусор и черновые пометки (включая случайные английские черновики)
    garbage = ("TODO", "XXX", "【", "<!-- К ПРОДОЛЖЕНИЮ", "? —", "…)  ", "…  ",
                "Hmm", "Let me", "I'm not sure", "I'll ", "wait — FR")
    for pat in garbage:
        if pat in text:
            issues.append(f"мусор: {pat!r}")

    print("СТРУКТУРА:", "OK" if not issues else "ПРОБЛЕМЫ")
    for i in issues:
        print(f"  !! {i}")
    return 0 if not issues else 1


if __name__ == "__main__":
    sys.exit(main())
