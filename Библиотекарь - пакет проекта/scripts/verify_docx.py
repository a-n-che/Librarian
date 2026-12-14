#!/usr/bin/env python3
"""Верификация итогового документа: структура, таблицы, изображения, плейсхолдеры."""
import os
import re
import sys

import docx

# Путь задаётся переменной SPEC_DOCX, по умолчанию — файл в download/.
PATH = os.environ.get("SPEC_DOCX", "/home/z/my-project/download/Библиотекарь_требования_и_архитектура.docx")

BAD_PATTERNS = ["XXX", "TODO", "待补充", "【", "____", "undefined", "NaN", "LPM", "choice движка"]


def iter_cell_text(d):
    for t in d.tables:
        for row in t.rows:
            for c in row.cells:
                yield c.text
    for p in d.paragraphs:
        yield p.text
    for s in d.sections:
        for hf in (s.header, s.footer):
            for p in hf.paragraphs:
                yield p.text


def main():
    d = docx.Document(PATH)

    headings = [p for p in d.paragraphs if p.style.name.startswith("Heading")]
    h1 = [p.text for p in headings if p.style.name == "Heading 1"]
    h2 = [p.text for p in headings if p.style.name == "Heading 2"]

    print("H1 (разделы):")
    for t in h1:
        print("  -", t)
    print(f"Всего заголовков: {len(headings)} (H1: {len(h1)}, H2: {len(h2)})")
    print(f"Таблиц верхнего уровня: {len(d.tables)}")
    print(f"Встроенных изображений: {len(d.inline_shapes)}")

    full = "\n".join(iter_cell_text(d))
    print(f"Объём текста: {len(full.split())} слов, {len(full)} символов")

    found = {pat: full.count(pat) for pat in BAD_PATTERNS if full.count(pat)}
    if found:
        print("!! НАЙДЕНЫ ПЛЕЙСХОЛДЕРЫ/МУСОР:", found)
        return 1
    print("Плейсхолдеры и артефакты: не найдены")

    # Маркеры Markdown в тексте
    md = re.findall(r"(\*\*|^#|\|---)", full, re.M)
    if md:
        print("!! Маркеры Markdown в тексте:", md[:5])
        return 1
    print("Маркеры Markdown: не найдены")

    # Ожидаемые ключевые объекты
    must_have = [
        "10. Открытые вопросы и решения согласования", "10.1. Реестр вопросов", "Q-01", "Q-34", "Q-35",
        "Приложение А", "FR-55", "FR-64", "FR-65", "FR-66", "FR-67", "FR-61", "FR-19", "FR-27", "FR-37", "FR-38", "NFR-14",
        "STRIDE", "Анонимный пользователь", "Доступно всем", "Подобрать автоматически", "Таблица 23", "Рисунок 3", "md.zip",
        "MCP", "Qdrant", "OpenSearch", "Vue", "Transformers", "2.6. История изменений документа",
        "Решение по итогам согласования:",
    ]
    missing = [m for m in must_have if m not in full]
    if missing:
        print("!! ОТСУТСТВУЮТ:", missing)
        return 1
    print(f"Ключевые маркеры присутствуют ({len(must_have)} из {len(must_have)})")
    n_decisions = full.count("Решение по итогам согласования:")
    if n_decisions != 33:
        print(f"!! вопросов с решениями {n_decisions}, ожидается 33")
        return 1
    print("Решений по итогам согласования: 33 стандартных из 35 (Q-14 — без ответа; Q-35 закрыт отказом от XLSX)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
