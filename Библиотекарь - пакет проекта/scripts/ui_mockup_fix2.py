#!/usr/bin/env python3
"""Правка макета UI по итогам визуальной ревизии (VLM) — точечные замены с проверкой, что каждая строка найдена.

Что меняется:
  1. недоступный документ в находках показывается только в режиме «снимок из истории» (data-search="snap"):
     читаемый цвет (вторичный текст вместо цвета отключённых элементов), зачёркнутое название,
     отметки совпадений сохраняются, заметка «Документ недоступен» видима; в обычном результате находка обычная;
  2. список баз: единый ритм строк — подстрока состояния у всех элементов (даты из данных карточек);
  3. кнопка «Из папки…» — без многоточия (воспринималось как обрезанная);
  4. «Сохранить» в карточках базы и пользователя — активная (в макете нет «грязной» формы, кнопка навсегда была disabled);
  5. заголовок карточки базы и пользователя — первой строкой, статус и метаданные — под ним;
  6. зазор между «правка» и переключателем редакций вопроса;
  7. вкладки карточки на узких экранах переносятся, а не обрезаются.
"""
import re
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

    # 1. недоступный документ: только в снимке из истории и читаемо
    src = replace_n(src,
        ".finding.is-gone .f-name,.finding.is-gone .f-text{color:var(--fg-disabled)}\n.finding.is-gone mark{background:transparent}\n",
        'body[data-search="snap"] .finding.is-gone .f-name{text-decoration:line-through}\n'
        'body[data-search="snap"] .finding.is-gone .f-name,body[data-search="snap"] .finding.is-gone .f-text{color:var(--fg-secondary)}\n'
        'body[data-search="snap"] .finding.is-gone mark{background:var(--bg-mark)}\n',
        1, "цвет недоступного документа")
    src = replace_n(src,
        "body.snap-stale .finding.is-gone .f-actions{display:none}\nbody.snap-stale .finding.is-gone .gone-note{display:block}\n",
        'body[data-search="snap"] .finding.is-gone .f-actions,body.snap-stale .finding.is-gone .f-actions{display:none}\n'
        'body[data-search="snap"] .finding.is-gone .gone-note,body.snap-stale .finding.is-gone .gone-note{display:block}\n',
        2, "заметка о недоступном документе")

    # 2. список баз: подстроки у «Стандарты» и «Архив_2015» (даты — из данных карточек в скрипте)
    src = replace_n(src, '<span class="k-n">128</span></button>',
        '<span class="k-n">128</span><span class="k-sub">обновлена 01.12.2026 03:04</span></button>', 1, "подстрока «Стандарты»")
    src = replace_n(src, '<span class="k-n">1 210</span></button>',
        '<span class="k-n">1 210</span><span class="k-sub">обновлена 28.11.2026 02:00</span></button>', 1, "подстрока «Архив_2015»")

    # 3. кнопка «Из папки…»
    src = replace_n(src, '>Из папки…</button>', '>Из папки</button>', 1, "кнопка «Из папки»")

    # 4. «Сохранить» — активная
    src, n = re.subn(r'(data-msg="(?:База знаний|Пользователь) сохран[её]н[а]?[^"]*") disabled>', r"\1>", src)
    if n != 2:
        raise SystemExit(f"«Сохранить»: ожидалось 2 кнопки, найдено {n}")

    # 5. заголовок карточки первой строкой
    src = replace_n(src,
        '      <span class="st" id="kb-status"><svg class="ic"><use href="#i-check"/></svg>готова</span>\n',
        '      <h1 id="kb-title">Стандарты</h1>\n      <span class="st" id="kb-status"><svg class="ic"><use href="#i-check"/></svg>готова</span>\n',
        1, "h1 базы в начало шапки")
    src = replace_n(src,
        '      <span class="st"><svg class="ic"><use href="#i-doc"/></svg><span id="kb-docs">128 документов</span></span>\n      <h1 id="kb-title">Стандарты</h1>\n',
        '      <span class="st"><svg class="ic"><use href="#i-doc"/></svg><span id="kb-docs">128 документов</span></span>\n',
        1, "h1 базы из конца шапки")
    src = replace_n(src,
        '      <span class="st"><svg class="ic"><use href="#i-user"/></svg><span class="u-role-label">пользователь</span></span>\n',
        '      <h1 class="u-name" id="user-title">Иванов И. И.</h1>\n      <span class="st"><svg class="ic"><use href="#i-user"/></svg><span class="u-role-label">пользователь</span></span>\n',
        1, "h1 пользователя в начало шапки")
    src = replace_n(src,
        '      <h1 class="u-name" id="user-title">Иванов И. И.</h1>\n    </div>\n',
        '    </div>\n', 1, "h1 пользователя из конца шапки")
    src = replace_n(src,
        ".card__head h1{font-size:clamp(1.15rem,1.05rem + .8vw,1.5rem);flex:1 1 260px;min-width:0;overflow-wrap:anywhere}",
        ".card__head h1{font-size:clamp(1.15rem,1.05rem + .8vw,1.5rem);flex:1 1 100%;min-width:0;overflow-wrap:anywhere;margin-bottom:2px}",
        1, "стиль h1 шапки карточки")

    # 6–7. зазор у редакций вопроса и перенос вкладок на телефоне (в конец второго блока стилей)
    anchor = ".mockbar__title{display:inline-flex;"
    src = replace_n(src, anchor,
        ".q-head .rev{margin-left:8px}\n"
        "@media(max-width:767.98px){.tabs{flex-wrap:wrap;overflow:visible;row-gap:0}}\n" + anchor,
        1, "дополнительные правила")

    HTML.write_text(src, encoding="utf-8")
    print("правки внесены, размер файла:", len(src.encode("utf-8")), "байт")
    return 0


if __name__ == "__main__":
    sys.exit(main())
