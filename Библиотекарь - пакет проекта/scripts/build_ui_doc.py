#!/usr/bin/env python3
"""Сборка документа «Этап 1. UI» из частей scripts/ui_doc/*.md и его проверка.

Выход: download/Библиотекарь - UI анализ и предложения.md
Проверки: фронтметтер, нумерация разделов, таблицы, fence-блоки, Mermaid (линт +
выгрузка блоков в build/ для проверки mmdc), плейсхолдеры, парность **, полнота D-xx и U-xx.
"""
import re
import sys
from pathlib import Path

PARTS_DIR = Path("/home/z/my-project/scripts/ui_doc")
BUILD = Path("/home/z/my-project/build")
OUT = Path("/home/z/my-project/download/Библиотекарь - UI анализ и предложения.md")
SPEC = Path("/home/z/my-project/download/Библиотекарь_требования_и_архитектура.md")

N_SECTIONS = 16
D_IDS = [f"D-{i:02d}" for i in range(1, 21)]
U_IDS = [f"U-{i:02d}" for i in range(1, 16)]


def split_fences(text):
    """Текст без fence-блоков + список блоков (язык, содержимое)."""
    blocks = []
    out = []
    lang, buf = None, []
    for ln in text.splitlines():
        if ln.startswith("```"):
            if lang is None:
                lang, buf = ln[3:].strip(), []
            else:
                blocks.append((lang, "\n".join(buf)))
                lang = None
            continue
        (buf if lang is not None else out).append(ln)
    return out, blocks, lang is None


def lint_mermaid(idx, block, issues):
    # строка с директивой инициализации не учитывается
    block = "\n".join(l for l in block.splitlines() if not l.strip().startswith("%%{"))
    if idx == 1:
        if not block.startswith("flowchart LR"):
            issues.append(f"mermaid 1: ожидается flowchart LR")
        ids = set(re.findall(r"^\s*([A-Za-z]\w*)\[\"", block, re.M))
        if len(ids) > 10:
            issues.append(f"mermaid 1: узлов {len(ids)} больше 10")
        used = set(re.findall(r"^\s*(?:[A-Za-z]\w*)?\s*-*", "", re.M))
        edges = re.findall(r"^\s*(\w+)\s*-+(?:-|\|[^|]*\|)?-+\s*(?:-+)?\s*>?\s*(\w+)", block, re.M)
        edge_ids = {a for e in edges for a in e}
        unknown = edge_ids - ids - set(re.findall(r"subgraph\s+(\w+)", block))
        if unknown:
            issues.append(f"mermaid 1: рёбра с неизвестными узлами: {sorted(unknown)}")
        subs = re.findall(r"^\s*subgraph ", block, re.M)
        ends = re.findall(r"^\s*end\s*$", block, re.M)
        if len(subs) != len(ends):
            issues.append(f"mermaid 1: subgraph {len(subs)} != end {len(ends)}")
        for ln in block.splitlines():
            if re.search(r"\[\"[^\"]*<br>[^\"]*\"\]", ln) and len(re.sub(r"<br>", "", re.search(r"\"([^\"]*)\"", ln).group(1))) > 44:
                issues.append(f"mermaid 1: длинная подпись узла: {ln.strip()[:50]}")
    else:
        if not block.startswith("stateDiagram-v2"):
            issues.append(f"mermaid 2: ожидается stateDiagram-v2")
        states = set(re.findall(r"state \"[^\"]+\" as (\w+)", block))
        trans = re.findall(r"^\s*(\w+) --> (\w+): (.+)$", block, re.M)
        for a, b, label in trans:
            for s in (a, b):
                if s != "[*]" and s not in states:
                    issues.append(f"mermaid 2: неизвестное состояние {s}")
            if len(label) > 24:
                issues.append(f"mermaid 2: длинная подпись перехода: {label}")
        if len(states) > 8:
            issues.append(f"mermaid 2: состояний {len(states)} больше 8")
    for ln in block.splitlines():
        if ln.count('"') % 2:
            issues.append(f"mermaid {idx}: непарные кавычки: {ln[:60]}")


