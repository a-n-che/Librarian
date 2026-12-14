"""Интерактивная первичная установка «Библиотекаря» на хосте Docker Compose."""

import argparse
import getpass
import os
import stat
import subprocess
import sys
import warnings
from pathlib import Path
from urllib.parse import urlsplit

if __package__:
    from .init_env import create_env, dotenv_value
else:
    from init_env import create_env, dotenv_value


PROJECT = Path(__file__).resolve().parents[1]


def select(ask, say, title, choices, default=1):
    say(title)
    for i, choice in enumerate(choices, 1):
        say(f"  {i}. {choice}")
    while True:
        number = ask(f"Ваш выбор [{default}]: ").strip() or str(default)
        if number in {str(i) for i in range(1, len(choices) + 1)}:
            return int(number)
        say(f"Введите число от 1 до {len(choices)}.")


def read_secret(prompt):
    # getpass normally falls back to echoing when terminal control is unavailable.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(prompt)
        except getpass.GetPassWarning:
            raise ValueError("Для скрытого ввода ключа запустите установщик в интерактивном терминале.") from None


def source_directory(ask, say):
    while True:
        raw = ask("Путь к существующей папке с исходными документами: ").strip()
        if raw:
            try:
                path = Path(raw).expanduser().resolve()
                dotenv_value(str(path))
                if path.is_dir():
                    return path
            except (ValueError, OSError, RuntimeError):
                pass
        say("Каталог не найден или путь недопустим. Введите путь на хосте Docker.")


def api_url(ask, say):
    while True:
        value = ask("Базовый URL, доступный из контейнеров (например https://models.example.org/v1): ").strip()
        try:
            url = urlsplit(value)
            port = url.port
            if (url.scheme in {"http", "https"} and url.hostname and port != 0
                    and url.username is None and url.password is None and not url.fragment
                    and all(not char.isspace() and ord(char) >= 32 for char in value)):
                return value
        except ValueError:
            pass
        say("Нужен HTTP(S)-адрес API с именем хоста. Для ключа будет отдельное поле.")


def choose_provider(kind, ask, secret, say):
    embedding = kind == "EMBEDDING"
    prefix = "LIBRARIAN_INITIAL_" + kind
    if embedding:
        choice = select(ask, say, "Модель эмбеддингов для векторного поиска", [
            "Встроенная BGE-M3 — загрузить веса при сборке (около 2,3 ГБ)",
            "Внешний OpenAI-совместимый API эмбеддингов",
        ])
        mode = ("local", "api")[choice - 1]
    else:
        choice = select(ask, say, "Языковая модель для разбора вопросов и суммаризации", [
            "Отключить — поиск работает без Qwen",
            "Внешний OpenAI-совместимый API языковой модели",
            "Встроенная Qwen2.5-7B-Instruct — загрузить веса при сборке (около 15,2 ГБ)",
        ])
        mode = ("off", "api", "local")[choice - 1]
    result = {prefix + "_MODE": mode, "LIBRARIAN_BUNDLE_" + kind: "1" if mode == "local" else "0"}
    if mode == "api":
        result[prefix + "_URL"] = api_url(ask, say)
        prompt = ("Идентификатор модели эмбеддингов на сервере: " if embedding else
                  "Идентификатор языковой модели (Enter — взять первую из списка сервера): ")
        while True:
            model = ask(prompt).strip()
            if (model or not embedding) and all(ord(c) >= 32 and ord(c) != 127 for c in model):
                result[prefix + "_MODEL"] = model
                break
            say("Введите идентификатор модели одной строкой.")
        key = secret("Ключ API, если требуется (ввод скрыт, Enter — без ключа): ")
        dotenv_value(key)
        result[prefix + "_API_KEY"] = key
    return result


def describe(kind, options):
    prefix = "LIBRARIAN_INITIAL_" + kind
    mode = options[prefix + "_MODE"]
    if mode == "off":
        return "отключена, веса Qwen не загружаются"
    if mode == "local":
        return "встроенная BGE-M3" if kind == "EMBEDDING" else "встроенная Qwen2.5-7B-Instruct"
    # Strip query parameters in case the endpoint also has a private query token.
    url = urlsplit(options[prefix + "_URL"])._replace(query="", fragment="").geturl()
    key_state = "ключ задан" if options[prefix + "_API_KEY"] else "без ключа"
    model = options[prefix + "_MODEL"] or "из списка сервера"
    return f"внешний API {url}, модель {model}, {key_state}"


