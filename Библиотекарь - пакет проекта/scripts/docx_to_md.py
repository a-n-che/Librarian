#!/usr/bin/env python3
"""Конвертация итогового .docx в Markdown для Obsidian.

Особенности выхода:
- YAML-фронтметтер (properties) с тегами;
- оглавление внутренними ссылками [[#Заголовок]];
- GFM-таблицы;
- три диаграммы — блоками Mermaid (Obsidian рендерит нативно), файл автономен.
Обрабатывается только тело документа (от «1. Резюме»); обложка и оглавление docx не переносятся.
"""
import os
import sys
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

# Пути задаются переменными SPEC_DOCX и SPEC_MD (промежуточная сборка в build/), по умолчанию — download/.
SRC = Path(os.environ.get("SPEC_DOCX", "/home/z/my-project/download/Библиотекарь_требования_и_архитектура.docx"))
DST = Path(os.environ.get("SPEC_MD", "/home/z/my-project/download/Библиотекарь_требования_и_архитектура.md"))

MERMAID_ARCH = """flowchart TD
    subgraph L1["1. Клиенты"]
        B["Веб-браузер: поиск, создание БЗ, администрирование"]
        MC["MCP-клиент: IDE и ИИ-агенты"]
        RC["REST-клиенты: скрипты и интеграции"]
    end
    subgraph L2["2. Доступ и интеграции"]
        API["REST API — единая точка входа UI и внешних клиентов"]
        MCSV["MCP-сервер — инструменты поиска для ИИ-агентов"]
        AUTH["Аутентификация и ACL: сессии, ключи, роли, права на БЗ"]
    end
    subgraph L3["3. Приложение (синхронная логика)"]
        KBM["Менеджер баз знаний: создание, настройки, источники"]
        ORC["Оркестратор поиска: декомпозиция, гибридный поиск, ранжирование"]
        PRV["Просмотрщик документов: md.zip в HTML с санитизацией"]
    end
    subgraph L4["4. Асинхронная обработка"]
        QUE["Очередь задач: планирование, ретраи, лимиты"]
        WRK["Воркеры конвертации: pandoc, Docling/MinerU, OCRmyPDF, ddjvu — изолированные"]
        INDX["Индексатор: чанкинг, эмбеддинги, BM25, суммаризация, граф"]
    end
    subgraph L5["5. Хранилища"]
        PG["PostgreSQL: пользователи, БЗ, документы, чанки, задачи, аудит"]
        VDB["Векторная БД (Qdrant): эмбеддинги чанков и суммаризаций"]
        FTS["Полнотекстовый индекс (OpenSearch): BM25, морфология рус/англ"]
        GDB["Графовая БД (опция): сущности и связи"]
        FSH["Файловое хранилище: архивы md.zip"]
        SRC["Исходные папки: единая точка входа, только чтение"]
    end
    L1 --> L2
    L2 --> L3
    L3 --> L4
    L4 --> L5"""

MERMAID_PIPELINE = """flowchart TD
    subgraph P1["Этап 1. Регистрация базы знаний"]
        S1["1. Указать источник: путь на сервере или подпапку точки входа"]
        S2["2. Задать имя, описание, список доступа"]
        S3["3. Выбрать типы индексов и параметры чанкинга"]
    end
    subgraph P2["Этап 2. Сканирование и конвертация"]
        S4["4. Рекурсивный обход источника; исчезнувшие — на удаление при доступном источнике"]
        S5["5. Определить формат и маршрут; MD и MD.ZIP — без конвертации"]
        S6["6. OCR для сканов PDF (rus+eng), выравнивание"]
        S7["7. Сформировать Markdown и извлечь изображения"]
    end
    subgraph P3["Этап 3. Упаковка и чанкинг"]
        S8["8. Собрать MD и изображения в ZIP fileName.ext.md.zip (атомарно)"]
        S9["9. Зафиксировать метаданные: исходный путь, чексумма, архив"]
        S10["10. Разбить Markdown на чанки по настройкам БЗ"]
    end
    subgraph P4["Этап 4. Индексация"]
        S11["11. Эмбеддинги чанков — векторная база"]
        S12["12. Тексты чанков — полнотекстовый индекс BM25"]
        S13["13. Опционально: суммаризация разделов и граф связей"]
    end
    subgraph P5["Этап 5. Готовность к поиску"]
        S14["14. БЗ доступна в веб-интерфейсе, REST API и MCP"]
        S15["15. Статусы, прогресс и ошибки видны администратору"]
    end
    S1 --> S2 --> S3
    S4 --> S5 --> S6 --> S7
    S8 --> S9 --> S10
    S11 --> S12 --> S13
    S14 --> S15
    S3 --> S4
    S7 --> S8
    S10 --> S11
    S13 --> S14"""

MERMAID_SEARCH = """flowchart TD
    subgraph Q1["Шаг 1. Запрос пользователя"]
        T1["1. Вопрос в свободной форме: UI, REST API или MCP"]
        T2["2. Выбор баз знаний: 0…n (0 = все доступные)"]
        T3["3. Проверка прав доступа к выбранным БЗ"]
    end
    subgraph Q2["Шаг 2. Анализ запроса (LLM)"]
        T4["4. Декомпозиция вопроса на подвопросы"]
        T5["5. Если БЗ не выбраны — подбор по описаниям"]
    end
    subgraph Q3["Шаг 3. Гибридный поиск и ранжирование"]
        T6["6. По каждому подвопросу: векторный поиск + BM25 (+ граф)"]
        T7["7. Слияние и ранжирование (RRF); уточняющие подвопросы блока — пересечение (И)"]
        T8["8. Отбор релевантных чанков и суммаризаций"]
    end
    subgraph Q4["Шаг 4. Формирование ответа"]
        T9["9. Блоки по подвопросам: фрагменты с источниками"]
        T10["10. Ссылка на скачивание исходного файла"]
        T11["11. Ссылка на MD+IMAGES: просмотр как HTML"]
    end
    T1 --> T2 --> T3
    T4 --> T5
    T6 --> T7 --> T8
    T9 --> T10 --> T11
    T3 --> T4
    T5 --> T6
    T8 --> T9"""

