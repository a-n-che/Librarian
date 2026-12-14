#!/usr/bin/env python3
"""Программный аудит макета UI «Библиотекарь» (Playwright): то, что можно проверить без просмотра картинки.

Проверяет:
  1. все ссылки <use href="#i-…"> ведут на существующий символ спрайта;
  2. видимые SVG-иконки имеют ненулевой размер;
  3. в тексте интерфейса нет Unicode-значков (эмодзи, стрелочные символы и т. п.);
  4. вычисленные цвета ключевых элементов совпадают с токенами темы;
  5. у видимых кнопок, меток и заголовков текст не обрезан (scrollWidth <= clientWidth + 1);
  6. минимальный размер зоны нажатия кнопок >= 32 px (12.6);
  7. размеры зон оболочки при 1280 / 820 / 375: рельса, список, рабочая область;
  8. структура DOM: каждая секция экрана лежит внутри main#work, видимый экран ровно один и не выходит
     за пределы рабочей области (ловит лишний </div>, из-за которого парсер выносит секции в <body>).
Печатает список нарушений и «ИТОГ: OK» либо количество нарушений.
"""
import json
import sys
import unicodedata
from pathlib import Path

from playwright.sync_api import sync_playwright

HTML = Path("/home/z/my-project/download/Библиотекарь - Макет UI.html").resolve()
URL = HTML.as_uri()
TOKENS = {
    "light": {"body_bg": "rgb(245, 245, 245)", "work_bg": "rgb(255, 255, 255)", "text": "rgb(28, 28, 28)", "btn_bg": "rgb(28, 28, 28)", "btn_fg": "rgb(255, 255, 255)"},
    "dark": {"body_bg": "rgb(18, 18, 18)", "work_bg": "rgb(28, 28, 28)", "text": "rgb(255, 255, 255)", "btn_bg": "rgb(255, 255, 255)", "btn_fg": "rgb(18, 18, 18)"},
}

AUDIT = """() => {
  const out = {brokenIcons: [], zeroIcons: [], unicode: [], clipped: [], smallHit: []};
  const ids = new Set([...document.querySelectorAll('symbol[id]')].map(s => s.id));
  document.querySelectorAll('use').forEach(u => {
    const id = (u.getAttribute('href') || '').slice(1);
    if (!ids.has(id)) out.brokenIcons.push(id);
    const svg = u.ownerSVGElement, r = svg.getBoundingClientRect();
    const vis = r.width > 0 && r.height > 0 && getComputedStyle(svg).visibility !== 'hidden' && svg.offsetParent !== null;
    if (vis && (r.width < 8 || r.height < 8)) out.zeroIcons.push(id + ' ' + Math.round(r.width) + 'x' + Math.round(r.height));
  });
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const allowed = new Set([0x00ab, 0x00bb, 0x2013, 0x2014, 0x2026, 0x00b7, 0x2039, 0x203a]);
  while (walker.nextNode()) {
    const t = walker.currentNode;
    if (t.parentElement.closest('script, style, svg')) continue;
    for (const ch of t.textContent) {
      const cp = ch.codePointAt(0);
      if (cp < 0x2000 || allowed.has(cp) || (cp >= 0x2018 && cp <= 0x201f)) continue;
      out.unicode.push('U+' + cp.toString(16).toUpperCase() + ' «' + ch + '» в: ' + t.textContent.trim().slice(0, 30));
    }
  }
  const visible = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && el.offsetParent !== null; };
  document.querySelectorAll('button, .btn, h1, h2, h3, .st, .chip, .k-name, .f-name, label.check, .userbtn, .tabpane.is-cur .lbl').forEach(el => {
    if (!visible(el)) return;
    if (el.closest('#mockbar')) return;
    if (el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).textOverflow !== 'ellipsis' && !el.classList.contains('k-name'))
      out.clipped.push(el.tagName.toLowerCase() + '.' + [...el.classList].join('.') + ' «' + el.textContent.trim().slice(0, 30) + '» ' + el.scrollWidth + '>' + el.clientWidth);
  });
  document.querySelectorAll('button, .btn, .hitem, .kitem').forEach(el => {
    if (!visible(el) || el.closest('#mockbar') || el.disabled) return;
    const r = el.getBoundingClientRect();
    if (r.height < 32 || r.width < 32) out.smallHit.push(el.tagName.toLowerCase() + '.' + [...el.classList].join('.') + ' «' + el.textContent.trim().slice(0, 30) + '» ' + Math.round(r.width) + 'x' + Math.round(r.height));
  });
  const cs = el => getComputedStyle(el);
  out.colors = {body_bg: cs(document.body).backgroundColor, work_bg: cs(document.querySelector('.work')).backgroundColor,
    text: cs(document.querySelector('.view:not([style]) h1, .view:not([style]) p, .view:not([style]) .f-text') || document.body).color,
    btn_bg: cs(document.querySelector('.btn-primary') || document.body).backgroundColor, btn_fg: cs(document.querySelector('.btn-primary') || document.body).color};
  const rect = sel => { const el = document.querySelector(sel); if (!el || !visible(el)) return null; const r = el.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.width), Math.round(r.height)]; };
  out.zones = {rail: rect('.rail'), list: rect('.list:not([hidden])'), work: rect('.work'), mockbar: rect('#mockbar')};
  // 8. структура: каждая секция экрана лежит внутри main#work; видимый экран целиком внутри рабочей области
  out.structure = [];
  const workEl = document.querySelector('.work'), wr = workEl.getBoundingClientRect();
  document.querySelectorAll('.view').forEach(v => {
    if (v.parentElement.id !== 'work') out.structure.push('секция .' + [...v.classList].join('.') + ' вне main#work (родитель: ' + v.parentElement.tagName.toLowerCase() + (v.parentElement.id ? '#' + v.parentElement.id : '') + ')');
    if (visible(v)) { const r = v.getBoundingClientRect(); if (r.left < wr.left - 1 || r.right > wr.right + 1 || r.top < wr.top - 1) out.structure.push('экран .' + [...v.classList].join('.') + ' выходит за рабочую область: ' + [Math.round(r.left), Math.round(r.right), Math.round(r.top)] + ' vs ' + [Math.round(wr.left), Math.round(wr.right), Math.round(wr.top)]); }
  });
  const visViews = [...document.querySelectorAll('.view')].filter(visible);
  if (visViews.length !== 1) out.structure.push('видимых экранов: ' + visViews.length + ' (' + visViews.map(v => v.className).join('; ') + ')');
  // 9. внутреннее горизонтальное прокручивание внутри контейнеров (не видно в document.scrollWidth)
  out.innerH = [...document.querySelectorAll('.view, .viewer, .list, dialog[open]')].filter(e => !e.closest('#mockbar') && visible(e))
    .map(e => [e, [...e.querySelectorAll('*')].filter(c => visible(c))])
    .flatMap(([root, kids]) => [root, ...kids])
    .filter(e => /(auto|scroll)/.test(getComputedStyle(e).overflowX) && e.scrollWidth > e.clientWidth + 1)
    .map(e => e.tagName.toLowerCase() + '.' + [...e.classList].join('.') + ' ' + e.scrollWidth + '>' + e.clientWidth).slice(0, 8);
  return out;
}"""

