#!/usr/bin/env python3
"""Отладка: почему секция экрана оказывается вне рабочей области (вычисленные стили и цепочка предков).

Использование: python scripts/ui_mockup_ancestors.py [ширина] [экран]
"""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

HTML = Path("/home/z/my-project/download/Библиотекарь - Макет UI.html").resolve()
W = int(sys.argv[1]) if len(sys.argv) > 1 else 1280
VIEW = sys.argv[2] if len(sys.argv) > 2 else "kbs"

JS = """(view) => {
  const el = document.querySelector('.view-' + view);
  const out = [];
  for (let e = el; e && e !== document.documentElement; e = e.parentElement) {
    const cs = getComputedStyle(e), r = e.getBoundingClientRect();
    out.push(e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + '.' + e.className + ' | display=' + cs.display + ' position=' + cs.position +
      ' flex=' + cs.flex + ' order=' + cs.order + ' rect=' + [r.left, r.width, r.top, r.height].map(Math.round).join(',') +
      (e.getAttribute('style') ? ' style="' + e.getAttribute('style') + '"' : ''));
  }
  const rules = [];
  for (const sh of document.styleSheets) {
    let list; try { list = sh.cssRules; } catch (e) { continue; }
    for (const r of list) {
      if (r.selectorText && /view|only-admin|\\[data-view/.test(r.selectorText) && /display|position|order|flex/.test(r.style.cssText)) rules.push(r.selectorText + ' { ' + r.style.cssText + ' }');
    }
  }
  return {chain: out, rules};
}"""

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page(viewport={"width": W, "height": 900})
    page.goto(HTML.as_uri())
    page.evaluate("document.getElementById('mockbar').classList.add('expanded')")
    if VIEW != "search":
        page.select_option('select[data-mock="view"]', VIEW)
    page.wait_for_timeout(200)
    res = page.evaluate(JS, VIEW)
    for line in res["chain"]:
        print(line)
    print("\nПравила CSS, управляющие экраном:")
    for r in res["rules"]:
        print("  ", r)
    browser.close()
