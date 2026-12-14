#!/usr/bin/env python3
"""Отладка: поиск лишнего </div> внутри заданной секции макета.

Использование: python scripts/ui_mockup_div_balance.py [имя секции, по умолчанию view-search]
Печатает строки, где глубина <div> падает до нуля раньше конца секции или уходит в минус.
"""
import re
import sys
from pathlib import Path

HTML = Path("/home/z/my-project/download/Библиотекарь - Макет UI.html")
NAME = sys.argv[1] if len(sys.argv) > 1 else "view-search"


def main():
    lines = HTML.read_text(encoding="utf-8").split("\n")
    start = next(i for i, l in enumerate(lines) if l.startswith(f'<section class="view {NAME}'))
    depth, stack, problems = 0, [], []
    for i in range(start + 1, len(lines)):
        raw = lines[i]
        line = re.sub(r"<!--.*?-->", "", raw)
        if line.startswith("</section>") and depth == 0:
            break
        # идём по тегам в порядке следования
        for m in re.finditer(r"<(/?)div\b[^>]*>", line):
            if m.group(1):
                depth -= 1
                opened_at = stack.pop() if stack else None
                if depth == 0:
                    problems.append(f"строка {i + 1}: </div> закрывает последний открытый div (открыт на стр. {opened_at and opened_at + 1}) — секция ещё не кончилась")
                if depth < 0:
                    problems.append(f"строка {i + 1}: ЛИШНИЙ </div> (глубина {depth})")
                    depth = 0
            else:
                stack.append(i)
                depth += 1
        if depth < 0 or (depth == 0 and not line.strip().startswith("</section>") and problems):
            print(f"{i + 1}: глубина {depth}: {raw.strip()[:160]}")
    print("\n".join(problems) if problems else "дисбаланс не найден")
    return 0


if __name__ == "__main__":
    sys.exit(main())
