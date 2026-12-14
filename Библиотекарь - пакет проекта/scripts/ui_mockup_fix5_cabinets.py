#!/usr/bin/env python3
"""Правки макета UI «Библиотекарь» по замечаниям заказчика, часть 2 — кабинеты и настройки.

Замечания:
  БЗ-1. Индексация базы: «Графовая (версия 2)» убрана — чистый результат, без исключённого.
  П-1. Понятие «Служебный» убрано: есть только Администраторы и Пользователи; записи для MCP —
       обычные пользователи с ключами, логин/пароль никому не выдаётся.
  П-2. В диалоге смены пароля «Отмена» работает без заполнения полей (кнопки выносятся из <form>).
  Н-1. Модели: наборы полей переключаются выбором «Источник» (локально — имя модели и «Загрузить»;
       OpenAI-совместимый сервер — адрес, ключ, имя модели) — для эмбеддингов и LLM.
  Н-2. LLM: при «Локально» — тот же механизм загрузки, что у модели эмбеддингов.
  Н-3. Подсистемы поиска: «Графовая» убрана.
  Н-4. Конвейер: лимиты — 0 означает «без ограничения», поля «Максимальное число страниц» нет;
       подсказка про 0 у полей.
  Н-5. Пропуск плохих файлов (Q-18) — поведение системы, а не настройка: чекбокс убран,
       остаётся справка.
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


def main():
    src = HTML.read_text(encoding="utf-8")
    if 'name="llm-src"' in src and 'data-llm-local' not in src:
        pass  # продолжаем
    else:
        if 'data-llm-local' in src:
            print("правки части 2 уже внесены")
            return 0

    # ---------- БЗ-1: индексация базы — без «Графовая (версия 2)» ----------
    src = replace_n(src, '<label class="check"><input type="checkbox" disabled>Графовая <span class="hint">— в версии 2</span></label>',
                    "", 1, "графовая в карточке базы", regex=False)

    # ---------- П-1: без «Служебный» ----------
    src = replace_n(src, '    <div class="hgroup">Служебные</div>\n', "", 1, "группа «Служебные»")
    src = replace_n(src, '<span class="k-sub">агент · вход по ключу</span>',
                    '<span class="k-sub">пользователь · вход по ключу</span>', 1, "подпись mcp_bot")
    src = replace_n(src, '<span class="k-sub">служебная учётная запись</span>',
                    '<span class="k-sub">пользователь · вход по ключу</span>', 1, "подпись svc_indexer")
    src = replace_n(src, '<div class="hgroup">Пользователи · 6</div>', '<div class="hgroup">Пользователи · 6</div>', 1, "счётчик списка")
    src = replace_n(src,
        "bot: { name: 'mcp_bot', role: 'Служебная учётная запись — агент', key: true }, svc: { name: 'svc_indexer', role: 'Служебная учётная запись', key: true }",
        "bot: { name: 'mcp_bot', role: 'Пользователь', key: true }, svc: { name: 'svc_indexer', role: 'Пользователь', key: true }",
        1, "роли bot/svc в данных")

    # ---------- П-2: «Отмена» в диалоге пароля работает всегда ----------
    src = replace_n(src,
        """    <div class="dlg__actions"><button class="btn" value="cancel">Отмена</button><button class="btn btn-primary" value="ok">Сменить</button></div>
  </form>""",
        """  </form>
    <div class="dlg__actions"><button class="btn" data-act="dlg-close" data-dlg="dlg-password">Отмена</button><button class="btn btn-primary" form="pw-form" value="ok">Сменить</button></div>""",
        1, "кнопки диалога пароля вне формы")

    # ---------- Н-1/Н-2: переключение наборов полей у источников ----------
    # Эмбеддинги: поля получают data-атрибуты, переключение — обработчиком change
    src = replace_n(src,
        '<label class="field"><span class="lbl">Имя модели на HuggingFace</span><input class="input" value="bge-m3"></label>\n            <label class="field"><span class="lbl">Устройство</span><select class="input"><option>Авто — GPU при наличии</option><option>CPU</option></select></label>',
        '<label class="field" data-emb-local><span class="lbl">Имя модели на HuggingFace</span><input class="input" value="bge-m3"></label>\n'
        '            <label class="field" data-emb-local><span class="lbl">Устройство</span><select class="input"><option>Авто — GPU при наличии</option><option>CPU</option></select></label>\n'
        '            <label class="field" data-emb-api hidden><span class="lbl">Адрес сервера</span><input class="input" value="http://llm.local:11434"></label>\n'
        '            <label class="field" data-emb-api hidden><span class="lbl">Ключ API</span><input class="input" type="password" value="••••••••"></label>\n'
        '            <label class="field" data-emb-api hidden><span class="lbl">Имя модели</span><input class="input" value="bge-m3"></label>',
        1, "поля эмбеддингов по источнику")
    # LLM: локально — имя модели, «Загрузить», «Из папки»; API — адрес, ключ, имя модели
    src = replace_n(src,
        '<label class="field"><span class="lbl">Максимум подвопросов</span><input class="input" value="5"></label>',
        '<label class="field" data-llm-local hidden><span class="lbl">Имя модели на HuggingFace</span><input class="input" value="qwen2.5:3b"></label>\n'
        '            <label class="field" data-llm-api hidden><span class="lbl">Адрес сервера</span><input class="input" value="http://llm.local:11434"></label>\n'
        '            <label class="field" data-llm-api hidden><span class="lbl">Ключ API</span><input class="input" type="password" value="••••••••"></label>\n'
        '            <label class="field" data-llm-api hidden><span class="lbl">Имя модели</span><input class="input" value="qwen2.5:3b"></label>\n'
        '            <label class="field"><span class="lbl">Максимум подвопросов</span><input class="input" value="5"></label>',
        1, "поля LLM по источнику")
    # строка «Загрузить / Из папки» для LLM при локальном источнике
    src = replace_n(src,
        "<h4>Применение</h4>\n          <div class=\"row\"><label class=\"check\"><input type=\"checkbox\" checked>разбиение вопроса</label>",
        "<div class=\"row\" data-llm-load hidden><button class=\"btn\" data-act=\"check\" data-res=\"ok\" data-msg=\"Модель загружена · 4,8 с · GPU\"><svg class=\"ic ic-s\"><use href=\"#i-download\"/></svg>Загрузить</button><button class=\"btn btn-ghost\" data-act=\"toast\" data-msg=\"В макете не реализовано: загрузка из папки\">Из папки</button><span class=\"hint\">Модель входит в контейнер (D-19) — загрузка нужна только при замене.</span></div>\n"
        "          <h4>Применение</h4>\n          <div class=\"row\"><label class=\"check\"><input type=\"checkbox\" checked>разбиение вопроса</label>",
        1, "загрузка LLM")
    # обработчик переключения источников
    src = replace_n(src,
        "  document.addEventListener('change', function(e){",
        "  function syncSources(){\n"
        "    var emb = document.querySelector('input[name=\"emb-src\"]:checked'), llm = document.querySelector('input[name=\"llm-src\"]:checked');\n"
        "    $$('[data-emb-local]').forEach(function(f){ f.hidden = !emb || emb.value !== 'local'; });\n"
        "    $$('[data-emb-api]').forEach(function(f){ f.hidden = !emb || emb.value !== 'api'; });\n"
        "    var lL = llm && llm.value === 'local', lA = llm && llm.value === 'api';\n"
        "    $$('[data-llm-local]').forEach(function(f){ f.hidden = !lL; });\n"
        "    $$('[data-llm-api]').forEach(function(f){ f.hidden = !lA; });\n"
        "    $$('[data-llm-load]').forEach(function(f){ f.hidden = !lL; });\n"
        "    var embRow = document.querySelector('[data-sec=\"models\"] .fgroup:nth-of-type(1) .row');\n"
        "    if (embRow) embRow.hidden = !emb || emb.value !== 'local';\n"
        "  }\n"
        "  syncSources();\n"
        "  document.addEventListener('change', function(e){\n"
        "    if (e.target.name === 'emb-src' || e.target.name === 'llm-src') syncSources();",
        1, "переключение источников")
    # значения value у радиокнопок (локально/api/отключено)
    src = replace_n(src,
        '<label><input type="radio" name="emb-src" checked><span>Локально</span></label><label><input type="radio" name="emb-src"><span>OpenAI-совместимый сервер</span></label>',
        '<label><input type="radio" name="emb-src" value="local" checked><span>Локально</span></label><label><input type="radio" name="emb-src" value="api"><span>OpenAI-совместимый сервер</span></label>',
        1, "значения emb-src")
    src = replace_n(src,
        '<label><input type="radio" name="llm-src" checked><span>Локально</span></label><label><input type="radio" name="llm-src"><span>OpenAI-совместимая API</span></label><label><input type="radio" name="llm-src"><span>Отключено</span></label>',
        '<label><input type="radio" name="llm-src" value="local" checked><span>Локально</span></label><label><input type="radio" name="llm-src" value="api"><span>OpenAI-совместимая API</span></label><label><input type="radio" name="llm-src" value="off"><span>Отключено</span></label>',
        1, "значения llm-src")
    # строка «Загрузить/Из папки» у эмбеддингов скрывается при api
    src = replace_n(src,
        '<div class="row"><button class="btn" data-act="check" data-res="ok" data-msg="Модель загружена · 2,1 с · GPU"><svg class="ic ic-s"><use href="#i-download"/></svg>Загрузить</button><button class="btn btn-ghost" data-act="toast" data-msg="В макете не реализовано: загрузка из папки">Из папки</button>',
        '<div class="row" data-emb-load><button class="btn" data-act="check" data-res="ok" data-msg="Модель загружена · 2,1 с · GPU"><svg class="ic ic-s"><use href="#i-download"/></svg>Загрузить</button><button class="btn btn-ghost" data-act="toast" data-msg="В макете не реализовано: загрузка из папки">Из папки</button>',
        1, "data-emb-load")
    src = replace_n(src,
        '    $$(\'[data-emb-local]\').forEach(function(f){ f.hidden = !emb || emb.value !== \'local\'; });',
        '    $$(\'[data-emb-local]\').forEach(function(f){ f.hidden = !emb || emb.value !== \'local\'; });\n'
        '    $$(\'[data-emb-load]\').forEach(function(f){ f.hidden = !emb || emb.value !== \'local\'; });',
        1, "скрытие загрузки эмбеддингов при api")
    # убрать лишний универсальный обработчик-дубль (строка «Загрузить» у эмбеддингов теперь в data-emb-load)
    src = replace_n(src,
        '    var embRow = document.querySelector(\'[data-sec="models"] .fgroup:nth-of-type(1) .row\');\n    if (embRow) embRow.hidden = !emb || emb.value !== \'local\';\n', '',
        1, "лишний селектор")

    # ---------- Н-3: подсистемы поиска — без «Графовая» ----------
    src, n = re.subn(r'        <div class="fgroup">\n          <h3><label class="check"><input type="checkbox" disabled>Графовая \(версия 2\)</label></h3>.*?</div>\n', '', src, flags=re.S)
    if n != 1:
        raise SystemExit(f"«графовая подсистема»: ожидался 1 блок, найдено {n}")

    # ---------- Н-4: лимиты конвейера ----------
    src = replace_n(src,
        '<label class="field"><span class="lbl">Максимальное число страниц</span><input class="input" value="500"></label>\n            ', '',
        1, "лимит страниц убран")
    src = replace_n(src,
        '<label class="field"><span class="lbl">Максимальный размер файла, МБ</span><input class="input" value="100"></label>',
        '<label class="field"><span class="lbl">Максимальный размер файла, МБ</span><input class="input" value="100" inputmode="numeric"></label><span class="hint" style="grid-column:1/-1;margin-top:-8px">0 — без ограничения; одинаковые лимиты для всех баз.</span>',
        1, "подсказка про 0")
    src = replace_n(src,
        '<label class="field"><span class="lbl">Время на файл, секунд</span><input class="input" value="120"></label>',
        '<label class="field"><span class="lbl">Время на файл, секунд (0 — без ограничения)</span><input class="input" value="120" inputmode="numeric"></label>',
        1, "лимит времени")

    # ---------- Н-5: Q-18 — поведение, не настройка ----------
    src = replace_n(src,
        '          <h3>Плохие файлы</h3>\n          <label class="check"><input type="checkbox" checked>Пропускать неподдерживаемые, защищённые паролем и повреждённые файлы с записью в журнал (Q-18)</label>\n          <p class="hint">',
        '          <h3>Плохие файлы</h3>\n          <p>Неподдерживаемые, защищённые паролем и повреждённые файлы всегда пропускаются с записью в журнал (Q-18) — это поведение системы, оно не настраивается.</p>\n          <p class="hint">',
        1, "Q-18 всегда")

    HTML.write_text(src, encoding="utf-8")
    print("часть 2 внесена, размер:", len(src.encode("utf-8")), "байт")
    return 0


if __name__ == "__main__":
    sys.exit(main())