def start_stack(project, env, run, say):
    stages = [
        ("Проверка конфигурации Docker Compose", ["docker", "compose", "config", "--quiet"]),
        ("Сборка образов", ["docker", "compose", "build"]),
        ("Запуск сервисов и ожидание готовности", ["docker", "compose", "up", "-d", "--wait", "--wait-timeout", "600"]),
        ("Проверка контейнеров, HTTP и изоляции воркера", [sys.executable, str(project / "deploy" / "check_stack.py")]),
    ]
    for title, command in stages:
        say(title + "…")
        try:
            run(command, cwd=project, env=env, check=True)
        except FileNotFoundError:
            say("Команда не найдена. Проверьте установку Docker с Compose v2 и запустите установщик снова.")
            return 1
        except subprocess.CalledProcessError as err:
            say(f"Этап «{title}» завершился с кодом {err.returncode}. После исправления причины повторите запуск.")
            return 1
    say("Проверка пройдена. Первый администратор создаётся в веб-интерфейсе по LIBRARIAN_SETUP_TOKEN из .env.")
    return 0


def install(project=PROJECT, *, ask=input, secret=read_secret, say=print, run=subprocess.run):
    env_file = project / ".env"
    child_env = os.environ.copy()
    if os.path.lexists(env_file):
        if not env_file.is_file():
            raise ValueError("В каталоге проекта уже есть .env, который нельзя использовать как обычный файл.")
        say("Найден существующий .env. Сборка использует действующую конфигурацию, порты и учётные данные.")
        if os.name == "posix" and stat.S_IMODE(env_file.stat().st_mode) & 0o077:
            say("Файл .env доступен другим пользователям. Для хранения секретов на Linux задайте chmod 600 .env.")
        choice = select(ask, say, "Действие", [
            "Собрать образы, запустить сервисы и проверить установку",
            "Завершить",
        ], default=2)
        return start_stack(project, child_env, run, say) if choice == 1 else 0

    say("Первичная установка «Библиотекаря»")
    entry = source_directory(ask, say)
    options = choose_provider("LLM", ask, secret, say)
    options.update(choose_provider("EMBEDDING", ask, secret, say))
    say(f"Исходные документы: {entry}")
    say("Языковая модель: " + describe("LLM", options))
    say("Эмбеддинги: " + describe("EMBEDDING", options))
    choice = select(ask, say, "Проверьте параметры и выберите действие", [
        "Сохранить .env, собрать образы, запустить сервисы и проверить установку",
        "Только сохранить .env",
        "Выйти без сохранения",
    ])
    if choice == 3:
        return 0
    create_env(project, entry, options)
    say("Настройки и сгенерированные учётные данные сохранены в .env.")
    if choice == 2:
        return 0
    # On first install the selected providers must beat stale shell overrides.
    # Keep Compose project, context, ports and operator override files in force.
    for prefix in ("LIBRARIAN_LLM_", "LIBRARIAN_EMBEDDING_", "LIBRARIAN_INITIAL_LLM_", "LIBRARIAN_INITIAL_EMBEDDING_"):
        for field in ("MODE", "URL", "MODEL", "API_KEY"):
            child_env.pop(prefix + field, None)
    for name in ("LIBRARIAN_BUNDLE_LLM", "LIBRARIAN_BUNDLE_EMBEDDING", "LIBRARIAN_ENTRY_HOST"):
        child_env.pop(name, None)
    return start_stack(project, child_env, run, say)


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        return install()
    except (EOFError, KeyboardInterrupt):
        print("\nУстановка прервана. При повторном запуске установщик проверит наличие сохранённого .env.")
        return 130
    except FileExistsError:
        print("Другой процесс уже создал .env. Повторите запуск для использования сохранённой конфигурации.", file=sys.stderr)
        return 1
    except (ValueError, OSError) as exc:
        print(f"Не удалось подготовить установку: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
