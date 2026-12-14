#!/usr/bin/env python3
"""Визуальная ревизия скриншотов макета UI через z-ai vision (модель зрения).

Использование: python scripts/ui_mockup_vlm_review.py имя1 имя2 ...
  имена — файлы /tmp/render/ui/<имя>.jpg (создаются scripts/ui_mockup_check.py).
Ответ сохраняется в /tmp/render/ui/<имя>.review.json, на печать выводится только текст ревизии.
"""
import json
import subprocess
import sys
from pathlib import Path

OUT = Path("/tmp/render/ui")
PROMPT = (
    "Это скриншот макета веб-интерфейса «Библиотекарь» (монохромная палитра, серый/белый). "
    "Проверь вёрстку как дизайнер-ревизор. Внизу экрана может быть тёмная служебная «Панель макета» — "
    "она не часть интерфейса, не считай её дефектом. Ответь кратко по пунктам: "
    "1) наложения текстов или элементов; 2) обрезанный текст, пустые кнопки, пустые области-заглушки; "
    "3) выравнивание колонок и отступов; 4) видны ли иконки или на их месте пустота/квадраты; "
    "5) контраст текста; 6) до трёх главных улучшений. Пиши по-русски."
)


def review(name: str) -> str:
    img = OUT / f"{name}.jpg"
    res = OUT / f"{name}.review.json"
    cmd = ["z-ai", "vision", "-p", PROMPT, "-i", str(img), "-o", str(res)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=170)
    if res.exists():
        data = json.loads(res.read_text(encoding="utf-8"))
        return data["choices"][0]["message"]["content"]
    return "ОШИБКА: " + (proc.stdout + proc.stderr)[-400:]


def main():
    for name in sys.argv[1:]:
        print(f"===== {name} =====")
        print(review(name))
        print()


if __name__ == "__main__":
    main()
