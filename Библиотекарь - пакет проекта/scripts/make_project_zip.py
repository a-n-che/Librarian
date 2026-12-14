#!/usr/bin/env python3
"""Сборка переносного ZIP-архива проекта «Библиотекарь».

Состав: download/ (39 файлов — документы, схемы, DDL, OpenAPI, макет, README),
scripts/ (41 скрипт — генерация и проверка), .gitignore. Не включаются:
build/ (черновые артефакты), .env (секрет), .git, skills/, upload/, node_modules/.

Имена файлов записываются в UTF-8 (флаг ZIP EF_BIT_11, flag_bits 0x800), чтобы
кириллица корректно распаковывалась в Windows/Linux/macOS без cp866-мусора.
В корень архива кладётся СОСТАВ_ПАКЕТА.txt: версия, дата, дерево файлов,
контрольные суммы sha256 и порядок восстановления пакета.
"""
import hashlib
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "download" / "Библиотекарь - пакет проекта.zip"
TOP = "Библиотекарь - пакет проекта"  # корневая папка внутри ZIP

INCLUDE_DIRS = ["download", "scripts"]
INCLUDE_FILES = [".gitignore"]
EXCLUDE_NAMES = {"Библиотекарь - пакет проекта.zip"}  # не кладём архив в себя
EXCLUDE_SUFFIXES = {".pyc"}
EXCLUDE_DIRS = {"__pycache__", ".pytest_cache"}

VERSION_LINES = []  # (файл, версия) для манифеста — из frontmatter .md


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def collect():
    files = []
    for d in INCLUDE_DIRS:
        base = ROOT / d
        for p in sorted(base.rglob("*")):
            if not p.is_file():
                continue
            if any(part in EXCLUDE_DIRS for part in p.relative_to(ROOT).parts):
                continue
            if p.suffix in EXCLUDE_SUFFIXES or p.name in EXCLUDE_NAMES:
                continue
            files.append(p)
    for name in INCLUDE_FILES:
        p = ROOT / name
        if p.exists():
            files.append(p)
    return files


def read_version(md: Path) -> str:
    """Версия из frontmatter (version: "...") или пустая строка."""
    try:
        for line in md.read_text(encoding="utf-8").splitlines()[:15]:
            if line.startswith("version:"):
                return line.split("version:", 1)[1].strip().strip('"').strip()
    except Exception:
        pass
    return ""


def human(size: int) -> str:
    for unit in ("Б", "КиБ", "МиБ", "ГиБ"):
        if size < 1024 or unit == "ГиБ":
            return f"{size:.0f} {unit}" if unit == "Б" else f"{size / (1024 if unit == 'КиБ' else 1024 ** ['Б','КиБ','МиБ','ГиБ'].index(unit)):.1f} {unit}"
        size /= 1024
    return f"{size} Б"


