#!/usr/bin/env python3
"""Отладка парсинга HTML макета: почему секции экранов после «Поиска» оказываются прямыми детьми <body>.

Парсит варианты файла через DOMParser в Chromium и bisect-ом (удаление половин содержимого секции поиска)
находит минимальный фрагмент, из-за которого браузер закрывает <main> и <div class="body"> раньше времени.
"""
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

HTML = Path("/home/z/my-project/download/Библиотекарь - Макет UI.html").resolve()

PARENT = """(html) => {
  const doc = new DOMParser().parseFromString(html, 'text/html');
  const el = doc.querySelector('.view-kbs');
  return el ? (el.parentElement.id || el.parentElement.tagName.toLowerCase()) : 'нет';
}"""


def parse_parent(page, html):
    return page.evaluate(PARENT, html)


def main():
    src = HTML.read_text(encoding="utf-8")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        print("исходный файл:", parse_parent(page, src))
        noscript = re.sub(r"<script>.*?</script>", "", src, flags=re.S)
        print("без <script>:", parse_parent(page, noscript))
        m = re.search(r'<section class="view view-search"[^>]*>(.*?)</section>', src, flags=re.S)
        if not m:
            print("секция поиска не найдена")
            return 1
        inner = m.group(1)
        # дробим содержимое секции поиска на строки и ищем минимальный суффикс, ломающий структуру
        lines = inner.split("\n")
        head = src[:m.start(1)]
        tail = src[m.end(1):]

        def parent_for(fragment):
            return parse_parent(page, head + fragment + tail)

        print("пустая секция поиска:", parent_for(""))
        bad = list(range(len(lines)))
        if parent_for("\n".join(lines[i] for i in bad)) == "body":
            # сужаем: убираем половину строк, пока структура остаётся сломанной
            changed = True
            while changed:
                changed = False
                for half in (bad[:len(bad) // 2], bad[len(bad) // 2:]):
                    if half and parent_for("\n".join(lines[i] for i in half)) == "body":
                        bad = half
                        changed = True
                        break
            print("минимальный набор строк, ломающих структуру:", bad[0] + 576, "-", bad[-1] + 576)
            for i in bad:
                print(f"{i + 576}: {lines[i][:300]}")
        else:
            print("содержимое секции поиска само по себе структуру не ломает — дело в хвосте файла")
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
