#!/usr/bin/env python3
"""Проверка макета UI «Библиотекарь» (Playwright): скриншоты, ошибки скрипта, горизонтальное переполнение.

Сценарии задаются через панель макета (роль / тема / состояние сервера / экран / состояние поиска).
Скриншоты — низкое разрешение JPEG в /tmp/render/ui/ (для визуального осмотра).
Печатает отчёт: ошибки консоли и страницы, scrollWidth - innerWidth для каждого экрана.
"""
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

HTML = Path("/home/z/my-project/download/Библиотекарь - Макет UI.html").resolve()
OUT = Path("/tmp/render/ui")
OUT.mkdir(parents=True, exist_ok=True)
URL = HTML.as_uri()

VIEWS = ["search", "kbs", "users", "settings", "monitoring", "palette"]
SEARCH_MODES = ["idle", "result", "snap", "nollm", "notfound", "error", "nosources"]


def expand(page):
    page.evaluate("document.getElementById('mockbar').classList.add('expanded')")


def collapse(page):
    page.evaluate("document.getElementById('mockbar').classList.remove('expanded')")
    page.wait_for_timeout(80)


def hide_mock(page):
    """Для полностраничных снимков панель макета скрывается целиком:
    иначе фиксированная панель попадает в середину длинного снимка и закрывает интерфейс."""
    page.add_style_tag(content="#mockbar{display:none!important}:root{--mockbar-h:0px!important}")
    page.wait_for_timeout(80)


def m_click(page, k, v):
    page.click(f'.mseg button[data-k="{k}"][data-v="{v}"]')


def set_view(page, v):
    page.select_option('select[data-mock="view"]', v)


def set_search(page, v):
    page.select_option('select[data-mock="search"]', v)


CULPRITS = """() => {
  const vw = window.innerWidth, out = [];
  document.querySelectorAll('body *').forEach(el => {
    const r = el.getBoundingClientRect();
    if (r.right > vw + 1 && r.width > 0) {
      const inMock = el.closest('#mockbar'), inDrawer = el.closest('.list');
      if (inMock || inDrawer) return;
      const parent = el.parentElement;
      const parentOver = parent && parent.getBoundingClientRect().right > vw + 1;
      if (!parentOver) out.push(el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + (el.className && typeof el.className === 'string' ? '.' + el.className.trim().split(/\\s+/).join('.') : '') + ' right=' + Math.round(r.right));
    }
  });
  return out.slice(0, 6);
}"""


def overflow(page):
    return page.evaluate("document.documentElement.scrollWidth - window.innerWidth")


def new_page(browser, errors, w, h):
    page = browser.new_page(viewport={"width": w, "height": h})
    page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type in ("error", "warning") else None)
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    page.goto(URL)
    return page


def setup(page, theme, role, state, view, search=None):
    expand(page)
    m_click(page, "theme", theme)
    m_click(page, "role", role)
    m_click(page, "state", state)
    if view:
        set_view(page, view)
    if search:
        set_search(page, search)
    page.wait_for_timeout(150)


def shot(page, name, full=False):
    page.screenshot(path=str(OUT / f"{name}.jpg"), type="jpeg", quality=60, full_page=full)


def first_viewer(page):
    page.click('[data-part="blocks"] [data-act="viewer"]')


def open_list_drawer(page):
    page.click("#btn-list")


