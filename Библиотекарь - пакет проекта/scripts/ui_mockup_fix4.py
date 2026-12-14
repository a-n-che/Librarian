#!/usr/bin/env python3
"""Правка макета UI по итогам третьей визуальной ревизии (VLM) — точечные замены с проверкой числа вхождений.

Что меняется:
  1. список баз: длинные названия — в две строки (без многоточия вплотную к счётчику), подстрока статуса балансируется;
  2. таблица токенов: колонка «Контраст» слева, норма и отметка — второй строкой (не было «дыры» в середине таблицы),
     подписи шкалы серых крупнее;
  3. метаданные вопроса: «Искали в базах…» отдельной строкой, разделитель-точка — только перед «подбор баз…»;
  4. футер карточки на телефоне: сетка 2 колонки, первичная кнопка на всю ширину (не было «лесенки»);
  5. мелкие иконки в кнопках — толще обводка (глаз и «обновить» читались как пустые кружки).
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
    if ".q-meta #q-mode::before" in src:
        print("правки уже внесены ранее")
        return 0

    # 1. список баз
    src = replace_n(src, ".kitem .k-name{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:500}",
                    ".kitem .k-name{min-width:0;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;overflow-wrap:anywhere;font-weight:500}",
                    1, "название базы в две строки")
    src = replace_n(src, ".kitem .k-sub{grid-column:2/4;font-size:.78rem;color:var(--fg-secondary)}",
                    ".kitem .k-sub{grid-column:2/4;font-size:.78rem;color:var(--fg-secondary);text-wrap:balance}", 1, "подстрока статуса базы")

    # 2. таблица токенов и шкала
    src = replace_n(src, "<td class=\"num\">' + r.toFixed(2).replace('.', ',') + ':1 <span class=\"muted small\">(' + normTxt + okMark + ')</span></td>",
                    "<td class=\"num\" style=\"text-align:left\">' + r.toFixed(2).replace('.', ',') + ':1<span class=\"muted small\" style=\"display:block\">(' + normTxt + okMark + ')</span></td>",
                    1, "колонка «Контраст»")
    src = replace_n(src, ".pal-sw{border:1px solid var(--border-control);border-radius:var(--r-s);min-height:92px;padding:8px;font-size:.74rem;",
                    ".pal-sw{border:1px solid var(--border-control);border-radius:var(--r-s);min-height:92px;padding:8px;font-size:.8rem;",
                    1, "подписи шкалы")

    # 3. метаданные вопроса
    src = replace_n(src, ".q-meta > * + *::before{content:\"·\";margin-right:12px;color:var(--fg-placeholder)}",
                    ".q-meta #q-bases{flex-basis:100%}.q-meta #q-mode::before{content:\"·\";margin-right:12px;color:var(--fg-placeholder)}",
                    1, "метаданные вопроса")

    # 4. футер карточки на телефоне
    src = replace_n(src, ".kv{grid-template-columns:1fr;gap:2px}.kv dd{margin-bottom:6px}}",
                    ".kv{grid-template-columns:1fr;gap:2px}.kv dd{margin-bottom:6px}"
                    ".card__foot{display:grid;grid-template-columns:1fr 1fr}.card__foot > .btn-primary,.card__foot > .dirty-flag{grid-column:1/-1}}",
                    1, "футер карточки на телефоне")

    # 5. мелкие иконки
    src = replace_n(src, ".ic-s{width:14px;height:14px}", ".ic-s{width:14px;height:14px;stroke-width:2}", 1, "мелкие иконки")

    HTML.write_text(src, encoding="utf-8")
    print("правки внесены, размер файла:", len(src.encode("utf-8")), "байт")
    return 0


if __name__ == "__main__":
    sys.exit(main())
