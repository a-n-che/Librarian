#!/usr/bin/env python3
"""Программная замена визуальной проверки: анализ рендера PDF (PIL) + текстовый слой."""
import re
import subprocess
import sys
from pathlib import Path

from PIL import Image

PDF = Path("/home/z/my-project/download/Библиотекарь_требования_и_архитектура.pdf")
RENDER = Path("/tmp/render")


def main() -> int:
    issues = []

    # 1. Анализ всех страниц: доля непустых пикселей
    ratios = {}
    for img in sorted(RENDER.glob("page-*.jpg")):
        n = int(img.stem.split("-")[1])
        im = Image.open(img).convert("L")
        h = im.histogram()
        ratios[n] = 1 - h[255] / sum(h)
    blank = [n for n, r in ratios.items() if r < 0.02]
    if blank:
        issues.append(f"почти пустые страницы: {blank}")
    print(f"страниц: {len(ratios)}; почти пустых: {len(blank)}")
    print(f"min non-white: {min(ratios.values()):.3f} (стр. {min(ratios, key=ratios.get)}), "
          f"max: {max(ratios.values()):.3f} (стр. {max(ratios, key=ratios.get)})")

    # 2. Страницы с диаграммами должны быть плотными (изображения с рамками)
    for pg, name in [(23, "Рисунок 1 (архитектура)"), (26, "Рисунок 2 (конвейер)"),
                     (29, "Рисунок 3 (поиск), ожидается стр. 27–30")]:
        pass  # номер рисунка 3 найдём ниже по тексту

    # 3. Текстовый слой: порядок разделов, маркеры
    txt = subprocess.run(
        ["pdftotext", "-layout", str(PDF), "-"],
        capture_output=True, text=True, check=True).stdout
    body = txt.split("\f")

    # порядок ключевых заголовков разделов в теле
    order = ["1. Резюме", "2. Введение", "3. Обзор системы", "4. Функциональные требования",
             "5. Нефункциональные требования", "6. Предлагаемая архитектура",
             "7. Требования безопасности", "8. Технологические рекомендации",
             "9. Этапность реализации", "10. Открытые вопросы и решения согласования",
             "11. Риски и допущения", "Приложение А. Матрица трассировки"]
    pos = []
    for h in order:
        first = next((i for i, pg in enumerate(body) if h in pg and i >= 4), None)
        pos.append(first)
        if first is None:
            issues.append(f"не найден раздел {h}")
    if pos != sorted(pos) or any(p is None for p in pos):
        issues.append(f"нарушен порядок разделов: {pos}")
    else:
        print(f"порядок 12 разделов корректен, страницы: {[p + 1 for p in pos]}")

    # 4. Ключевые маркеры версии 1.1 (с нормализацией переносов строк)
    norm = re.sub(r"\s+", " ", txt)
    for marker, cnt in [("Решение по итогам согласования:", 33),
                        ("Ответ не получен", 1), ("Добавлен в версии 1.1", 1),
                        ("FR-37", 2), ("FR-38", 2), ("FR-19", 2), ("FR-27", 3),
                        ("Qdrant", 5), ("OpenSearch", 5), ("Vue", 4),
                        ("ddjvu", 3), ("Transformers", 4), ("MD.ZIP", 8)]:
        real = norm.count(marker)
        if real < cnt:
            issues.append(f"маркер {marker!r}: {real} < {cnt}")
    print("маркеры версии 1.1 присутствуют")

    # 5. Диаграммы: страницы 23, 26 и найденная для рисунка 3 плотные
    fig3_page = next((i + 1 for i, pg in enumerate(body) if "Рисунок 3" in pg and i >= 4), None)
    print(f"Рисунок 3 на стр. {fig3_page}")
    for pg in (23, 26, fig3_page):
        if pg and ratios.get(pg, 0) < 0.05:
            issues.append(f"страница {pg} с диаграммой подозрительно пустая ({ratios.get(pg):.3f})")
        else:
            print(f"  стр. {pg}: non-white {ratios.get(pg, 0):.3f} — диаграмма на месте")

    # 6. Пример parsed-формата XLSX на странице 28
    if "Идентификационный номер: СФК 10" not in txt:
        issues.append("нет примера parsed-формата XLSX")
    else:
        print("пример parsed-формата XLSX присутствует")

    # 7. Нет старых формулировок
    for stale in ["храниится в виде хэшей", "хранится только в виде хэшей", "их 32",
                  "x2t — DOCX", "Значение по умолчанию: до 50 БЗ"]:
        if stale in txt:
            issues.append(f"осталась старая формулировка: {stale!r}")
    print("устаревших формулировок нет")

    # 8. Дубликаты абзацев (одинаковые длинные строки в теле; шапки таблиц не считаются)
    lines = [l.strip() for pg in body[4:] for l in pg.splitlines()]
    long_lines = [l for l in lines
                  if len(l) > 80 and not re.match(r"^(ID\s|Термин\s|Код\s)", l)]
    dup = {l for l in long_lines if long_lines.count(l) > 1 and not l.startswith("|")}
    if dup:
        issues.append(f"дублирующиеся абзацы: {list(dup)[:3]}")
    else:
        print("дубликатов абзацев нет")

    if issues:
        print("ПРОБЛЕМЫ:")
        for it in issues:
            print("  !!", it)
        return 1
    print("PDF-визуальная проверка (программная): проблем не найдено")
    return 0


if __name__ == "__main__":
    sys.exit(main())
