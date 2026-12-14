#!/usr/bin/env python3
"""Отладка компоновки макета UI «Библиотекарь» (Playwright): коробки ключевых зон для заданного экрана.

Использование: python scripts/ui_mockup_boxes.py [ширина] [экран] [состояние сервера]
Печатает left/width/top/height (px) для рельсы, списка, рабочей области, колонки, карточки и её частей,
а также пустые текстовые узлы-«огрызки» (например одиночная скобка) в видимой части.
"""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

HTML = Path("/home/z/my-project/download/Библиотекарь - Макет UI.html").resolve()
W = int(sys.argv[1]) if len(sys.argv) > 1 else 1280
VIEW = sys.argv[2] if len(sys.argv) > 2 else "kbs"
STATE = sys.argv[3] if len(sys.argv) > 3 else "ready"

JS = """() => {
  const vis = el => { if (!el) return false; const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(el).display !== 'none' && getComputedStyle(el).visibility !== 'hidden'; };
  const box = el => { if (!el) return null; const r = el.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.width), Math.round(r.top), Math.round(r.height)]; };
  const sels = ['.rail', '.list:not([hidden])', '.work', '.view:not([hidden])', '.col', '.card', '.card__head', '.tabs', '.card__body', '.card__foot',
                '.set-wrap', '.set-nav', '.set-body', '#checklist', 'section[data-sec]:not([hidden])', '.card form', '.grid', '.empty', '.note'];
  const out = {};
  for (const s of sels) { const el = document.querySelector(s); if (el && vis(el)) out[s] = box(el); }
  out.allCards = [...document.querySelectorAll('.card')].filter(vis).map(el => { const w = el.closest('.view, .viewer, dialog, .list'); return box(el) + ' ' + (el.id || el.className) + ' в ' + (w ? (w.tagName.toLowerCase() + (w.id ? '#' + w.id : '') + '.' + w.className) : '?'); });
  out.views = [...document.querySelectorAll('.view, .list, .viewer')].filter(vis).map(el => (el.id || '') + '.' + el.className + ' ' + box(el));
  // «огрызки»: текстовые узлы короче 3 видимых символов вне иконок, стоящие отдельным блоком
  const stubs = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const t = walker.currentNode, p = t.parentElement;
    if (!p || p.closest('svg, script, style, #mockbar')) continue;
    const txt = t.textContent.trim();
    if (txt && txt.length <= 2 && /^[()\\[\\]{}.,:;-]+$/.test(txt) && vis(p)) {
      const r = p.getBoundingClientRect();
      stubs.push(JSON.stringify(txt) + ' в <' + p.tagName.toLowerCase() + '.' + p.className + '> @' + Math.round(r.left) + ',' + Math.round(r.top) + ' :: ' + p.textContent.trim().slice(0, 50));
    }
  }
  out.stubs = stubs;
  // максимальный вертикальный «провал» между соседними видимыми блоками внутри рабочей области
  const work = document.querySelector('.work');
  if (work) {
    const blocks = [...work.querySelectorAll('.col > *, .set-body > *, .set-body section > *')].filter(vis).map(el => el.getBoundingClientRect());
    let maxGap = 0, at = null;
    const sorted = blocks.sort((a, b) => a.top - b.top);
    for (let i = 1; i < sorted.length; i++) {
      const gap = sorted[i].top - sorted[i - 1].bottom;
      if (gap > maxGap) { maxGap = gap; at = Math.round(sorted[i - 1].bottom); }
    }
    out.maxGap = [Math.round(maxGap), at];
    out.pageH = document.documentElement.scrollHeight;
  }
  return out;
}"""

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page(viewport={"width": W, "height": 900})
    page.goto(HTML.as_uri())
    page.evaluate("document.getElementById('mockbar').classList.add('expanded')")
    page.click(f'.mseg button[data-k="state"][data-v="{STATE}"]')
    if VIEW != "search":
        page.select_option('select[data-mock="view"]', VIEW)
    page.add_style_tag(content="#mockbar{display:none!important}:root{--mockbar-h:0px!important}")
    page.wait_for_timeout(200)
    for k, v in page.evaluate(JS).items():
        print(k, "=", v)
    browser.close()
