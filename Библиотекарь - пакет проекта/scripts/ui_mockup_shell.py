#!/usr/bin/env python3
"""Проверка закреплённой оболочки макета UI «Библиотекарь» (Playwright).

На ширинах >= 780 px страница не должна прокручиваться целиком: высота документа равна высоте окна,
рабочая область заканчивается над панелью макета, а прокручивается только содержимое экрана.
На 375 px страница прокручивается целиком (это допускается). Печатает «ИТОГ: OK» или список отклонений.
"""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

HTML = Path("/home/z/my-project/download/Библиотекарь - Макет UI.html").resolve()
URL = HTML.as_uri()
VIEWS = ["search", "kbs", "users", "settings", "monitoring", "palette", "setup-page", "down"]
STATES = {"setup-page": "setup", "down": "down"}

JS = """() => {
  const r = el => { const b = el.getBoundingClientRect(); return [Math.round(b.top), Math.round(b.bottom), Math.round(b.height)]; };
  const vw = document.querySelector('.view:not([style])');
  const vis = [...document.querySelectorAll('.view')].find(v => v.getBoundingClientRect().height > 0);
  const mb = document.getElementById('mockbar').getBoundingClientRect();
  const scrollers = [...vis.querySelectorAll('*')].filter(e => e.scrollHeight > e.clientHeight + 2 && /(auto|scroll)/.test(getComputedStyle(e).overflowY));
  return {docH: document.documentElement.scrollHeight, innerH: innerHeight, work: r(document.querySelector('.work')), view: r(vis),
          viewScrolls: vis.scrollHeight > vis.clientHeight + 2, innerScrollers: scrollers.map(e => e.tagName.toLowerCase() + '.' + [...e.classList].join('.')).slice(0, 4),
          mockTop: Math.round(mb.top), viewer: document.body.classList.contains('viewer-open') ? r(document.getElementById('viewer')) : null};
}"""


def main():
    problems = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for w, h in ((1280, 800), (1024, 768), (820, 1000), (375, 740)):
            page = browser.new_page(viewport={"width": w, "height": h})
            page.goto(URL)
            page.evaluate("document.getElementById('mockbar').classList.add('expanded')")
            for view in VIEWS:
                if view in ("setup-page", "down"):
                    # экраны состояний включаются состоянием сервера; пункт списка в панели при этом недоступен
                    page.click(f'.mseg button[data-k="state"][data-v="{STATES[view]}"]')
                else:
                    page.click('.mseg button[data-k="state"][data-v="ready"]')
                    page.select_option('select[data-mock="view"]', view)
                page.wait_for_timeout(120)
                res = page.evaluate(JS)
                tag = f"{w}x{h}/{view}"
                if w >= 768:
                    if res["docH"] > res["innerH"]:
                        problems.append(f"{tag}: документ выше окна ({res['docH']} > {res['innerH']})")
                    if res["work"][1] > res["mockTop"] + 1:
                        problems.append(f"{tag}: рабочая область уходит под панель макета (низ {res['work'][1]} > {res['mockTop']})")
                    if res["view"][2] < 100:
                        problems.append(f"{tag}: видимый экран слишком низкий ({res['view'][2]} px)")
                print(tag, res)
            if w >= 1200:
                page.click('.mseg button[data-k="state"][data-v="ready"]')
                page.select_option('select[data-mock="view"]', "search")
                page.wait_for_timeout(100)
                page.click('[data-part="blocks"] [data-act="viewer"]')
                page.wait_for_timeout(200)
                res = page.evaluate(JS)
                print(f"{w}x{h}/viewer", res)
                if res["docH"] > res["innerH"] or res["viewer"][1] > res["mockTop"] + 1:
                    problems.append(f"{w}/viewer: панель просмотра выходит за окно {res}")
            page.close()
        browser.close()
    print("\nОтклонений:", len(problems))
    for p in problems:
        print("  ", p)
    print("ИТОГ:", "OK" if not problems else "есть отклонения")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
