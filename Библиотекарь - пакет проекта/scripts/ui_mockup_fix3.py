#!/usr/bin/env python3
"""Правка макета UI по итогам второй визуальной ревизии (VLM) — точечные замены с проверкой числа вхождений.

Что меняется:
  1. отключённая кнопка — узнаваемое состояние: серая заливка, читаемый серый текст, серая граница
     (новые токены --btn-disabled-* для обеих тем; контраст проверяется ниже);
  2. переключатель «Источник» (LLM и эмбеддинги) — на всю строку, подписи вариантов не переносятся;
  3. метаданные вопроса («Искали в базах…», дата, «подбор баз автоматически») — с разделителями-точками;
  4. карточка «Основное» на телефоне: подпись над значением (одна колонка), а не две сжатые;
  5. поле «Описание» базы — три строки, чтобы текст не обрезался на узком экране;
  6. образцы цвета в таблице токенов — с границей (белый образец не терялся на белом).
"""
import re
import sys
from pathlib import Path

HTML = Path("/home/z/my-project/download/Библиотекарь - Макет UI.html")


def replace_n(src, old, new, n_expected, what, regex=False):
    if regex:
        src, n = re.subn(old, new, src)
    else:
        n = src.count(old)
        src = src.replace(old, new)
    if n != n_expected:
        raise SystemExit(f"«{what}»: ожидалось {n_expected} вхождений, найдено {n}")
    return src


def lum(hexs):
    def ch(c):
        c = int(c, 16) / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (ch(hexs[i:i + 2]) for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ratio(a, b):
    la, lb = lum(a), lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def main():
    src = HTML.read_text(encoding="utf-8")

    if "--btn-disabled-bg" in src:
        print("правки уже внесены ранее — только проверка контраста")
    else:
        src = apply(src)
        HTML.write_text(src, encoding="utf-8")
        print("правки внесены, размер файла:", len(src.encode("utf-8")), "байт")

    # проверка контраста отключённой кнопки
    for theme, fg, bg in (("light", "#595959", "#ebebeb"), ("dark", "#b4b4b4", "#454545")):
        r = ratio(fg, bg)
        print(f"отключённая кнопка, {theme}: {fg} на {bg} = {r:.2f}:1", "OK" if r >= 4.5 else "НАРУШЕНИЕ")
        if r < 4.5:
            return 1
    return 0


def apply(src):
    # 1. отключённая кнопка
    src = replace_n(src, r"\.btn\[disabled\],\.btn\.is-disabled\{[^}]*\}",
                    ".btn[disabled],.btn.is-disabled{color:var(--btn-disabled-fg);border-color:var(--btn-disabled-border);"
                    "background:var(--btn-disabled-bg);cursor:not-allowed;opacity:1}", 1, "стиль отключённой кнопки", regex=True)
    src = replace_n(src, 'html[data-theme="light"]{',
                    'html[data-theme="light"]{--btn-disabled-bg:var(--g2);--btn-disabled-fg:var(--g6);--btn-disabled-border:var(--g3);',
                    1, "токены светлой темы")
    src = replace_n(src, 'html[data-theme="dark"]{',
                    'html[data-theme="dark"]{--btn-disabled-bg:var(--g7);--btn-disabled-fg:var(--g3);--btn-disabled-border:var(--g6);',
                    1, "токены тёмной темы")

    # 2. переключатель «Источник»
    src = replace_n(src, '<div class="field"><span class="lbl">Источник</span><div class="seg">',
                    '<div class="field field--wide"><span class="lbl">Источник</span><div class="seg">', 2, "поле «Источник»")
    src = replace_n(src, ".seg span{display:inline-flex;align-items:center;min-height:34px;padding:0 12px;font-size:.86rem;color:var(--fg-secondary);cursor:pointer}",
                    ".seg span{display:inline-flex;align-items:center;min-height:34px;padding:0 12px;font-size:.86rem;color:var(--fg-secondary);cursor:pointer;white-space:nowrap}",
                    1, "подписи переключателя")
    src = replace_n(src, ".form{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:14px 22px}",
                    ".form{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:14px 22px}\n"
                    ".field--wide{grid-column:1/-1}", 1, "широкое поле")

    # 3. разделители в метаданных вопроса
    src = replace_n(src, ".q-meta{margin-top:6px;font-size:.86rem;color:var(--fg-secondary);display:flex;flex-wrap:wrap;gap:4px 12px}",
                    ".q-meta{margin-top:6px;font-size:.86rem;color:var(--fg-secondary);display:flex;flex-wrap:wrap;gap:4px 12px}\n"
                    ".q-meta > * + *::before{content:\"·\";margin-right:12px;color:var(--fg-placeholder)}", 1, "разделители метаданных")

    # 4. карточка на телефоне: одна колонка
    src = replace_n(src, "@media(max-width:767.98px){.tabs{flex-wrap:wrap;overflow:visible;row-gap:0}}",
                    "@media(max-width:767.98px){.tabs{flex-wrap:wrap;overflow:visible;row-gap:0}"
                    ".kv{grid-template-columns:1fr;gap:2px}.kv dd{margin-bottom:6px}}", 1, "колонки kv на телефоне")

    # 5. описание базы
    src = replace_n(src, '<textarea class="input" rows="2" aria-label="Описание базы" id="kb-desc">',
                    '<textarea class="input" rows="3" aria-label="Описание базы" id="kb-desc">', 1, "поле «Описание»")

    # 6. образцы цвета с границей
    src = replace_n(src, "border-radius:4px;background:' + v + ';color:'",
                    "border-radius:4px;border:1px solid #b4b4b4;background:' + v + ';color:'", 1, "образцы цвета")
    return src


if __name__ == "__main__":
    sys.exit(main())
