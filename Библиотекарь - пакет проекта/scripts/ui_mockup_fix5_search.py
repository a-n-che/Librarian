#!/usr/bin/env python3
"""Правки макета UI «Библиотекарь» по замечаниям заказчика (upload/замечания по ui.md), часть 1 — поиск и оболочка.

Замечания:
  О-1. «Новый вопрос» — в шапку, доступен всем ролям (анониму тоже); в панели истории остаётся.
  О-3. Ctrl+Enter в поле вопроса запускает поиск.
  О-2. Сегментные переключатели не растягиваются на всю ширину поля.
  З-1. Плашка «суммаризация» у находок убирается.
  З-2. Кнопка «ещё N» — компактнее (padding, кегль).
"""
import sys
from pathlib import Path

HTML = Path("/home/z/my-project/download/Библиотекарь - Макет UI.html")


def replace_n(src, old, new, n_expected, what):
    n = src.count(old)
    if n != n_expected:
        raise SystemExit(f"«{what}»: ожидалось {n_expected} вхождений, найдено {n}")
    return src.replace(old, new)


def main():
    src = HTML.read_text(encoding="utf-8")
    if 'id="hdr-new"' in src:
        print("правки части 1 уже внесены")
        return 0

    # О-1. «Новый вопрос» в шапке (виден всегда: аноним может задать вопрос)
    src = replace_n(src, '<div class="topbar__right">',
                    '<div class="topbar__right">\n    <button class="btn btn-sm" id="hdr-new" data-act="new-question"><svg class="ic ic-s"><use href="#i-plus"/></svg>Новый вопрос</button>',
                    1, "кнопка «Новый вопрос» в шапке")
    # на телефоне шапка тесная — оставляем иконку без подписи
    src = replace_n(src, ".topbar__right{margin-left:auto;display:flex;align-items:center;gap:4px}",
                    ".topbar__right{margin-left:auto;display:flex;align-items:center;gap:4px}\n"
                    "@media(max-width:767.98px){#hdr-new .ic-s + *{display:none}}", 1, "телефонная шапка")

    # О-3. Ctrl+Enter запускает поиск из поля вопроса
    src = replace_n(src, """  document.addEventListener('keydown', function(e){
    if (e.key !== 'Escape') return;""",
                    """  document.addEventListener('keydown', function(e){
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && document.activeElement && document.activeElement.id === 'q-ta') {
      e.preventDefault(); var b = $('#btn-ask'); if (b) b.click(); return;
    }
    if (e.key !== 'Escape') return;""", 1, "Ctrl+Enter")

    # О-2. сегменты не растягиваются: подписи по содержимому, контейнер inline
    src = replace_n(src, ".seg{display:inline-flex;border:1px solid var(--border-control);border-radius:var(--r-s);overflow:hidden}",
                    ".seg{display:inline-flex;align-self:flex-start;border:1px solid var(--border-control);border-radius:var(--r-s);overflow:hidden}", 1, "сегмент inline")

    # З-1. плашка «суммаризация» убрана везде: 3 находки + образец в палитре
    n = src.count('<span class="chip chip--mark">суммаризация</span>')
    if n != 4:
        raise SystemExit(f"«плашки суммаризации»: ожидалось 4, найдено {n}")
    src = src.replace('<span class="chip chip--mark">суммаризация</span>', "")

    # З-2. компактная «ещё N»
    src = replace_n(src, ".more{display:none;padding:8px 0 2px}",
                    ".more{display:none;padding:1px 5px;font-size:.8rem;border:1px solid var(--border-control);border-radius:var(--r-s);background:transparent;color:var(--fg-secondary)}", 1, "стиль «ещё»")

    HTML.write_text(src, encoding="utf-8")
    print("часть 1 внесена, размер:", len(src.encode("utf-8")), "байт")
    return 0


if __name__ == "__main__":
    sys.exit(main())
