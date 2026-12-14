#!/usr/bin/env python3
"""Отладка: какие элементы выходят за правый край окна в заданном сценарии макета UI.

Использование: python scripts/ui_mockup_overflow_debug.py [ширина] [высота]
Сценарий: администратор, поиск с результатом, открыт первый документ в панели просмотра.
"""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

HTML = Path("/home/z/my-project/download/Библиотекарь - Макет UI.html").resolve()
W = int(sys.argv[1]) if len(sys.argv) > 1 else 1280
H = int(sys.argv[2]) if len(sys.argv) > 2 else 800

JS = """() => {
  const vw = window.innerWidth, out = [];
  document.querySelectorAll('body *').forEach(el => {
    const r = el.getBoundingClientRect();
    if (r.right > vw + 0.5 && r.width > 0) {
      out.push([el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') +
        (typeof el.className === 'string' && el.className ? '.' + el.className.trim().split(/\\s+/).slice(0, 3).join('.') : ''),
        Math.round(r.left), Math.round(r.right), Math.round(r.width), (el.textContent || '').trim().slice(0, 40)]);
    }
  });
  return {vw, sw: document.documentElement.scrollWidth, body: document.body.scrollWidth, items: out.slice(0, 25)};
}"""

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page(viewport={"width": W, "height": H})
    page.goto(HTML.as_uri())
    page.click('[data-part="blocks"] [data-act="viewer"]')
    page.wait_for_timeout(200)
    for k, v in page.evaluate(JS).items():
        print(k, v)
    browser.close()