FIGURES = [MERMAID_ARCH, MERMAID_PIPELINE, MERMAID_SEARCH]


def runs_md(par: Paragraph) -> str:
    """Инлайн-разметка абзаца: жирный и курсив по ранам (слияние соседних одинаковых)."""
    parts = []
    for r in par.runs:
        text = r.text or ""
        if not text:
            continue
        fmt = "b" if r.bold else ("i" if r.italic else "")
        if parts and parts[-1][0] == fmt:
            parts[-1][1] += text
        else:
            parts.append([fmt, text])
    out = []
    for fmt, text in parts:
        if fmt == "b":
            out.append("**" + text + "**")
        elif fmt == "i":
            out.append("*" + text + "*")
        else:
            out.append(text)
    return "".join(out).strip()


def cell_md(cell) -> str:
    text = cell.text.replace("\n", " ").strip()
    return text.replace("|", "\\|")


def table_md(tbl: Table) -> str:
    rows = []
    for row in tbl.rows:
        rows.append([cell_md(c) for c in row.cells])
    if not rows:
        return ""
    ncol = len(rows[0])
    lines = ["| " + " | ".join(rows[0]) + " |"]
    lines.append("| " + " | ".join(["---"] * ncol) + " |")
    for r in rows[1:]:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


def main() -> int:
    doc = Document(str(SRC))
    body_blocks = []  # список markdown-блоков (строки с внутренними переносами)
    headings = []  # (уровень, текст) для оглавления
    fig_idx = 0
    started = False

    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:p"):
            par = Paragraph(child, doc)
            style = par.style.name if par.style is not None else "Normal"

            if not started:
                if style == "Heading 1":
                    started = True
                else:
                    continue

            if child.findall(".//" + qn("w:drawing")):
                if fig_idx < len(FIGURES):
                    body_blocks.append("```mermaid\n" + FIGURES[fig_idx] + "\n```")
                    fig_idx += 1
                continue

            text = par.text.strip()
            if not text:
                continue

            if style == "Heading 1":
                headings.append((1, text))
                body_blocks.append("# " + text)
            elif style == "Heading 2":
                headings.append((2, text))
                body_blocks.append("## " + text)
            elif style == "Heading 3":
                headings.append((3, text))
                body_blocks.append("### " + text)
            elif text.startswith("Рисунок "):
                body_blocks.append("*" + runs_md(par) + "*")
            else:
                ppr = child.find(qn("w:pPr"))
                is_bullet = ppr is not None and ppr.find(qn("w:numPr")) is not None
                md = runs_md(par)
                # экранировать ведущий «#», чтобы пример parsed-формата XLSX не стал заголовком
                if md.startswith("#"):
                    md = "\\" + md
                body_blocks.append(("- " + md) if is_bullet else md)
        elif child.tag == qn("w:tbl"):
            if not started:
                continue
            tbl = Table(child, doc)
            md = table_md(tbl)
            if md:
                body_blocks.append(md)

    if fig_idx != len(FIGURES):
        print(f"!! ожидалось {len(FIGURES)} диаграмм, найдено {fig_idx}")
        return 1

    # Шапка
    front = "\n".join([
        "---",
        'title: "«Библиотекарь» — требования и архитектура"',
        "type: specification",
        "project: Библиотекарь",
        'version: "1.2 (анонимный доступ, реестр вопросов)"',
        "date: 2026-11-27",
        "tags:",
        "  - SRS",
        "  - требования",
        "  - архитектура",
        "  - библиотекарь",
        "---",
    ])
    toc_lines = [("  " * (level - 1)) + "- [[#" + text + "]" + "]" for level, text in headings]
    header = "\n".join([
        "# «Библиотекарь» — спецификация требований и предложение архитектуры",
        "",
        "> [!info] О документе",
        "> Markdown-версия для Obsidian, версия 1.2 от 27.11.2026. Файлы .docx и .pdf в папке выпущены по версии 1.1 (от 25.11.2026); "
        "отличия версии 1.2 перечислены в подразделе 2.6. "
        "Диаграммы оформлены блоками Mermaid и рендерятся Obsidian автоматически; "
        "оглавление ниже — внутренние ссылки по заголовкам.",
        "",
        "# Содержание",
    ] + toc_lines)

    md_text = front + "\n\n" + header + "\n\n" + "\n\n".join(body_blocks) + "\n"
    DST.write_text(md_text, encoding="utf-8")

    h1 = sum(1 for lvl, _ in headings if lvl == 1)
    h2 = sum(1 for lvl, _ in headings if lvl == 2)
    n_tables = sum(1 for b in body_blocks if b.startswith("| "))
    print(f"OK: {DST}")
    print(f"заголовков тела: {len(headings)} (H1 {h1}, H2 {h2}); блоков: {len(body_blocks)}; "
          f"таблиц: {n_tables}; mermaid: {fig_idx}; размер: {DST.stat().st_size / 1024:.0f} КБ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