def main() -> int:
    parts = sorted(PARTS_DIR.glob("*.md"))
    if len(parts) != 6:
        print(f"!! ожидается 6 частей, найдено {len(parts)}")
        return 1
    text = "".join(p.read_text(encoding="utf-8") for p in parts)
    text = re.sub(r"\n{3,}", "\n\n", text)
    if not text.endswith("\n"):
        text += "\n"
    OUT.write_text(text, encoding="utf-8")

    issues = []
    lines = text.splitlines()

    # 1. Фронтметтер
    if not text.startswith("---\n"):
        issues.append("нет фронтметтера")
    else:
        end = text.index("\n---\n", 4)
        fm = text[4:end]
        for key in ("title:", "type:", "date:", "tags:"):
            if key not in fm:
                issues.append(f"во фронтметтере нет {key}")

    # 2. Разделы
    h1 = [l for l in lines if l.startswith("# ")]
    h2 = [l[3:] for l in lines if l.startswith("## ")]
    h3 = [l for l in lines if l.startswith("### ")]
    nums = [int(re.match(r"(\d+)\.", h).group(1)) for h in h2 if re.match(r"\d+\.", h)]
    print(f"H1: {len(h1)}, H2: {len(h2)}, H3: {len(h3)}; размеры: {OUT.stat().st_size} байт, "
          f"{len(text.split())} слов")
    if len(h1) != 1 or len(h2) != N_SECTIONS or nums != list(range(1, N_SECTIONS + 1)):
        issues.append(f"заголовки: H1={len(h1)}, H2={len(h2)}, нумерация {nums}")

    # 3. Fence-блоки и Mermaid
    body, blocks, closed = split_fences(text)
    if not closed:
        issues.append("незакрытый fence-блок")
    mermaids = [b for lang, b in blocks if lang == "mermaid"]
    others = [(lang, b) for lang, b in blocks if lang != "mermaid"]
    print(f"fence-блоков: {len(blocks)} (mermaid {len(mermaids)}, прочих {len(others)})")
    if len(mermaids) != 2:
        issues.append(f"mermaid-блоков {len(mermaids)} вместо 2")
    mermaids_raw = [b for lang, b in blocks if lang == "mermaid"]
    for i, b in enumerate(mermaids_raw, 1):
        lint_mermaid(i, b, issues)
        path = BUILD / f"ui_mermaid_{i}.mmd"
        path.write_text(mermaids_raw[i - 1] + "\n", encoding="utf-8")
    for lang, b in others:
        if lang != "text":
            issues.append(f"неизвестный язык блока: {lang!r}")
        width = max(len(l) for l in b.splitlines())
        if width > 74:
            issues.append(f"каркас шире 74 символов ({width})")

    # 4. Таблицы
    blines = body
    tno = in_table = ncols = 0
    i = 0
    while i < len(blines):
        ln = blines[i]
        if ln.startswith("|"):
            cells = len(re.findall(r"(?<!\\)\|", ln)) - 1
            if not in_table:
                in_table, tno, ncols = True, tno + 1, cells
                if i + 1 >= len(blines) or not re.match(r"^\|\s*---", blines[i + 1]):
                    issues.append(f"таблица {tno}: нет строки-разделителя")
            elif cells != ncols:
                issues.append(f"таблица {tno}: {cells} колонок вместо {ncols}: {ln[:60]}")
            for raw in re.split(r"(?<!\\)\|", ln.strip())[1:-1]:
                if not raw.strip():
                    issues.append(f"таблица {tno}: пустая ячейка: {ln[:60]}")
                    break
        else:
            in_table = False
        i += 1
    print(f"таблиц: {tno}")
    if tno < 20:
        issues.append(f"таблиц мало: {tno}")

    # 5. Идентификаторы решений и вопросов
    sec14 = text[text.index("## 14."):text.index("## 15.")]
    sec15 = text[text.index("## 15."):text.index("## 16.")]
    for ids, sec, name in ((D_IDS, sec14, "D"), (U_IDS, sec15, "U")):
        rows = [x for x in ids if re.search(rf"^\| {x} \|", sec, re.M)]
        if len(rows) != len(ids):
            issues.append(f"в таблице {name} строк {len(rows)} из {len(ids)}")
        for x in ids:
            if x not in text.replace(sec, ""):
                issues.append(f"{x} не используется вне своей таблицы")
    extra = sorted(set(re.findall(r"\b([DU]-\d{2})\b", text)) - set(D_IDS) - set(U_IDS))
    if extra:
        issues.append(f"неизвестные идентификаторы: {extra}")

    # 6. Мусор
    btext = "\n".join(blines)
    for bad in ["TODO", "XXX", "undefined", "NaN", "【", "LPM", "⮋", "\u00a0"]:
        if bad in text:
            issues.append(f"артефакт: {bad!r}")
    for n, ln in enumerate(blines, 1):
        if ln.count("**") % 2:
            issues.append(f"непарные ** : {ln[:60]}")
        if re.search(r"\S {2,}\S", ln) and not ln.startswith("|"):
            issues.append(f"двойные пробелы в тексте: {ln[:60]}")
    if "[[Библиотекарь_требования_и_архитектура" in text and not SPEC.exists():
        issues.append("ссылка на отсутствующую спецификацию")

    if issues:
        print("ПРОБЛЕМЫ:")
        for it in issues:
            print("  !!", it)
        return 1
    print(f"OK: {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