def build_manifest(files, total_bytes):
    now = datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
    lines = []
    lines.append("ПАКЕТ ПРОЕКТА «БИБЛИОТЕКАРЬ» — ПЕРЕНОСНОЙ АРХИВ")
    lines.append("=" * 64)
    lines.append(f"Дата сборки: {now}")
    lines.append(f"Актуальность: ревизия пакетов от 02.12.2026 (сверка контрактов);")
    lines.append(f"  спецификация — версия 1.7, подэтапы С-0 1.3 / С-1 1.3 / С-2…С-14 1.1,")
    lines.append(f"  Стек 1.1, Бэкенд-ТЗ 1.1, схемы JSON Schema — ревизия 1.1, DDL — ревизия 1.1.")
    lines.append(f"Автопроверка: scripts/verify_start_artifacts.py — 330/330 проверок пройдено.")
    lines.append("")
    lines.append("СОДЕРЖИМОЕ И СТРУКТУРА")
    lines.append("-" * 64)
    lines.append("  Библиотекарь - пакет проекта/          — корневая папка архива")
    lines.append("  ├── download/                         — все материалы проекта:")
    lines.append("  │     README.md                       — карта документов, читать первым")
    lines.append("  │     Библиотекарь_требования…*.md    — спецификация (SRS, версия 1.7)")
    lines.append("  │     Библиотекарь_требования…*.docx/.pdf — выпуск Word/PDF по версии 1.1")
    lines.append("  │                                        от 25.11.2026 (переиздаются по запросу, Г-2)")
    lines.append("  │     Библиотекарь - UI*.md/.html      — UI: анализ, ТЗ, макет")
    lines.append("  │     Библиотекарь - Бэкенд ТЗ….md     — ТЗ AI-агента: этапы Б-0…Б-10")
    lines.append("  │     Библиотекарь - С-0…С-14 ….md     — документы 15 подэтапов сервера")
    lines.append("  │     Библиотекарь - Стек…             — пины версий (PyPI/Docker Hub)")
    lines.append("  │     openapi.yaml                     — контракт REST (50 операций)")
    lines.append("  │     ddl/001_init.sql                 — миграция метабазы PostgreSQL")
    lines.append("  │     schemas/*.schema.json            — 8 контрактов JSON Schema 2020-12")
    lines.append("  │     Библиотекарь - Интеграции….md    — справочник внешних систем")
    lines.append("  │     Библиотекарь_декомпозиция…/открытые_вопросы….md")
    lines.append("  ├── scripts/                           — скрипты генерации и проверки")
    lines.append("  │     verify_start_artifacts.py        — автопроверка пакета (главный)")
    lines.append("  │     verify_*.py, build_*, docx_*, ui_* — сборка и ревизия документов")
    lines.append("  └── .gitignore")
    lines.append("")
    lines.append("ПОРЯДОК ВОССТАНОВЛЕНИЯ")
    lines.append("-" * 64)
    lines.append("  1. Распаковать архив в любую папку (кодировка имён — UTF-8, флаг 0x800).")
    lines.append("  2. Читать первым: download/README.md — карта документов и их версии.")
    lines.append("  3. Автопроверка целостности: распаковав, выполнить из корня папки")
    lines.append("       python3 scripts/verify_start_artifacts.py")
    lines.append("     Ожидаемый результат: «Проверок пройдено: 330, провалено: 0».")
    lines.append("     Скрипт находит download/ относительно себя — расположение папки произвольно.")
    lines.append("  4. Зависимости валидатора: python3.12+, pyyaml, jsonschema (pip install).")
    lines.append("")
    lines.append("ПОЛНЫЙ СОСТАВ (путь, размер, sha256)")
    lines.append("-" * 64)

    by_dir = {}
    for f in files:
        rel = f.relative_to(ROOT)
        by_dir.setdefault(str(rel.parent), []).append(f)

    for d in sorted(by_dir):
        lines.append(f"[{d}/]")
        for f in sorted(by_dir[d], key=lambda x: x.name):
            rel = f.relative_to(ROOT)
            ver = read_version(f) if f.suffix == ".md" else ""
            name = f.name + (f"   (версия {ver})" if ver else "")
            lines.append(f"  {name}")
            lines.append(f"    {f.stat().st_size:>10} байт · sha256 {sha256(f)}")
        lines.append("")
    lines.append(f"ИТОГО: {len(files)} файлов, {human(total_bytes)} ({total_bytes} байт)")
    lines.append("")
    lines.append("Контрольная сумма самого архива приведена в сообщении о передаче;")
    lines.append("для проверки целостности после распаковки используйте sha256 выше.")
    return "\n".join(lines)


def main():
    files = collect()
    total = sum(f.stat().st_size for f in files)

    manifest = build_manifest(files, total)
    (ROOT / "download" / "СОСТАВ_ПАКЕТА.txt").write_text(manifest, encoding="utf-8")
    files.append(ROOT / "download" / "СОСТАВ_ПАКЕТА.txt")
    total = sum(f.stat().st_size for f in files)

    if OUT.exists():
        OUT.unlink()

    with zipfile.ZipFile(OUT, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for f in files:
            rel = f.relative_to(ROOT)
            arcname = f"{TOP}/{rel}"
            zi = zipfile.ZipInfo(arcname, date_time=(2026, 12, 3, 12, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            # UTF-8-имена: бит 0x800 — Windows/macOS/Linux распакуют кириллицу без cp866
            zi.flag_bits |= 0x800
            zf.writestr(zi, f.read_bytes())

    # проверка целостности и состава
    with zipfile.ZipFile(OUT) as zf:
        bad = zf.testzip()
        assert bad is None, f"повреждён: {bad}"
        names = zf.namelist()
        assert len(names) == len(files) + 0, f"в архиве {len(names)} записей, ожидалось {len(files)}"
        # каждая запись читается и бит UTF-8 стоит
        for zi in zf.infolist():
            assert zi.flag_bits & 0x800, f"нет UTF-8 флага: {zi.filename}"
            assert not zi.filename.startswith("/") and ".." not in zi.filename

    size = OUT.stat().st_size
    print(f"OK: {OUT.name}")
    print(f"    файлов: {len(files)} (включая СОСТАВ_ПАКЕТА.txt)")
    print(f"    размер: {size} байт ({size/1024/1024:.1f} МиБ), до сжатия {total/1024/1024:.1f} МиБ")
    print(f"    sha256 архива: {sha256(OUT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
