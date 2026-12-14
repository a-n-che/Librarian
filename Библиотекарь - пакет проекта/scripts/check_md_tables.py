#!/usr/bin/env python3
"""Проверка Markdown-таблиц: внутри одной таблицы число колонок совпадает во всех строках."""
import sys
from pathlib import Path

FILES = [
    "/home/z/my-project/download/Библиотекарь_открытые_вопросы.md",
    "/home/z/my-project/download/Библиотекарь_декомпозиция_вопроса.md",
    "/home/z/my-project/download/Библиотекарь - UI анализ и предложения.md",
    "/home/z/my-project/download/Библиотекарь - UI ТЗ и промпты для AI-агента.md",
    "/home/z/my-project/download/Библиотекарь - Сервер: разбивка на модули и подэтапы.md",
    "/home/z/my-project/download/Библиотекарь - С-0. Общая архитектура и границы модулей.md",
    "/home/z/my-project/download/Библиотекарь - С-1. Модель данных (метабаза).md",
    "/home/z/my-project/download/Библиотекарь - С-2. REST API.md",
    "/home/z/my-project/download/Библиотекарь - С-3. Аутентификация и ACL.md",
    "/home/z/my-project/download/Библиотекарь - С-4. MCP-сервер.md",
    "/home/z/my-project/download/Библиотекарь - С-5. Конфигурация.md",
    "/home/z/my-project/download/Библиотекарь - С-6. Менеджер баз знаний.md",
    "/home/z/my-project/download/Библиотекарь - С-7. Оркестратор заданий.md",
    "/home/z/my-project/download/Библиотекарь - С-8. Конвейер конвертации.md",
    "/home/z/my-project/download/Библиотекарь - С-9. Индексатор.md",
    "/home/z/my-project/download/Библиотекарь - С-10. Поиск.md",
    "/home/z/my-project/download/Библиотекарь - С-11. Шлюз моделей.md",
    "/home/z/my-project/download/Библиотекарь - С-12. Документы - хранилище и отдача.md",
    "/home/z/my-project/download/Библиотекарь - С-13. Аудит и журналы.md",
    "/home/z/my-project/download/Библиотекарь - С-14. Мониторинг и состояния.md",
    "/home/z/my-project/download/Библиотекарь - Интеграции: приложения и компоненты.md",
    "/home/z/my-project/download/Библиотекарь_требования_и_архитектура.md",
]


def check(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    problems, groups, cur = [], [], []
    in_fence = False
    prev_table = None  # номер строки предыдущей табличной, если она была соседней

    def flush():
        if cur:
            cols = {c for _, c in cur}
            if len(cols) > 1:
                problems.append(
                    f"таблица строки {cur[0][0]}–{cur[-1][0]}: колонки {sorted(cols)}"
                )
            groups.append(cur)
            cur.clear()

    for i, l in enumerate(lines, 1):
        if l.startswith("```"):
            flush()
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if l.startswith("|"):
            if prev_table is not None and i != prev_table + 1:
                flush()
            # экранированная \| (wiki-ссылка в ячейке) колонкой не считается
            pipes = l.count("|") - l.count("\\|")
            cur.append((i, pipes - 1))
            prev_table = i
        else:
            flush()
            prev_table = None
    flush()
    print(f"{path.name}: таблиц {len(groups)}, проблем {len(problems)}")
    for p in problems:
        print(f"  !! {p}")
    return problems


def main() -> int:
    total = sum(len(check(Path(f))) for f in FILES)
    print("ИТОГ:", "OK" if total == 0 else f"{total} проблем")
    return 0 if total == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