VIEWS_ADMIN = ["search", "kbs", "users", "settings", "monitoring", "palette"]


def main():
    problems = []
    zones = {}
    inner_scroll = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for w in (1280, 820, 375):
            for theme in ("light", "dark"):
                page = browser.new_page(viewport={"width": w, "height": 900})
                page.goto(URL)
                page.evaluate("document.getElementById('mockbar').classList.add('expanded')")
                page.click(f'.mseg button[data-k="theme"][data-v="{theme}"]')
                for role in ("anon", "user", "admin"):
                    page.click(f'.mseg button[data-k="role"][data-v="{role}"]')
                    for view in (VIEWS_ADMIN if role == "admin" else ["search"]):
                        page.select_option('select[data-mock="view"]', view)
                        page.wait_for_timeout(60)
                        res = page.evaluate(AUDIT)
                        tag = f"{w}/{theme}/{role}/{view}"
                        for k in ("brokenIcons", "zeroIcons", "unicode", "clipped", "smallHit", "structure"):
                            for item in res[k]:
                                problems.append(f"{tag} {k}: {item}")
                        # горизонтальная прокрутка внутри контейнеров: таблицы и вкладки узких экранов допустимы, остальное — нарушение
                        for item in res["innerH"]:
                            inner_scroll.append(f"{tag}: {item}")
                            if not any(allowed in item for allowed in ("table-wrap", ".tabs", "textarea")):
                                problems.append(f"{tag} innerH: {item}")
                        exp = TOKENS[theme]
                        for k, v in exp.items():
                            if res["colors"][k] != v:
                                problems.append(f"{tag} color {k}: {res['colors'][k]} != {v}")
                        if role == "admin" and view == "search":
                            zones[f"{w}/{theme}"] = res["zones"]
                        page.select_option('select[data-mock="view"]', "palette") if False else None
                    # вернуть экран поиска для следующей роли
                page.close()
        browser.close()

    for k, v in zones.items():
        print(k, json.dumps(v))
    print("\nВнутренняя горизонтальная прокрутка (справочно):", len(inner_scroll))
    for s in sorted(set(inner_scroll))[:40]:
        print("  ", s)
    print("\nНарушений:", len(problems))
    for p in sorted(set(problems))[:60]:
        print("  ", p)
    print("\nИТОГ:", "OK" if not problems else f"{len(set(problems))} нарушений")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
