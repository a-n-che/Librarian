#!/usr/bin/env python3
"""Проверка документа «Декомпозиция вопроса»: структура, таблицы, fence-блоки, JSON, мусор."""
import json
import re
import sys
from pathlib import Path

MD = Path("/home/z/my-project/download/Библиотекарь_декомпозиция_вопроса.md")


def main() -> int:
    text = MD.read_text(encoding="utf-8")
    lines = text.splitlines()
    issues = []

    h1 = [l for l in lines if l.startswith("# ")]
    h2 = [l[3:] for l in lines if l.startswith("## ")]
    nums = [int(re.match(r"(\d+)\.", h).group(1)) for h in h2 if re.match(r"\d+\.", h)]
    print(f"H1: {len(h1)}, H2: {len(h2)} {nums}, слов: {len(text.split())}, {MD.stat().st_size} байт")
    if len(h1) != 1 or nums != list(range(1, 11)):
        issues.append(f"структура разделов: {nums}")

    # fence-блоки: json 1, text 1; проверить парность и ширину
    blocks, lang, buf = [], None, []
    for ln in lines:
        if ln.startswith("```"):
            if lang is None:
                lang, buf = ln[3:].strip(), []
            else:
                blocks.append((lang, "\n".join(buf)))
                lang = None
            continue
        if lang is not None:
            buf.append(ln)
    if lang is not None:
        issues.append("незакрытый fence-блок")
    langs = [l for l, _ in blocks]
    print(f"fence-блоков: {len(blocks)} {langs}")
    if langs != ["json", "text"]:
        issues.append(f"состав блоков: {langs}")
    for l, b in blocks:
        w = max(len(x) for x in b.splitlines())
        if w > 84:
            issues.append(f"блок {l}: строка шире 84 ({w})")

    # JSON-пример декомпозера должен быть валидным
    try:
        data = json.loads(blocks[0][1])
        sq = data["sub_questions"]
        assert data["mode"] == "decomposed" and len(sq) == 2
        assert sq[0]["type"] == "independent" and sq[0]["parent"] is None
        assert sq[1]["type"] == "refinement" and sq[1]["parent"] == "q1"
        print(f"JSON декомпозера: валиден, подвопросов {len(sq)}")
    except Exception as e:
        issues.append(f"JSON декомпозера: {e}")

    # таблицы
    tno = ncols = 0
    prev = None
    for ln in lines:
        if ln.startswith("|"):
            cells = len(re.findall(r"(?<!\\)\|", ln)) - 1
            if prev is None or not prev.startswith("|"):
                tno, ncols = tno + 1, cells
                if not re.match(r"^\|\s*---", (lines[lines.index(ln) + 1] if ln in lines else "")):
                    # разделитель проверяется ниже отдельным проходом
                    pass
            elif cells != ncols:
                issues.append(f"таблица {tno}: {cells} колонок вместо {ncols}: {ln[:60]}")
        prev = ln
    seps = len(re.findall(r"^\|\s*---", text, re.M))
    print(f"таблиц: {tno}, сепараторов: {seps}")
    if tno != seps:
        issues.append(f"таблиц {tno} != сепараторов {seps}")
    if tno < 6:
        issues.append(f"мало таблиц: {tno}")

    # мусор, болд, идентификаторы
    body = "\n".join(l for l in lines if not l.startswith("|") and not l.startswith("```"))
    for bad in ["TODO", "XXX", "undefined", "NaN", "【", "LPM"]:
        if bad in text:
            issues.append(f"артефакт: {bad!r}")
    for i, ln in enumerate(lines, 1):
        if ln.count("**") % 2:
            issues.append(f"строка {i}: непарные **")
    ids = sorted(set(re.findall(r"\bП-0\d\b", text)))
    if ids != ["П-01", "П-02", "П-03", "П-04"]:
        issues.append(f"вопросы П-xx: {ids}")
    for fr in ("FR-31", "FR-32", "FR-33", "FR-34", "FR-37", "FR-55", "Q-04", "Q-14", "Q-12"):
        if fr not in text:
            issues.append(f"нет ссылки на {fr}")

    if issues:
        print("ПРОБЛЕМЫ:")
        for it in issues:
            print("  !!", it)
        return 1
    print(f"OK: {MD}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
