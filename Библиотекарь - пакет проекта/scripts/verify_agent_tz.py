#!/usr/bin/env python3
"""Проверка ТЗ для AI-агента (UI): структура, fence-блоки промптов, чек-листы, маркеры."""
import re
import sys
from pathlib import Path

MD = Path("/home/z/my-project/download/Библиотекарь - UI ТЗ и промпты для AI-агента.md")


def main() -> int:
    text = MD.read_text(encoding="utf-8")
    lines = text.splitlines()
    issues = []

    # 1. Фронтметтер
    if not text.startswith("---\n"):
        issues.append("нет YAML-фронтметтера")
    for key in ("title:", "type:", "date:", "version:", "basis:", "tags:"):
        if key not in text[:800]:
            issues.append(f"во фронтметтере нет {key}")

    # 2. Заголовки: H2 = 1..6 + Приложение А; H3 = 11 этапов + Цель? (нет — Цель это текст)
    h2 = [l[3:] for l in lines if l.startswith("## ")]
    h3 = [l[4:] for l in lines if l.startswith("### ")]
    print(f"H2: {len(h2)} {h2}")
    expect_h2 = [
        "1. Контекст для агента",
        "2. Общие технические требования (сквозные)",
        "3. Карта этапов",
        "4. Этапы разработки",
        "5. Контракт с сервером и работа до готовности API",
        "6. Правила работы агента и Definition of Done",
        "Приложение А. Карта требований (FR → этапы UI)",
    ]
    if h2 != expect_h2:
        issues.append(f"H2 не совпадают: {h2}")
    stages = [h for h in h3 if h.startswith("Этап У-")]
    expect_stages = [f"Этап У-{i}. " for i in range(11)]
    if len(stages) != 11 or not all(
        s.startswith(p) for s, p in zip(stages, expect_stages)
    ):
        issues.append(f"этапы: {[s[:12] for s in stages]}")
    print(f"H3-этапов: {len(stages)} (ожидалось 11)")

    # 3. Fence-блоки: 11 промптов ```text, парность маркеров
    fences = text.count("```")
    prompt_blocks = re.findall(r"```text\n([\s\S]*?)\n```", text)
    print(f"fence-маркеров: {fences} ({fences // 2} блоков), промптов ```text: {len(prompt_blocks)}")
    if fences % 2 != 0:
        issues.append("непарные fence-маркеры")
    if len(prompt_blocks) != 11:
        issues.append(f"промптов {len(prompt_blocks)} вместо 11")
    for i, b in enumerate(prompt_blocks, 1):
        if not b.startswith("Роль:"):
            issues.append(f"промпт {i} не начинается с «Роль:»")

    # 4. Чек-листы: у каждого этапа есть критерии
    boxes = re.findall(r"- \[ \]", text)
    print(f"пунктов чек-листов: {len(boxes)}")
    if len(boxes) < 11 * 3:
        issues.append(f"мало пунктов чек-листов: {len(boxes)}")

    # 5. Внутренние ссылки Obsidian
    links = re.findall(r"\[\[Библиотекарь[^\]]*\]\]", text)
    print(f"wiki-ссылок: {len(links)}")
    if not links:
        issues.append("нет ссылок на исходные документы")

    # 6. Ключевые маркеры
    must = [
        "Vue 3", "Vite", "Pinia", "Vue Router", "vue-i18n", "JavaScript", "без TypeScript",
        "SSE", "CSRF", "CSP", "HttpOnly",
        "У-0", "У-10", "FR-66", "FR-67", "FR-36", "FR-37", "FR-38", "FR-61", "FR-64", "FR-65",
        "ещё N", "‹ N из M ›", "180 дней", "0.7", "0.3", "топ-10", "2000 символов",
        "«Требуется настройка»", "«Ограниченный режим»", "«Недоступен»", "«Готов»",
        "не пересматривает", "не выдумывать", "Lighthouse", "bge-m3", "«Нашёл / Не нашёл»",
    ]
    miss = [m for m in must if m not in text]
    if miss:
        issues.append(f"отсутствуют маркеры: {miss}")

    # 7. Мусор и незакрытые подстановки
    for pat in ("TODO", "XXX", "【", "<!-- К ПРОДОЛЖЕНИЮ"):
        if pat in text:
            issues.append(f"мусор: {pat}")

    print("СТРУКТУРА:", "OK" if not issues else "ПРОБЛЕМЫ")
    for i in issues:
        print(f"  !! {i}")
    return 0 if not issues else 1


if __name__ == "__main__":
    sys.exit(main())
