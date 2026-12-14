#!/usr/bin/env python3
"""Постраничный анализ PDF-рендера: пустые страницы, обложка, распределение разделов."""
import os
import subprocess
import sys

from PIL import Image

PDF = "/home/z/my-project/download/Библиотекарь_требования_и_архитектура.pdf"
RENDER = "/tmp/render"

os.makedirs(RENDER, exist_ok=True)
for f in os.listdir(RENDER):
    os.remove(os.path.join(RENDER, f))

subprocess.run(["pdftoppm", "-r", "60", "-jpeg", "-jpegopt", "quality=60", PDF, os.path.join(RENDER, "page")], check=True)

pages = sorted(f for f in os.listdir(RENDER) if f.startswith("page"))
print(f"Страниц: {len(pages)}")

issues = []
ratios = []
for i, name in enumerate(pages, 1):
    im = Image.open(os.path.join(RENDER, name)).convert("L")
    h = im.histogram()
    ratio = 1 - h[255] / sum(h)
    ratios.append(ratio)
    if ratio < 0.008:
        issues.append(f"страница {i}: почти пустая (ink={ratio:.4f})")

print("ink-профиль (доля тёмных пикселей по страницам):")
for i, r in enumerate(ratios, 1):
    print(f"  p{i:02d}: {r:.3f}")

if ratios and ratios[0] < 0.5:
    issues.append(f"обложка (стр. 1) не тёмная: ink={ratios[0]:.3f}")

# Текст постранично
def page_text(n):
    r = subprocess.run(["pdftotext", "-f", str(n), "-l", str(n), "-layout", PDF, "-"], capture_output=True, text=True)
    return r.stdout

toc_txt = page_text(2)
if "СОДЕРЖАНИЕ" not in toc_txt:
    # оглавление может занять 2 страницы — проверим стр. 2-3
    toc_txt3 = page_text(3)
    if "СОДЕРЖАНИЕ" not in toc_txt and "СОДЕРЖАНИЕ" not in toc_txt3:
        issues.append("не найден заголовок СОДЕРЖАНИЕ на стр. 2-3")

body_start = None
for n in range(2, min(8, len(pages) + 1)):
    if "1. Резюме" in page_text(n) and "СОДЕРЖАНИЕ" not in page_text(n):
        body_start = n
        break
print(f"Тело начинается на странице: {body_start}")
if body_start is None:
    issues.append("не найдено начало тела («1. Резюме»)")

last_txt = page_text(len(pages))
# Документ заканчивается матрицей трассировки (Таблица 22); последняя её строка — FR-61
if "FR-61" not in last_txt:
    issues.append("на последней странице нет финальной строки матрицы трассировки (FR-61)")

all_txt = subprocess.run(["pdftotext", "-layout", PDF, "-"], capture_output=True, text=True).stdout
for bad in ["undefined", "NaN", "TODO", "XXX", "【"]:
    if bad in all_txt:
        issues.append(f"в PDF найден артефакт: {bad}")

words = len(all_txt.split())
print(f"Слов в PDF: {words}")
if issues:
    print("ПРОБЛЕМЫ:")
    for it in issues:
        print("  !!", it)
    sys.exit(1)
print("Постраничный анализ: проблем не найдено")