SCENARIOS = [
    # name, w, h, theme, role, state, view, search, after, full_page, collapse_mockbar
    ("01-search-result-light-1280", 1280, 800, "light", "admin", "ready", "search", "result", None, True, False),
    ("02-search-running-light-1280", 1280, 800, "light", "admin", "ready", "search", None, lambda p: (set_search(p, "running"), p.wait_for_timeout(1200)), False, False),
    ("03-search-viewer-light-1280", 1280, 800, "light", "admin", "ready", "search", "result", first_viewer, False, False),
    ("04-kb-card-light-1280", 1280, 800, "light", "admin", "ready", "kbs", None, None, True, False),
    ("05-settings-setup-light-1280", 1280, 800, "light", "admin", "ready", "search", None, lambda p: m_click(p, "state", "setup"), True, False),
    ("06-monitoring-light-1280", 1280, 800, "light", "admin", "ready", "monitoring", None, None, False, False),
    ("07-search-result-dark-1280", 1280, 800, "dark", "admin", "ready", "search", "result", None, False, False),
    ("08-kb-card-dark-1280", 1280, 800, "dark", "admin", "ready", "kbs", None, None, False, False),
    ("09-search-result-light-820", 820, 1000, "light", "admin", "ready", "search", "result", None, False, False),
    ("10-list-drawer-light-820", 820, 1000, "light", "admin", "ready", "search", "result", open_list_drawer, False, False),
    ("11-search-result-light-375", 375, 740, "light", "admin", "ready", "search", "result", None, True, True),
    ("12-kb-card-light-375", 375, 740, "light", "admin", "ready", "kbs", None, None, True, True),
    ("13-anon-idle-light-1280", 1280, 800, "light", "anon", "ready", "search", "idle", None, False, False),
    ("14-anon-setup-page-light-1280", 1280, 800, "light", "anon", "ready", "search", None, lambda p: m_click(p, "state", "setup"), False, False),
    ("15-profile-dialog-dark-1280", 1280, 800, "dark", "user", "ready", "search", "result",
     lambda p: (p.click('[data-menu="menu-list"]'), p.wait_for_timeout(100), p.click('#menu-list [data-act="profile"]')), False, False),
    ("16-palette-light-1280", 1280, 800, "light", "admin", "ready", "palette", None, None, True, False),
    ("17-settings-limited-dark-1280", 1280, 800, "dark", "admin", "ready", "search", "result", lambda p: m_click(p, "state", "limited"), False, False),
    ("18-search-snap-light-1280", 1280, 800, "light", "admin", "ready", "search", "snap", None, False, False),
    ("19-users-card-light-1280", 1280, 800, "light", "admin", "ready", "users", None, None, False, True),
    ("20-settings-light-820", 820, 1000, "light", "admin", "ready", "settings", None, None, False, False),
]


def main():
    errors = []
    rows = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for name, w, h, theme, role, state, view, search, after, full, coll in SCENARIOS:
            page = new_page(browser, errors, w, h)
            setup(page, theme, role, state, view, search)
            if after:
                after(page)
                page.wait_for_timeout(200)
            if full:
                hide_mock(page)
            elif coll:
                collapse(page)
            ov = overflow(page)
            culprits = page.evaluate(CULPRITS) if ov > 0 else []
            shot(page, name, full)
            rows.append({"name": name, "overflow_px": ov, "culprits": culprits,
                         "mockbar_h": page.evaluate("document.getElementById('mockbar').offsetHeight"),
                         "page_h": page.evaluate("document.documentElement.scrollHeight")})
            page.close()

        # матрица переполнения: все экраны × состояния поиска × три ширины × две темы
        for w in (375, 820, 1280):
            for theme in ("light", "dark"):
                page = new_page(browser, errors, w, 900)
                expand(page)
                m_click(page, "theme", theme)
                for role in ("anon", "user", "admin"):
                    m_click(page, "role", role)
                    for state in ("ready", "limited", "setup", "down"):
                        m_click(page, "state", state)
                        views = VIEWS if role == "admin" else ["search", "palette"]
                        for view in views:
                            set_view(page, view)
                            modes = SEARCH_MODES if view == "search" else [None]
                            for mode in modes:
                                if mode:
                                    set_search(page, mode)
                                collapse(page)  # панель макета свёрнута: измеряем только интерфейс
                                ov = overflow(page)
                                if ov > 0:
                                    culprits = page.evaluate(CULPRITS)
                                    rows.append({"name": f"OVERFLOW {w}/{theme}/{role}/{state}/{view}/{mode}", "overflow_px": ov, "culprits": culprits})
                                expand(page)
                        if state == "down":
                            break
                page.close()
        browser.close()

    (OUT / "report.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    for r in rows:
        print(r)
    print("\nОшибки консоли/страницы:", len(errors))
    for e in sorted(set(errors))[:30]:
        print("  ", e)
    bad = [r for r in rows if r["overflow_px"] > 0]
    print("\nИТОГ:", "переполнений нет" if not bad else f"переполнений: {len(bad)}", "| ошибок скрипта:", len(errors))
    return 0 if not bad and not errors else 1


if __name__ == "__main__":
    sys.exit(main())
