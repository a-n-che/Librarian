#!/usr/bin/env python3
"""Расчёт контраста WCAG для монохромной шкалы макета UI «Библиотекарь».

Основание: UI-документ 12.2 — шкала 8–10 ступеней серого, две темы (светлая и тёмная),
контраст текста >= 4.5:1; исходное описание UI — тёмная тема инвертирована.
Дополнительно проверяем WCAG 1.4.11 (нетекстовый контраст 3:1) для границ полей и кнопок.

Печатает шкалу, семантические токены обеих тем и контраст ключевых пар.
Значения продублированы в CSS макета «Библиотекарь - Макет UI.html» — при правке менять в обоих местах.
"""

SCALE = [  # 10 ступеней серого, общие для обеих тем; тёмная тема — инверсия светлой
    ("g0", "#ffffff"), ("g1", "#f5f5f5"), ("g2", "#ebebeb"), ("g3", "#b4b4b4"), ("g4", "#a3a3a3"),
    ("g5", "#757575"), ("g6", "#595959"), ("g7", "#454545"), ("g8", "#1c1c1c"), ("g9", "#121212"),
]

THEMES = {
    "light": {
        "bg-app": "#f5f5f5",          # оболочка: шапка, панель списка (g1)
        "bg-surface": "#ffffff",      # рабочая область, карточки, поля (g0)
        "bg-mark": "#ebebeb",         # подсветка совпадений и чанка (g2)
        "border": "#ebebeb",          # разделители и границы карточек (g2)
        "border-control": "#757575",  # границы полей ввода (g5), норма 3:1
        "fg-disabled": "#a3a3a3",     # отключённый текст (g4) — норма 4.5:1 на него не распространяется
        "fg-placeholder": "#757575",  # заполнитель поля (g5)
        "fg-secondary": "#595959",    # вторичный текст (g6)
        "fg-primary": "#1c1c1c",      # основной текст (g8)
        "btn-bg": "#1c1c1c",          # активная кнопка: тёмная на белом (g8)
        "btn-fg": "#ffffff",          # (g0)
    },
    "dark": {
        "bg-app": "#121212",          # (g9)
        "bg-surface": "#1c1c1c",      # (g8)
        "bg-mark": "#454545",         # (g7)
        "border": "#454545",          # (g7)
        "border-control": "#a3a3a3",  # (g4)
        "fg-disabled": "#757575",     # (g5)
        "fg-placeholder": "#a3a3a3",  # (g4)
        "fg-secondary": "#b4b4b4",    # (g3)
        "fg-primary": "#ffffff",      # (g0)
        "btn-bg": "#ffffff",          # активная кнопка: светлая на тёмном (g0)
        "btn-fg": "#121212",          # (g9)
    },
}

# (текст, фон, норма) — пары, которые проверяем
PAIRS = [
    ("fg-primary", "bg-surface", 4.5),
    ("fg-primary", "bg-app", 4.5),
    ("fg-primary", "bg-mark", 4.5),
    ("fg-secondary", "bg-surface", 4.5),
    ("fg-secondary", "bg-app", 4.5),
    ("fg-secondary", "bg-mark", 4.5),
    ("fg-placeholder", "bg-surface", 4.5),  # заполнитель поля — тоже текст
    ("btn-fg", "btn-bg", 4.5),
    ("border-control", "bg-surface", 3.0),  # граница поля ввода — WCAG 1.4.11
    ("btn-bg", "bg-surface", 3.0),          # граница активной кнопки — WCAG 1.4.11
]


def lum(hex_color: str) -> float:
    rgb = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(fg: str, bg: str) -> float:
    a, b = lum(fg), lum(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def main() -> None:
    print("Шкала серого (10 ступеней):")
    for name, hx in SCALE:
        print(f"  {name}: {hx}  L={lum(hx):.4f}  контраст к белому {contrast(hx, '#ffffff'):.2f}:1")

    ok = True
    for theme, tokens in THEMES.items():
        print(f"\nТема {theme}:")
        for label, hx in tokens.items():
            print(f"  {label:<15} {hx}")
        print("  Пары:")
        for fg_name, bg_name, required in PAIRS:
            ratio = contrast(tokens[fg_name], tokens[bg_name])
            passed = ratio >= required
            ok &= passed
            print(f"    {fg_name:<15} на {bg_name:<11} {ratio:5.2f}:1  (норма {required})  "
                  f"{'OK' if passed else 'FAIL'}")
    print("\nИТОГ:", "все пары в норме" if ok else "есть нарушения")


if __name__ == "__main__":
    main()
