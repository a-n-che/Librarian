#!/usr/bin/env python3
"""Верификация Markdown-версии для Obsidian: структура, таблицы, Mermaid, ссылки, мусор."""
import os
import re
import sys
from pathlib import Path

# Путь задаётся переменной SPEC_MD, по умолчанию — файл в download/.
MD = Path(os.environ.get("SPEC_MD", "/home/z/my-project/download/Библиотекарь_требования_и_архитектура.md"))


def main() -> int:
    text = MD.read_text(encoding="utf-8")
    lines = text.splitlines()
    issues = []

    # 1. Фронтметтер
    if not text.startswith("---\n") or text.split("\n")[1].strip() == "---":
        issues.append("нет YAML-фронтметтера")
    else:
        end = text.index("\n---\n", 4)
        fm = text[4:end]
        for key in ("title:", "tags:", "date:", "type:"):
            if key not in fm:
                issues.append(f"во фронтметтере нет {key}")

    # 2. Заголовки
    h1 = [l for l in lines if l.startswith("# ")]
    h2 = [l for l in lines if l.startswith("## ")]
    h3 = [l for l in lines if l.startswith("### ")]
    print(f"H1: {len(h1)} (ожидается 14: титул + Содержание + 12), H2: {len(h2)} (53), H3: {len(h3)} (5: версии в истории изменений)")
    if len(h1) != 14 or len(h2) != 53 or len(h3) != 5:
        issues.append(f"число заголовков H1={len(h1)}, H2={len(h2)}, H3={len(h3)}")

    # 3. Блоки Mermaid
    mermaid_blocks = re.findall(r"```mermaid\n([\s\S]*?)\n```", text)
    fences = text.count("```")
    print(f"mermaid-блоков: {len(mermaid_blocks)} (3), всего fence-маркеров: {fences} (6)")
    if len(mermaid_blocks) != 3 or fences != 6:
        issues.append("неверное число mermaid-блоков или незакрытые fence")
    for i, block in enumerate(mermaid_blocks, 1):
        if not block.startswith("flowchart"):
            issues.append(f"mermaid {i}: не flowchart")
        subs = re.findall(r"^\s*subgraph ", block, re.M)
        ends = re.findall(r"^\s*end\s*$", block, re.M)
        if len(subs) != len(ends):
            issues.append(f"mermaid {i}: subgraph {len(subs)} != end {len(ends)}")
        for ln in block.splitlines():
            if ln.count('"') % 2 != 0:
                issues.append(f"mermaid {i}: непарные кавычки: {ln[:60]}")
        ids = set(re.findall(r"^\s*([A-Za-z]\w*)\[", block, re.M))
        edge_ids = set(re.findall(r"(?:^|\s)([A-Za-z]\w*)\s*-->", block))
        unknown = edge_ids - ids - set(re.findall(r"subgraph\s+(\w+)", block))
        if unknown:
            issues.append(f"mermaid {i}: рёбра ссылаются на неизвестные узлы: {sorted(unknown)}")
    print("mermaid-линт: структура подграфов и рёбер в порядке" if not issues else "mermaid-линт: есть замечания")

    # 4. Таблицы: согласованность колонок
    in_table = False
    ncols = 0
    tno = 0
    prev_blank = True
    for ln in lines:
        if ln.startswith("|"):
            cells = ln.count("|") - 1
            if not in_table:
                in_table = True
                tno += 1
                ncols = cells
            elif cells != ncols:
                issues.append(f"таблица {tno}: строка с {cells} колонками вместо {ncols}: {ln[:60]}")
        else:
            in_table = False
    seps = len(re.findall(r"^\|\s*---", text, re.M))
    print(f"таблиц: {tno} (23), сепараторов: {seps} (23)")
    if tno != 23 or seps != 23:
        issues.append(f"таблиц {tno}, сепараторов {seps}")

    # 5. Ссылки оглавления
    links = re.findall(r"\[\[#([^\]]+)\]\]", text)
    print(f"внутренних ссылок [[#...]]: {len(links)} (70: 12 H1 + 53 H2 + 5 H3)")
    if len(links) != 70:
        issues.append(f"ссылок оглавления {len(links)}")
    body_headings = [l.lstrip("#").strip() for l in lines if re.match(r"#{1,3} ", l)]
    body_headings = [h for h in body_headings if h != "«Библиотекарь» — спецификация требований и предложение архитектуры" and h != "Содержание"]
    missing = [h for h in links if h not in body_headings]
    if missing:
        issues.append(f"ссылки без заголовка: {missing[:3]}")

    # 6. Мусор и артефакты
    for bad in ["![](", "TODO", "XXX", "undefined", "NaN", "【", "их 32", "\u00a0\u00a0\u00a0"]:
        if bad in text:
            issues.append(f"найден артефакт: {bad!r}")

    # 7. Ключевые маркеры (версия 1.5)
    must = ["Q-01", "Q-34", "Q-35", "FR-19", "FR-27", "FR-37", "FR-38", "FR-61", "FR-64",
            "FR-65", "FR-66", "FR-67", "NFR-14",
            "STRIDE", "Анонимный пользователь", "Доступно всем", "Подобрать автоматически", "10.1. Реестр вопросов", "Таблица 23", "Рисунок 3",
            "md.zip", "MCP", "Приложение А", "Qdrant", "OpenSearch", "Vue", "Transformers",
            "2.6. История изменений документа", "Решение по итогам согласования:",
            "Версия 1.5", "Версия 1.4", "переранжир", "search_hint", "ещё N", "по умолчанию 180 дней",
            "уточнение не найдено", "Docling", "OCRmyPDF", "Python-модул", "Tesseract", "Ghostscript",
            "8.2. Конвертация: состав инструментов", "СВ-8"]
    miss = [m for m in must if m not in text]
    if miss:
        issues.append(f"отсутствуют маркеры: {miss}")
    if "MinerU" in text or "x2t" in text:
        issues.append("в тексте остались упоминания исключённых инструментов (MinerU, x2t)")
    qcnt = text.count("Решение по итогам согласования:")
    print(f"вопросов с решением: {qcnt} (33 стандартных; Q-14 — с датой в скобках, Q-35 — с особым текстом)")
    if qcnt != 33:
        issues.append(f"решений {qcnt} вместо 33")
    if text.count("Решение по итогам согласования (28 ноября 2026 г.):") != 1:
        issues.append("нет решения Q-14 от 28.11.2026")
    if "Ответ не получен" in text or "остаётся открытым" in text:
        issues.append("остались пометки незакрытых вопросов")
    if text.count("Закрыт в версии 1.3") != 1:
        issues.append("нет пометки Q-35 (закрыт отказом от XLSX)")

    # 8. Пустые строки-разделители: не более одного пустого ряда подряд
    if re.search(r"\n{4,}", text):
        issues.append("множественные пустые строки (3+)")

    # 9. Болд-маркеры парные в строках вне mermaid
    body_no_mm = re.sub(r"```mermaid\n[\s\S]*?\n```", "", text)
    for i, ln in enumerate(body_no_mm.splitlines(), 1):
        if ln.count("**") % 2 != 0:
            issues.append(f"строка {i}: непарные ** : {ln[:60]}")

    if issues:
        print("ПРОБЛЕМЫ:")
        for it in issues:
            print("  !!", it)
        return 1
    print("Markdown-верификация: проблем не найдено")
    return 0


if __name__ == "__main__":
    sys.exit(main())
